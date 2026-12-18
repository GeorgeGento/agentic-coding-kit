#!/usr/bin/env python3
"""Mask secrets and personal data before an agent (or a log, or a commit) sees them.

Python stdlib only. A masked value becomes a typed marker, `[redacted:<type>]`, so the
reader still knows what was there.

Usage:
    python redact.py text             # stdin -> stdout, masked
    python redact.py rows             # JSON rows on stdin -> masked JSON on stdout
                                      # (by column name first, then by pattern);
                                      # prints nothing and exits 1 when the input is not JSON
    python redact.py check --staged   # secrets in the staged git diff: `file:line type`, exit 1
    python redact.py hook             # post-tool hook (JSON on stdin): replaces the tool result

Settings (`[redact]` in ~/.agent-memory/settings.toml, or the file AW_SETTINGS names):
    enabled = false                   # turns the hook and the heavy-queue masking off
    allow = ["<literal or regex>"]    # values that look secret but are not (fixtures, public keys)

What it catches: private key blocks, JWTs, vendor-prefixed API keys, `Authorization` header
values, passwords inside connection strings, `KEY=value` lines and `key: value` pairs whose key
is named like a secret, email addresses, international phone numbers written with separators,
valid IBANs. Git hashes, UUIDs and plain ids
are left alone. A secret with no recognisable shape, and personal data in free text (names,
addresses), are NOT caught: for database rows use `rows`, which masks by column name.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path
from typing import Callable

ENV_SETTINGS = "AW_SETTINGS"
DEFAULT_SETTINGS = Path.home() / ".agent-memory" / "settings.toml"
SETTINGS_TABLE = "redact"
EXIT_FOUND = 1
EXIT_USAGE = 2
MIN_GENERIC_SECRET_CHARS = 16
MIN_GENERIC_SECRET_DIGITS = 3
PHONE_DIGITS = range(10, 16)
IBAN_MODULUS = 97
COLUMN_MARKER = "column"
# Types that must never be committed; emails and phone numbers are routine in source files.
COMMIT_TYPES = frozenset({"private-key", "jwt", "api-key", "password", "secret", "token"})

Replacer = Callable[[re.Match], "str | None"]  # None = leave the match as it is


def _mask(kind: str) -> str:
    return f"[redacted:{kind}]"


SECRET_WORD = r"(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential)"
# Values that are clearly not a real secret: empty, a placeholder, a reference, a small number.
PLACEHOLDER = re.compile(
    r"^(?:|changeme|change[-_]me|placeholder|example|dummy|test|null|none|undefined|true|false"
    r"|\d{1,6}|x+|\*+|<.*>|\$.*|%.*%|your[-_].*|\[redacted:[a-z-]+\])$", re.IGNORECASE)


# A key with one of these words describes the secret (its lifetime, location, name), it is not
# the secret: TOKEN_TTL, SECRET_MANAGER_REGION, PASSWORD_POLICY, tokenUrl, secretName.
DESCRIPTOR_WORDS = frozenset({
    "ttl", "url", "uri", "expires", "expiry", "expiration", "expire", "policy", "region", "manager", "path",
    "file", "dir", "name", "length", "len", "size", "algorithm", "alg", "type", "header", "prefix", "endpoint",
    "issuer", "audience", "min", "max", "count", "limit", "rounds", "enabled", "required", "field", "id",
    "version", "mode", "strategy", "provider", "lifetime", "duration", "timeout", "interval",
})
# Values that are plainly configuration: a duration or size, a URL, a filesystem path (two or
# more plain segments, so a base64 secret that happens to start with `/` is not taken for one),
# a fixture.
CONFIG_VALUE = re.compile(
    r"^(?:\d+[a-z]{0,2}|https?://\S*|(?:\.{0,2}|~)/[\w.-]+(?:/[\w.-]+)+/?"
    r"|(?:test|mock|fake|dummy|example|sample)[-_].*)$", re.IGNORECASE)
WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Za-z][a-z]*|\d+")  # `SSN`, `TTL` and `TOKEN` are one word each
CAMEL_BOUNDARY = re.compile(r"([a-z0-9])([A-Z])")


def name_words(name: str) -> list[str]:
    """Lower-case words of a snake_case, kebab-case or camelCase name.

    Example:
        >>> name_words("resetTokenTTL"), name_words("AUTH_TOKEN_EXPIRES_IN")
        (['reset', 'token', 'ttl'], ['auth', 'token', 'expires', 'in'])
    """
    return [word.lower() for word in WORD.findall(CAMEL_BOUNDARY.sub(r"\1 \2", name))]


def _is_descriptor(head: str, value: str) -> bool:
    key = re.split(r"[\"'\s:=]", head.strip(), maxsplit=1)[0]
    return bool(DESCRIPTOR_WORDS.intersection(name_words(key))) or bool(CONFIG_VALUE.match(value))


def _assignment(match: re.Match) -> str | None:
    value = match.group("value")
    if PLACEHOLDER.match(value) or _is_descriptor(match.group("head"), value):
        return None
    return f"{match.group('head')}{match.group('quote')}{_mask('secret')}"


def _generic_assignment(match: re.Match) -> str | None:
    value = match.group("value")
    digits = sum(char.isdigit() for char in value)
    if (PLACEHOLDER.match(value) or digits < MIN_GENERIC_SECRET_DIGITS or not re.search(r"[A-Za-z]", value)
            or _is_descriptor(match.group("head"), value)):
        return None
    return f"{match.group('head')}{match.group('quote')}{_mask('secret')}"


def _connection_password(match: re.Match) -> str | None:
    if PLACEHOLDER.match(match.group(2)):
        return None
    return f"{match.group(1)}:{_mask('password')}@"


def _phone(match: re.Match) -> str | None:
    digits = sum(char.isdigit() for char in match.group(0))
    return _mask("phone") if digits in PHONE_DIGITS else None


def _iban(match: re.Match) -> str | None:
    compact = match.group(0).replace(" ", "")
    rearranged = compact[4:] + compact[:4]
    number = int("".join(str(int(char, 36)) for char in rearranged))
    return _mask("iban") if number % IBAN_MODULUS == 1 else None


# (type, pattern, replacer). Order matters: specific shapes first, so a later, looser
# pattern never re-reads part of a marker.
# Quantifiers are bounded on purpose: an unbounded run before a failing match made the
# search super-linear on long dotted tokens, and a slow hook lets output through unmasked.
PATTERNS: tuple[tuple[str, re.Pattern, Replacer], ...] = (
    # Up to the END line; a truncated key (`head`, `grep -A2`) takes its base64 lines with it.
    ("private-key",
     re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
                r"(?:[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----|(?:\s*[A-Za-z0-9+/=]{16,})*)"),
     lambda match: _mask("private-key")),
    ("jwt",
     re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
     lambda match: _mask("jwt")),
    ("api-key",
     re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|sk_(?:live|test)_[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{30,}"
                r"|github_pat_[A-Za-z0-9_]{30,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
                r"|AIza[0-9A-Za-z_-]{35}|glpat-[A-Za-z0-9_-]{20,}|npm_[A-Za-z0-9]{36}"
                r"|SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,})"),
     lambda match: _mask("api-key")),
    # After the JWT and API-key shapes, so those keep their more specific marker.
    ("token",
     re.compile(r"(\bauthorization[\"']?\s{0,8}[:=]\s{0,8}[\"']?(?:bearer|basic|token)\s{1,8})"
                r"([A-Za-z0-9._~+/=-]{12,})", re.IGNORECASE),
     lambda match: f"{match.group(1)}{_mask('token')}"),
    # scheme://user:password@host -> the host stays readable, only the password goes.
    ("password",
     re.compile(r"\b([a-z][a-z0-9+.-]{0,30}://[^\s:/@]{0,128}):([^\s@/]{1,256})@"),
     _connection_password),
    # .env / shell style: an upper-case key named like a secret, `=` with no spaces around it
    # (code writes `TOKEN = getToken()`, with spaces, and is left to the next pattern).
    ("secret",
     re.compile(r"(?P<head>(?<![\w.$-])"
                r"[A-Za-z0-9_]{0,64}(?:PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY)"
                r"[A-Za-z0-9_]{0,64}=)(?P<quote>[\"']?)(?P<value>[^\s\"']+)"),
     _assignment),
    # `apiKey: "..."`, `"client_secret": "..."`: only long values that mix letters and digits,
    # and not a call or property access, so ordinary code is left alone.
    ("secret",
     re.compile(rf"(?P<head>(?<![\w.-])[\w.-]{{0,64}}{SECRET_WORD}[\w.-]{{0,64}}[\"']?\s{{0,8}}[:=]\s{{0,8}})"
                rf"(?P<quote>[\"']?)"
                rf"(?P<value>[A-Za-z0-9+/_=~!@#%^&*-]{{{MIN_GENERIC_SECRET_CHARS},512}})(?![\w(.\[])",
                re.IGNORECASE),
     _generic_assignment),
    ("email",
     re.compile(r"(?<![\w.+/%-])(?!git@)[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}"
                r"\.[A-Za-z]{2,24}\b"),
     lambda match: _mask("email")),
    ("iban",
     re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b"),
     _iban),
    # Written with separators and inside a line: `+1734516000000` at the start of a diff
    # line is an added number, not a phone.
    ("phone",
     re.compile(r"(?<=[ \t:(,;\"'=>])\+\d{1,3}(?:[ .-]\(?\d{1,4}\)?){2,5}(?!\w)"),
     _phone),
)

# Column (key) names whose value `rows` masks whole, whatever it looks like. Matched on whole
# words of the name, so `className`, `businessName`, `token_count` and `ip_address` stay.
SENSITIVE_ANYWHERE = frozenset({"password", "passwd", "pwd", "passphrase", "secret", "iban", "ssn", "cvv",
                                "birth", "birthday", "birthdate", "dob", "surname"})
# Sensitive when it is the last word (the thing the column holds): `reset_token`, not `token_count`.
SENSITIVE_LAST = frozenset({"email", "mail", "phone", "mobile", "fax", "token", "street", "postal", "zip",
                            "zipcode", "postcode", "salt", "credential", "credentials"})
# Last word -> the words before it that make it sensitive (`first_name`, `tax_id`, `api_key`).
SENSITIVE_QUALIFIED = {
    "name": frozenset({"first", "last", "full", "middle", "maiden", "family", "given"}),
    "number": frozenset({"phone", "mobile", "fax", "tax", "vat", "card", "account", "passport", "licence",
                         "license", "security", "national", "identity"}),
    "no": frozenset({"phone", "tax", "vat", "card", "account", "passport"}),
    "id": frozenset({"tax", "vat", "national", "passport"}),
    "code": frozenset({"zip", "postal", "post", "security"}),
    "key": frozenset({"api", "private", "access", "signing", "encryption"}),
}
NOT_A_POSTAL_ADDRESS = frozenset({"ip", "mac", "url", "web", "wallet", "contract", "memory"})


def is_sensitive_column(name: str) -> bool:
    """Whether a column (key) name says its value is personal data or a secret.

    Example:
        >>> [is_sensitive_column(n) for n in ("passwordHash", "resetToken", "token_count", "ip_address")]
        [True, True, False, False]
    """
    words = name_words(name)
    if not words:
        return False
    last, before = words[-1], words[:-1]
    if SENSITIVE_ANYWHERE.intersection(words) or last in SENSITIVE_LAST:
        return True
    if last == "address":
        return not NOT_A_POSTAL_ADDRESS.intersection(before)
    return bool(SENSITIVE_QUALIFIED.get(last, frozenset()).intersection(before))


# --- settings ------------------------------------------------------------------
def load_settings() -> dict:
    """The `[redact]` table of the user's settings.toml; {} when missing or unreadable."""
    path = Path(os.environ.get(ENV_SETTINGS) or DEFAULT_SETTINGS)
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get(SETTINGS_TABLE)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return table if isinstance(table, dict) else {}


def compile_allow(entries: object) -> tuple[re.Pattern, ...]:
    """Allow-list entries as patterns; an entry that is not a valid regex matches literally."""
    compiled = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, str) or not entry:
            continue
        try:
            compiled.append(re.compile(entry))
        except re.error:
            compiled.append(re.compile(re.escape(entry)))
    return tuple(compiled)


def is_enabled(settings: dict) -> bool:
    return settings.get("enabled") is not False


# --- masking -------------------------------------------------------------------
def redact_text(text: str, allow: tuple[re.Pattern, ...] = ()) -> tuple[str, Counter]:
    """Return `text` with every recognised secret masked, and how many of each type.

    Example:
        >>> redact_text("postgres://app:hunter2@db.local/shop")[0]
        'postgres://app:[redacted:password]@db.local/shop'
    """
    counts: Counter = Counter()
    for kind, pattern, replacer in PATTERNS:
        def substitute(match: re.Match, kind: str = kind, replacer: Replacer = replacer) -> str:
            if any(allowed.search(match.group(0)) for allowed in allow):
                return match.group(0)
            replacement = replacer(match)
            if replacement is None:
                return match.group(0)
            counts[kind] += 1
            return replacement
        text = pattern.sub(substitute, text)
    return text, counts


def redact_value(value: object, allow: tuple[re.Pattern, ...], counts: Counter) -> object:
    """Mask every string inside a JSON-like value, keeping its shape; adds to `counts`."""
    if isinstance(value, str):
        masked, found = redact_text(value, allow)
        counts.update(found)
        return masked
    if isinstance(value, list):
        return [redact_value(item, allow, counts) for item in value]
    if isinstance(value, dict):
        return {key: redact_value(item, allow, counts) for key, item in value.items()}
    return value


def redact_rows(value: object, allow: tuple[re.Pattern, ...], counts: Counter) -> object:
    """Like redact_value, but a value under a sensitive column name is masked whole.

    Empty values (None, "", [], {}) stay, so the reader still sees which fields are unset.

    Example:
        >>> redact_rows([{"id": 7, "email": "a@b.io"}], (), Counter())
        [{'id': 7, 'email': '[redacted:column]'}]
    """
    if isinstance(value, list):
        return [redact_rows(item, allow, counts) for item in value]
    if not isinstance(value, dict):
        return redact_value(value, allow, counts)
    masked = {}
    for key, item in value.items():
        if isinstance(key, str) and is_sensitive_column(key) and item not in (None, "", [], {}):
            counts[COLUMN_MARKER] += 1
            masked[key] = _mask(COLUMN_MARKER)
        else:
            masked[key] = redact_rows(item, allow, counts)
    return masked


def describe(counts: Counter) -> str:
    """'3 value(s) masked (email 2, jwt 1)'."""
    detail = ", ".join(f"{kind} {count}" for kind, count in sorted(counts.items()))
    return f"{sum(counts.values())} value(s) masked ({detail})"


# --- staged diff ---------------------------------------------------------------
DIFF_FILE = re.compile(r"^\+\+\+ (?:b/)?(?P<path>.+)$")
DIFF_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)")


def staged_findings(diff: str, allow: tuple[re.Pattern, ...] = ()) -> list[str]:
    """'file:line type' for every secret on an added line of a unified diff (never the value)."""
    findings: list[str] = []
    path, line_number = "", 0
    for line in diff.splitlines():
        file_match = DIFF_FILE.match(line)
        if file_match:
            path = file_match.group("path")
            continue
        hunk = DIFF_HUNK.match(line)
        if hunk:
            line_number = int(hunk.group("start"))
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue
        _, counts = redact_text(line[1:], allow)
        findings.extend(f"{path}:{line_number} {kind}" for kind in sorted(set(counts) & COMMIT_TYPES))
        line_number += 1
    return findings


def _check_staged(allow: tuple[re.Pattern, ...]) -> int:
    try:
        result = subprocess.run(["git", "diff", "--cached", "-U0", "--no-color", "--no-ext-diff"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"redact: git not available ({exc})", file=sys.stderr)
        return EXIT_USAGE
    if result.returncode != 0:
        print(f"redact: git diff failed: {result.stderr.strip()}", file=sys.stderr)
        return EXIT_USAGE
    findings = staged_findings(result.stdout, allow)
    for finding in findings:
        print(finding)
    if findings:
        print(f"redact: {len(findings)} secret(s) in the staged diff; remove them (or add the value "
              f"to [{SETTINGS_TABLE}] allow in settings.toml if it is not a secret).", file=sys.stderr)
        return EXIT_FOUND
    return 0


# --- hook ----------------------------------------------------------------------
HOOK_EVENT = "PostToolUse"


def hook_output(payload: object, allow: tuple[re.Pattern, ...] = ()) -> dict | None:
    """The hook result that replaces a tool's output with its masked form, or None when clean.

    The replacement keeps the shape of `tool_response` (every string inside it is masked),
    because the harness requires the same shape the tool produced.
    """
    if not isinstance(payload, dict) or "tool_response" not in payload:
        return None
    counts: Counter = Counter()
    masked = redact_value(payload["tool_response"], allow, counts)
    if not counts:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": HOOK_EVENT,
        "updatedToolOutput": masked,
        "additionalContext": f"Redactor: {describe(counts)}. The markers replace real secrets or "
                             "personal data; work without the values and do not try to recover them.",
    }}


def _hook() -> int:
    try:
        settings = load_settings()
        if not is_enabled(settings):
            return 0
        payload = json.loads(_read_stdin())
        output = hook_output(payload, compile_allow(settings.get("allow")))
    except Exception as exc:  # a broken redactor must not blank every tool result
        output = {"hookSpecificOutput": {
            "hookEventName": HOOK_EVENT,
            "additionalContext": f"Redactor failed ({type(exc).__name__}): this output was NOT masked. "
                                 "Tell the user, and do not repeat any secret it contains.",
        }}
    if output:
        _write_stdout(json.dumps(output))
    return 0


# --- CLI -----------------------------------------------------------------------
def _read_stdin() -> str:
    """UTF-8, whatever the console code page is; a byte-order mark (PowerShell pipes add one) is dropped."""
    return sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")


def _write_stdout(text: str) -> None:
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def _rows(allow: tuple[re.Pattern, ...]) -> int:
    try:
        data = json.loads(_read_stdin())
    except ValueError as exc:
        print(f"redact: input is not JSON ({exc}); nothing printed.", file=sys.stderr)
        return EXIT_FOUND
    counts: Counter = Counter()
    masked = redact_rows(data, allow, counts)
    _write_stdout(json.dumps(masked, indent=2, ensure_ascii=False, default=str) + "\n")
    if counts:
        print(f"redact: {describe(counts)}", file=sys.stderr)
    return 0


def main(argv: list[str]) -> int:
    """CLI entry point; see module docstring."""
    usage = "usage: redact.py text | rows | check --staged | hook"
    if argv == ["hook"]:
        return _hook()
    allow = compile_allow(load_settings().get("allow"))
    if argv == ["text"]:
        masked, _ = redact_text(_read_stdin(), allow)
        _write_stdout(masked)
        return 0
    if argv == ["rows"]:
        return _rows(allow)
    if argv == ["check", "--staged"]:
        return _check_staged(allow)
    print(usage, file=sys.stderr)
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
