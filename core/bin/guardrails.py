#!/usr/bin/env python3
"""Measure code-size, complexity and cycle limits with a project's OWN linters. Read-only.

Usage:
    python guardrails.py detect [repo]                      # stacks, their linters, file counts
    python guardrails.py measure [repo] [--lang L ...] [--tests GLOB ...] [--json]
    python guardrails.py report [repo] [--json]             # baseline left + new violations
    python guardrails.py baseline-rust [repo] [--date D] [--clippy-args "ARGS"]... [--apply]

Python stdlib only. `detect`, `measure` and `report` never edit the repo: ESLint and ruff take thresholds on the command
line, clippy reads a temporary `clippy.toml` through CLIPPY_CONF_DIR. A linter that is missing,
times out or prints a format this script does not recognise is reported as "could not measure",
never as a crash. (cargo clippy still writes its normal build output to the repo's `target/`.)

`measure --top N` lists the N worst offenders per row as path:line value (default 10 in text, all in --json).
`measure` reports source and test files as two distributions, because test callbacks
(describe/it) inflate function sizes. Test globs default to DEFAULT_TEST_GLOBS; `--tests GLOB`
(repeatable) replaces them. Rust code at or after a file's first `#[cfg(test)]` line counts as tests
(a `#[cfg(test)]` item in the middle of a file misclassifies the code after it).

`baseline-rust` is the one command that can edit source, and only with `--apply` (see its section below).

Measuring runs each rule at a threshold of 1, so every function is reported with its real size;
the sizes are then turned into a distribution (p50, p90, p95, max, counts above candidates).
ESLint inline directives are ignored (--no-inline-config), but its bulk suppressions file is not:
measure before a baseline exists, or already-baselined offenders will be missing.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

LINTER_TIMEOUT_SECONDS = 600
GIT_TIMEOUT_SECONDS = 60
EXIT_USAGE = 2
MEASURE_THRESHOLD = 1

# rule key -> candidate thresholds shown, sane default, ceiling never exceeded, rounding step
RULES = {
    "function-lines": {"candidates": (50, 75, 100, 150), "default": 60, "ceiling": 150, "round": 10},
    "complexity": {"candidates": (10, 15, 20, 30), "default": 15, "ceiling": 30, "round": 5},
    "statements": {"candidates": (50, 75, 100), "default": 50, "ceiling": 100, "round": 10},
    "file-lines": {"candidates": (300, 400, 600, 800), "default": 400, "ceiling": 1000, "round": 50},
}

LANG_EXTENSIONS = {
    "typescript": (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue"),
    "rust": (".rs",),
    "python": (".py",),
    "kotlin": (".kt", ".kts"),
    "go": (".go",),
}
SKIP_FILE_MARKERS = (".min.", ".d.ts", ".generated.")
FALLBACK_SKIP_DIRS = {"node_modules", ".git", "target", "dist", "build", "out", "__pycache__",
                      ".venv", "venv", ".gradle", "vendor", ".output", "coverage"}
# Linters this script does not drive (their config formats vary by version): documented as manual.
MANUAL_LANGS = {"kotlin": "detekt (LongMethod, CyclomaticComplexMethod; baseline.xml)",
                "go": "golangci-lint (funlen, gocyclo; --new-from-rev for a baseline)"}

ESLINT_CONFIGS = ("eslint.config.js", "eslint.config.mjs", "eslint.config.cjs", "eslint.config.ts",
                  "eslint.config.mts", ".eslintrc", ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.json",
                  ".eslintrc.yml", ".eslintrc.yaml")
ESLINT_SUPPRESSIONS = "eslint-suppressions.json"
ESLINT_RULE_TO_KEY = {"max-lines-per-function": "function-lines", "complexity": "complexity",
                      "max-lines": "file-lines"}
ESLINT_GUARD_RULES = (*ESLINT_RULE_TO_KEY, "import/no-cycle", "import-x/no-cycle")
RUFF_CODE_TO_KEY = {"C901": "complexity", "PLR0915": "statements"}
RUST_GUARD_LINTS = ("clippy::too_many_lines", "clippy::cognitive_complexity")
RUST_ALLOW_ATTR = re.compile(r'#!?\[(?:allow|expect)\((?:[^\]"]|"[^"]*")*\)\]')
TESTS_REASON = "guardrails tests"
GENERATED_MARKER = re.compile(r"@generated|do not edit|auto-?generated|this file is generated", re.I)
CFG_TEST_MOD = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s")
CLIPPY_CODE_TO_KEY = {"clippy::too_many_lines": "function-lines",
                      "clippy::cognitive_complexity": "complexity"}


# Files whose functions are test callbacks (describe/it) and would inflate the source numbers.
# Rust `#[cfg(test)]` modules live inside source files, so only `tests/` folders are separated.
DEFAULT_TEST_GLOBS = ("**/*.spec.*", "**/*.test.*", "**/__tests__/**", "**/test/**", "**/tests/**",
                      "**/e2e/**", "**/testing/**", "**/__mocks__/**", "**/mocks/**", "**/fixtures/**",
                      "**/*.spec-util.*", "**/*.test-util.*", "**/*.stories.*", "**/__fixtures__/**", "**/*-spec.*",
                      "**/tests.rs", "**/*_tests.rs", "**/*_test.rs", "**/*_test.go", "**/test_*.py",
                      "**/*_test.py", "**/conftest.py")
DEFAULT_TOP = 10
CFG_TEST = re.compile(r"^\s*#\[cfg\((?:all\()?test[,)]")
SCOPE_SOURCE = "source"
SCOPE_TESTS = "tests"

Entry = tuple[str, str, int, int]  # (file path, rule key, measured size, line)
Located = tuple[str, int, int]  # (file path, line, size)


@dataclass
class Result:
    """One measured rule for one language and scope, or the reason it could not be measured."""
    lang: str
    tool: str
    rule: str
    values: list[int] = field(default_factory=list)
    error: str = ""
    scope: str = SCOPE_SOURCE
    located: list[Located] = field(default_factory=list)


# ---------- maths ----------

def percentile(sorted_values: list[int], pct: float) -> int:
    """Nearest-rank percentile of an ascending list (0 for an empty list)."""
    if not sorted_values:
        return 0
    rank = max(1, math.ceil(pct / 100 * len(sorted_values)))
    return sorted_values[rank - 1]


def propose(rule: str, p95: int) -> int:
    """max(sane default, p95 rounded up), never looser than the rule's ceiling."""
    spec = RULES[rule]
    step = spec["round"]
    return min(max(spec["default"], math.ceil(p95 / step) * step), spec["ceiling"])


def top_offenders(located: list[Located], repo: Path | None, top: int | None) -> list[dict]:
    """Largest findings first as {path, line, value}; `top` None keeps all. Paths made repo-relative."""
    worst = sorted(located, key=lambda item: (-item[2], item[0], item[1]))
    out = []
    for path, line, size in worst if top is None else worst[:top]:
        out.append({"path": relative_posix(repo, path) if repo else path, "line": line, "value": size})
    return out


def distribution(rule: str, values: list[int], located: list[Located] | None = None,
                 repo: Path | None = None, top: int | None = DEFAULT_TOP) -> dict:
    ordered = sorted(values)
    p95 = percentile(ordered, 95)
    proposed = propose(rule, p95)
    return {
        "count": len(ordered), "p50": percentile(ordered, 50), "p90": percentile(ordered, 90),
        "p95": p95, "max": ordered[-1] if ordered else 0,
        "above": {str(t): sum(1 for v in ordered if v > t) for t in RULES[rule]["candidates"]},
        "proposed": proposed, "default": RULES[rule]["default"], "ceiling": RULES[rule]["ceiling"],
        "offenders_at_proposed": sum(1 for v in ordered if v > proposed),
        "top": top_offenders(located or [], repo, top),
    }


# ---------- parsers (defensive: unknown format -> None) ----------

def _json_payload(text: str, opener: str):
    """json.loads of the text, or of the part from the first `opener` (tools print banners)."""
    for candidate in (text, text[text.find(opener):] if opener in text else ""):
        try:
            return json.loads(candidate)
        except ValueError:
            continue
    return None


def _as_line(value) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def eslint_entries(text: str) -> list[Entry] | None:
    """ESLint `--format json` -> entries; None when the output is not ESLint JSON."""
    data = _json_payload(text, "[")
    if not isinstance(data, list):
        return None
    patterns = {"max-lines-per-function": re.compile(r"too many lines \((\d+)\)"),
                "complexity": re.compile(r"complexity of (\d+)"),
                "max-lines": re.compile(r"too many lines \((\d+)\)")}
    found: list[Entry] = []
    for entry in data:
        messages = entry.get("messages") if isinstance(entry, dict) else None
        for message in messages if isinstance(messages, list) else []:
            rule = message.get("ruleId") if isinstance(message, dict) else None
            match = patterns[rule].search(message.get("message", "")) if rule in patterns else None
            if match:
                found.append((str(entry.get("filePath", "")), ESLINT_RULE_TO_KEY[rule],
                              int(match.group(1)), _as_line(message.get("line"))))
    return found


def ruff_entries(text: str) -> list[Entry] | None:
    """ruff `--output-format json` -> entries; None when it is not a ruff JSON list."""
    data = _json_payload(text, "[")
    if not isinstance(data, list):
        return None
    pattern = re.compile(r"\((\d+) >")
    found: list[Entry] = []
    for item in data:
        key = RUFF_CODE_TO_KEY.get(item.get("code")) if isinstance(item, dict) else None
        match = pattern.search(item.get("message", "")) if key else None
        if match:
            location = item.get("location")
            found.append((str(item.get("filename", "")), key, int(match.group(1)),
                          _as_line(location.get("row") if isinstance(location, dict) else None)))
    return found


def clippy_entries(text: str) -> list[Entry] | None:
    """cargo `--message-format json` lines -> entries; None when no JSON line parsed."""
    pattern = re.compile(r"\((\d+)/\d+\)")
    found: list[Entry] = []
    parsed_any = False
    for line in text.splitlines():
        if not line.startswith("{"):
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        parsed_any = True
        message = item.get("message") if isinstance(item, dict) else None
        if item.get("reason") != "compiler-message" or not isinstance(message, dict):
            continue
        key = CLIPPY_CODE_TO_KEY.get((message.get("code") or {}).get("code"))
        match = pattern.search(message.get("message", "")) if key else None
        if match:
            spans = [sp for sp in message.get("spans", []) if isinstance(sp, dict)]
            primary = next((sp for sp in spans if sp.get("is_primary")), spans[0] if spans else {})
            found.append((str(primary.get("file_name", "")), key, int(match.group(1)),
                          _as_line(primary.get("line_start"))))
    return found if parsed_any else None


def group_by_key(entries: list[Entry] | None) -> dict[str, list[int]] | None:
    if entries is None:
        return None
    grouped: dict[str, list[int]] = {}
    for _path, key, size, _line in entries:
        grouped.setdefault(key, []).append(size)
    return grouped


def parse_eslint(text: str) -> dict[str, list[int]] | None:
    """ESLint output -> {rule key: [sizes]} over all files."""
    return group_by_key(eslint_entries(text))


def parse_ruff(text: str) -> dict[str, list[int]] | None:
    """ruff output -> {rule key: [sizes]} over all files."""
    return group_by_key(ruff_entries(text))


def parse_clippy(text: str) -> dict[str, list[int]] | None:
    """clippy output -> {rule key: [sizes]} over all files."""
    return group_by_key(clippy_entries(text))


def glob_to_regex(glob: str) -> re.Pattern:
    """Glob over repo-relative posix paths: `**/` any folders (or none), `**` anything, `*` within a name."""
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(out + r"\Z")


def relative_posix(repo: Path, path: str) -> str:
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            candidate = candidate.relative_to(repo)
        except ValueError:
            pass
    return candidate.as_posix()


def cfg_test_mod_lines(lines: list[str]) -> list[int]:
    """1-based lines of every `#[cfg(test)]` (or `cfg(all(test, ..))`) attribute whose item is an inline
    `mod name {`. A `#[cfg(test)]` on a fn, use, impl or a `mod name;` declaration (its code is in another file,
    which the test globs or an inner attribute cover) does not start a test region; attributes may span lines."""
    found = []
    index = 0
    while index < len(lines):
        if CFG_TEST.match(lines[index]):
            nxt = index
            while nxt < len(lines) and lines[nxt].lstrip().startswith("#"):
                depth = lines[nxt].count("[") - lines[nxt].count("]")
                nxt += 1
                while depth > 0 and nxt < len(lines):
                    depth += lines[nxt].count("[") - lines[nxt].count("]")
                    nxt += 1
            if nxt < len(lines) and CFG_TEST_MOD.match(lines[nxt]) and not lines[nxt].rstrip().endswith(";"):
                found.append(index + 1)
            index = max(index + 1, nxt)
        else:
            index += 1
    return found


def cfg_test_line(path: Path, cache: dict[str, int]) -> int:
    """1-based line of the file's first test module attribute (see cfg_test_mod_lines), 0 when none. Read once per
    file. Code from there on counts as tests: the module is assumed to close the file (clippy's
    `items_after_test_module` flags what follows it)."""
    key = str(path)
    if key not in cache:
        cache[key] = next(iter(cfg_test_mod_lines(_read(path).splitlines())), 0)
    return cache[key]


def test_matcher(repo: Path, globs):
    """Predicate (path, line=0): is it a test file under the globs, or Rust code at or after the file's
    first `#[cfg(test)]` line? The Rust rule assumes the test module closes the file; a `#[cfg(test)]` item
    in the middle makes everything after it count as tests."""
    patterns = [glob_to_regex(g) for g in globs]
    cache: dict[str, int] = {}

    def is_test(path: str, line: int = 0) -> bool:
        if any(p.match(relative_posix(repo, path)) for p in patterns):
            return True
        if line and path.endswith(".rs"):
            first = cfg_test_line(repo / path if not Path(path).is_absolute() else Path(path), cache)
            return bool(first) and line >= first
        return False
    is_test.cfg_test_line = lambda path: cfg_test_line(
        repo / path if not Path(path).is_absolute() else Path(path), cache)
    return is_test


def split_by_scope(entries: list[Entry], is_test) -> dict[str, dict[str, list[Located]]]:
    """{scope: {rule key: [(path, line, size)]}} with scopes `source` and `tests`."""
    scopes: dict[str, dict[str, list[Located]]] = {SCOPE_SOURCE: {}, SCOPE_TESTS: {}}
    for path, key, size, line in entries:
        scope = SCOPE_TESTS if is_test(path, line) else SCOPE_SOURCE
        scopes[scope].setdefault(key, []).append((path, line, size))
    return scopes


# ---------- repo scanning ----------

def source_files(repo: Path) -> list[Path]:
    """Files the repo tracks or would track (git's ignore rules); a walk with a skip list outside git."""
    try:
        done = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                              cwd=repo, capture_output=True, text=True, encoding="utf-8",
                              timeout=GIT_TIMEOUT_SECONDS)
        if done.returncode == 0:
            return [repo / name for name in done.stdout.split("\0") if name and (repo / name).is_file()]
    except (OSError, subprocess.SubprocessError):
        pass
    found = []
    for root, dirs, names in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in FALLBACK_SKIP_DIRS]
        found.extend(Path(root) / n for n in names)
    return found


def language_of(path: Path) -> str | None:
    name = path.name
    if any(marker in name for marker in SKIP_FILE_MARKERS):
        return None
    for lang, extensions in LANG_EXTENSIONS.items():
        if name.endswith(extensions):
            return lang
    return None


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _has_ruff_config(repo: Path) -> bool:
    if (repo / "ruff.toml").exists() or (repo / ".ruff.toml").exists():
        return True
    return "[tool.ruff" in _read(repo / "pyproject.toml")


def _has_eslint(repo: Path) -> bool:
    return any((repo / name).exists() for name in ESLINT_CONFIGS) or '"eslint"' in _read(repo / "package.json")


def _line_count(path: Path) -> int | None:
    try:
        return path.read_bytes().count(b"\n")
    except OSError:
        return None


def detect(repo: Path) -> dict:
    """{lang: {files, lines, linter, configured, available}} for each language with source files."""
    counts: dict[str, list[int]] = {}
    for path in source_files(repo):
        lang = language_of(path)
        if lang:
            stat = counts.setdefault(lang, [0, 0])
            stat[0] += 1
            stat[1] += _line_count(path) or 0
    stacks = {}
    for lang, (files, lines) in sorted(counts.items()):
        info = {"files": files, "lines": lines, "linter": MANUAL_LANGS.get(lang, "manual"),
                "configured": False, "available": False}
        if lang == "typescript":
            info.update(linter="eslint", configured=_has_eslint(repo),
                        available=(repo / "node_modules" / ".bin").is_dir() and bool(shutil.which("npx")))
        elif lang == "rust":
            info.update(linter="clippy", configured=(repo / "Cargo.toml").exists(),
                        available=bool(shutil.which("cargo")))
        elif lang == "python":
            info.update(linter="ruff", configured=_has_ruff_config(repo), available=bool(shutil.which("ruff")))
        stacks[lang] = info
    return stacks


# ---------- running tools ----------

def _run(cmd: list[str], cwd: Path, env_extra: dict | None = None) -> tuple[str | None, str]:
    """(stdout, stderr tail) or (None, reason). A non-zero exit is normal: linters exit 1 on findings."""
    try:
        done = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=LINTER_TIMEOUT_SECONDS,
                              env={**os.environ, **(env_extra or {})})
    except FileNotFoundError:
        return None, f"{cmd[0]} not found"
    except subprocess.TimeoutExpired:
        return None, f"{cmd[0]} timed out after {LINTER_TIMEOUT_SECONDS}s"
    except OSError as exc:
        return None, str(exc)
    return done.stdout, done.stderr[-300:]


def _failed(lang: str, tool: str, keys: tuple[str, ...], reason: str) -> list[Result]:
    return [Result(lang, tool, key, error=f"could not measure: {reason}".strip()) for key in keys]


def _wrap(lang: str, tool: str, entries: list[Entry] | None, stderr: str, keys: tuple[str, ...],
          is_test) -> list[Result]:
    if entries is None:
        return _failed(lang, tool, keys, f"unrecognised {tool} output. {stderr}")
    scoped = split_by_scope(entries, is_test)
    return [Result(lang, tool, key, values=[size for _p, _l, size in scoped[scope].get(key, [])],
                   scope=scope, located=scoped[scope].get(key, []))
            for scope in (SCOPE_SOURCE, SCOPE_TESTS) for key in keys]


def _eslint_available(repo: Path) -> bool:
    return (repo / "node_modules" / ".bin").is_dir() and bool(shutil.which("npx"))


def measure_typescript(repo: Path, is_test) -> list[Result]:
    """ESLint measures all three TS rules, file length included: `max-lines` skips blank lines and comments
    exactly like the gate will, and only counts the files ESLint lints (the gate's scope)."""
    keys = ("function-lines", "complexity", "file-lines")
    if not _eslint_available(repo):
        return _failed("typescript", "eslint", keys, "eslint not installed here (no node_modules/.bin)")
    rules = json.dumps({
        "max-lines-per-function": ["warn", {"max": MEASURE_THRESHOLD, "skipBlankLines": True,
                                            "skipComments": True}],
        "complexity": ["warn", MEASURE_THRESHOLD],
        "max-lines": ["warn", {"max": MEASURE_THRESHOLD, "skipBlankLines": True, "skipComments": True}]})
    out, err = _run([shutil.which("npx"), "--no-install", "eslint", ".", "--format", "json",
                     "--no-inline-config", "--rule", rules], repo)
    if out is None:
        return _failed("typescript", "eslint", keys, err)
    return _wrap("typescript", "eslint", eslint_entries(out), err, keys, is_test)


def measure_rust(repo: Path, is_test) -> list[Result]:
    keys = ("function-lines", "complexity")
    if not shutil.which("cargo"):
        return _failed("rust", "clippy", keys, "cargo not installed")
    with tempfile.TemporaryDirectory(prefix="guardrails-clippy-") as conf:
        Path(conf, "clippy.toml").write_text(
            f"too-many-lines-threshold = {MEASURE_THRESHOLD}\n"
            f"cognitive-complexity-threshold = {MEASURE_THRESHOLD}\n", encoding="utf-8")
        out, err = _run(["cargo", "clippy", "--workspace", "--all-targets", "--message-format", "json", "--",
                         "-W", "clippy::too_many_lines", "-W", "clippy::cognitive_complexity"],
                        repo, {"CLIPPY_CONF_DIR": conf})
    if out is None:
        return _failed("rust", "clippy", keys, err)
    return _wrap("rust", "clippy", clippy_entries(out), err, keys, is_test)


def measure_python(repo: Path, is_test) -> list[Result]:
    keys = ("complexity", "statements")
    if not shutil.which("ruff"):
        return _failed("python", "ruff", keys, "ruff not installed")
    out, err = _run(["ruff", "check", ".", "--output-format", "json", "--no-cache", "--select", "C901,PLR0915",
                     "--config", f"lint.mccabe.max-complexity = {MEASURE_THRESHOLD}",
                     "--config", f"lint.pylint.max-statements = {MEASURE_THRESHOLD}"], repo)
    if out is None:
        return _failed("python", "ruff", keys, err)
    return _wrap("python", "ruff", ruff_entries(out), err, keys, is_test)


def measure_file_lines(repo: Path, lang: str, is_test) -> list[Result]:
    """Line counts per file; a Rust file with an inline `#[cfg(test)]` module counts its code before it
    as source length and the module and everything after as a test entry."""
    located: dict[str, list[Located]] = {SCOPE_SOURCE: [], SCOPE_TESTS: []}
    for path in source_files(repo):
        total = _line_count(path) if language_of(path) == lang else None
        if total is None:
            continue
        name = str(path)
        if is_test(name):
            located[SCOPE_TESTS].append((name, 1, total))
            continue
        first = is_test.cfg_test_line(name) if lang == "rust" else 0
        if first > 1:
            located[SCOPE_SOURCE].append((name, 1, first - 1))
            located[SCOPE_TESTS].append((name, first, total - first + 1))
        else:
            located[SCOPE_TESTS if first == 1 else SCOPE_SOURCE].append((name, 1, total))
    return [Result(lang, "line count", "file-lines", values=[size for _p, _l, size in items],
                   scope=scope, located=items) for scope, items in located.items()]


MEASURERS = {"typescript": measure_typescript, "rust": measure_rust, "python": measure_python}


def measure(repo: Path, langs: list[str] | None = None, test_globs: list[str] | None = None,
            top: int | None = DEFAULT_TOP) -> dict:
    """{lang: [row, ...]}: a row is a distribution (with its scope: source or tests) or {rule, tool, error}."""
    is_test = test_matcher(repo, test_globs or DEFAULT_TEST_GLOBS)
    report_data: dict[str, list[dict]] = {}
    for lang in detect(repo):
        if langs and lang not in langs:
            continue
        results = MEASURERS[lang](repo, is_test) if lang in MEASURERS else []
        if not any(r.rule == "file-lines" and not r.error for r in results):
            # no linter measured file length (Rust, Python, or ESLint unavailable): plain line count
            results = [r for r in results if r.rule != "file-lines"]
            results.extend(measure_file_lines(repo, lang, is_test))
        rows = [{"rule": r.rule, "tool": r.tool, "scope": r.scope, "error": r.error} if r.error
                else {"rule": r.rule, "tool": r.tool, "scope": r.scope, **distribution(r.rule, r.values, r.located, repo, top)}
                for r in results]
        if lang in MANUAL_LANGS:
            rows.append({"rule": "function-lines/complexity", "tool": MANUAL_LANGS[lang],
                         "error": "manual: not automated by this script"})
        report_data[lang] = rows
    return report_data


# ---------- report ----------

def eslint_baseline(repo: Path) -> dict[str, int]:
    """Suppressed violations per rule from eslint-suppressions.json ({file: {rule: {count}}})."""
    try:
        data = json.loads(_read(repo / ESLINT_SUPPRESSIONS))
    except ValueError:
        return {}
    totals: dict[str, int] = {}
    for rules in data.values() if isinstance(data, dict) else []:
        for rule, info in rules.items() if isinstance(rules, dict) else []:
            if isinstance(info, dict):
                totals[rule] = totals.get(rule, 0) + int(info.get("count", 0))
    return totals


def _count_text(repo: Path, lang: str, pattern: re.Pattern) -> int:
    return sum(len(pattern.findall(_read(p))) for p in source_files(repo) if language_of(p) == lang)


def _tally(entry: dict, key: str | None) -> None:
    if key:
        entry["new"][key] = entry["new"].get(key, 0) + 1


def _report_typescript(repo: Path) -> dict:
    entry: dict = {"baseline": eslint_baseline(repo), "new": {}, "errors": []}
    if not _eslint_available(repo):
        entry["errors"].append("eslint not installed here")
        return entry
    text, err = _run([shutil.which("npx"), "--no-install", "eslint", ".", "--format", "json"], repo)
    data = _json_payload(text or "", "[")
    if not isinstance(data, list):
        entry["errors"].append(f"could not read eslint output. {err}".strip())
        return entry
    for item in data:
        for message in item.get("messages", []):
            if message.get("ruleId") in ESLINT_GUARD_RULES:
                _tally(entry, message["ruleId"])
    return entry


def _report_python(repo: Path) -> dict:
    noqa = re.compile(r"#\s*noqa:[^\n]*(?:C901|PLR0915)")
    entry: dict = {"baseline": {"noqa C901/PLR0915": _count_text(repo, "python", noqa)}, "new": {}, "errors": []}
    if not shutil.which("ruff"):
        entry["errors"].append("ruff not installed")
        return entry
    text, err = _run(["ruff", "check", ".", "--output-format", "json", "--no-cache",
                      "--select", "C901,PLR0915"], repo)
    data = _json_payload(text or "", "[")
    if not isinstance(data, list):
        entry["errors"].append(f"could not read ruff output. {err}".strip())
        return entry
    for item in data:
        _tally(entry, item.get("code") if isinstance(item, dict) else None)
    return entry


def _report_rust(repo: Path) -> dict:
    """Baseline = per-item `expect` or `allow` of the guarded lints; ones tagged TESTS_REASON (test modules) count apart."""
    counts: dict[str, int] = {}
    for path in source_files(repo):
        if language_of(path) != "rust":
            continue
        for attr in RUST_ALLOW_ATTR.finditer(_read(path)):
            group = "allow on test modules" if TESTS_REASON in attr.group(0) else "baseline allow/expect"
            for lint in RUST_GUARD_LINTS:
                if lint in attr.group(0):
                    key = f"{group} {lint}"
                    counts[key] = counts.get(key, 0) + 1
    entry: dict = {"baseline": counts, "new": {}, "errors": []}
    if not shutil.which("cargo"):
        entry["errors"].append("cargo not installed")
        return entry
    text, err = _run(["cargo", "clippy", "--workspace", "--all-targets", "--message-format", "json"], repo)
    if not text:
        entry["errors"].append(f"cargo clippy printed nothing. {err}".strip())
        return entry
    for _file, _line, lint in clippy_lint_findings(text):
        _tally(entry, lint)
    return entry


REPORTERS = {"typescript": _report_typescript, "python": _report_python, "rust": _report_rust}


def report(repo: Path) -> dict:
    """Baseline left per rule and new violations, from the project's own configured linters."""
    return {lang: REPORTERS[lang](repo) for lang in detect(repo) if lang in REPORTERS}


# ---------- baseline-rust ----------

def clippy_lint_findings(text: str) -> list[tuple[str, int, str]]:
    """cargo `--message-format json` lines -> (file, line, lint) for the guarded lints, any size."""
    found = []
    for line in text.splitlines():
        if not line.startswith("{"):
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        message = item.get("message") if isinstance(item, dict) else None
        if not isinstance(message, dict) or item.get("reason") != "compiler-message":
            continue
        lint = (message.get("code") or {}).get("code")
        if lint not in RUST_GUARD_LINTS:
            continue
        spans = [sp for sp in message.get("spans", []) if isinstance(sp, dict)]
        primary = next((sp for sp in spans if sp.get("is_primary")), spans[0] if spans else {})
        if primary.get("file_name"):
            found.append((str(primary["file_name"]), _as_line(primary.get("line_start")), lint))
    return found


RUSTFMT_MAX_WIDTH = 100
RUSTFMT_ATTR_WIDTH = 70  # rustfmt `attr_fn_like_width`: longer arguments go one per line


def _allow_attr(lints, reason: str, indent: str = "", inner: bool = False, kind: str = "allow") -> str:
    """The attribute as rustfmt writes it: one line, or one item per line when the arguments pass rustfmt's
    `attr_fn_like_width` (70) or the line its `max_width` (100). Repos that change those two may see
    `cargo fmt --check` ask for a re-wrap."""
    names = [lint for lint in RUST_GUARD_LINTS if lint in lints]
    head = f'#{"!" if inner else ""}[{kind}('
    args = ", ".join([*names, f'reason = "{reason}"'])
    one_line = f"{indent}{head}{args})]"
    if len(args) <= RUSTFMT_ATTR_WIDTH and len(one_line) <= RUSTFMT_MAX_WIDTH:
        return one_line
    items = ",\n".join(f"{indent}    {item}" for item in [*names, f'reason = "{reason}"'])
    return f"{indent}{head}\n{items}\n{indent})]"


def _inner_attr_index(lines: list[bytes]) -> int:
    """Index at which a new inner attribute goes: right after the file's header (comments, `//!`, inner
    attributes, which may span lines), before the blank line that separates it from the first item, as
    rustfmt keeps them together."""
    first_item = len(lines)
    index = 0
    while index < len(lines):
        text = lines[index].decode("utf-8", errors="replace").strip()
        if text.startswith("#!["):
            depth = text.count("[") - text.count("]")
            index += 1
            while depth > 0 and index < len(lines):
                row = lines[index].decode("utf-8", errors="replace")
                depth += row.count("[") - row.count("]")
                index += 1
        elif not text or text.startswith(("//", "/*", "*")):
            index += 1
        else:
            first_item = index
            break
    while first_item > 0 and not lines[first_item - 1].strip():
        first_item -= 1
    return first_item


def _indent_of(raw: bytes) -> str:
    text = raw.decode("utf-8", errors="replace").rstrip("\r")
    return text[: len(text) - len(text.lstrip())]


def plan_rust_allows(repo: Path, findings: list[tuple[str, int, str]], is_test, date: str,
                     kind: str = "expect") -> dict:
    """Where to put the baseline attributes (`expect` or `allow`, see baseline_attr_kind; test modules always
    get `allow`: they have no limit to expect): {"edits": {path: [(line index, attribute text)]}, "manual": [...], "generated": [...]}.
    A source finding gets an allow above its function; a finding in a test file gets one inner `#![allow]` at the
    top of the file; a finding in an inline `#[cfg(test)] mod` gets one allow under that module's `#[cfg(test)]`
    line (both lints, so only modules that already hold a long test are touched)."""
    reason = f"guardrails baseline {date}"
    source: dict[tuple[str, int], set] = {}
    tests: dict[tuple[str, int], set] = {}  # (path, anchor line index; -1 = file head) -> lints
    manual: list[str] = []
    generated: list[str] = []
    seen: set = set()
    for name, line, lint in findings:
        path = Path(os.path.normpath(Path(name) if Path(name).is_absolute() else repo / name))
        rel = relative_posix(repo, str(path))
        if not name.endswith(".rs") or rel.startswith("..") or not path.is_file() or not line:
            continue
        if (rel, line, lint) in seen:
            continue
        seen.add((rel, line, lint))
        text_lines = _read(path).splitlines()
        if any(GENERATED_MARKER.search(head) for head in text_lines[:10]):
            generated.append(f"{rel}:{line} {lint}")
        elif is_test(rel):
            tests.setdefault((rel, -1), set()).add(lint)
        elif is_test(rel, line):
            anchor = max(at for at in cfg_test_mod_lines(text_lines) if at <= line)
            tests.setdefault((rel, anchor - 1), set()).add(lint)
        else:
            source.setdefault((rel, line), set()).add(lint)
    edits: dict[str, list[tuple[int, str]]] = {}
    for (rel, line), lints in source.items():
        raw = (repo / rel).read_bytes().split(b"\n")[line - 1]
        edits.setdefault(rel, []).append((line - 1, _allow_attr(lints, reason, _indent_of(raw), kind=kind)))
    both = set(RUST_GUARD_LINTS)
    for (rel, anchor), _lints in tests.items():
        raw_lines = (repo / rel).read_bytes().split(b"\n")
        test_reason = TESTS_REASON
        if anchor < 0:
            index = _inner_attr_index(raw_lines)
            attr = _allow_attr(both, test_reason, inner=True)
            edits.setdefault(rel, []).append((index, attr + "\n" if index == 0 else attr))
        else:
            edits.setdefault(rel, []).append((anchor + 1, _allow_attr(both, test_reason,
                                                                      _indent_of(raw_lines[anchor]))))
    return {"edits": edits, "manual": sorted(manual), "generated": sorted(generated)}


def apply_rust_allows(repo: Path, edits: dict) -> None:
    """Insert the planned lines, keeping each file's line ending; later lines first so indexes stay valid."""
    for rel, items in edits.items():
        data = (repo / rel).read_bytes()
        crlf = b"\r\n" in data
        lines = data.split(b"\n")
        for index, text in sorted(items, key=lambda item: -item[0]):
            for row in reversed(text.split("\n")):
                lines.insert(index, row.encode("utf-8") + (b"\r" if crlf else b""))
        (repo / rel).write_bytes(b"\n".join(lines))


def baseline_attr_kind(repo: Path) -> str:
    """`expect` (stable since Rust 1.81): clippy then warns when the lint no longer fires, so a fixed function
    forces its line out and the baseline only shrinks. `allow` for older toolchains or when rustc is unknown."""
    out, _err = _run(["rustc", "--version"], repo)
    match = re.search(r"rustc 1\.(\d+)", out or "")
    return "expect" if match and int(match.group(1)) >= 81 else "allow"


def baseline_rust(repo: Path, clippy_args: list[list[str]], date: str, apply: bool) -> dict:
    """Run clippy (the repo's own thresholds, the guarded lints forced to warn) once per argument set and plan
    or apply the allows. Findings from several runs (feature sets) are merged by file and line."""
    findings: list[tuple[str, int, str]] = []
    errors: list[str] = []
    for args in clippy_args or [["--workspace", "--all-targets"]]:
        out, err = _run(["cargo", "clippy", *args, "--message-format", "json", "--",
                         "-W", "clippy::too_many_lines", "-W", "clippy::cognitive_complexity"], repo)
        if out is None or not any(line.startswith("{") for line in out.splitlines()):
            errors.append(f"cargo clippy {' '.join(args)}: no JSON output. {err or out or ''}".strip())
        else:
            findings.extend(clippy_lint_findings(out))
    plan = plan_rust_allows(repo, findings, test_matcher(repo, DEFAULT_TEST_GLOBS), date,
                            baseline_attr_kind(repo))
    if apply and not errors:
        apply_rust_allows(repo, plan["edits"])
    plan["errors"] = errors
    plan["applied"] = bool(apply and not errors)
    return plan


# ---------- command line ----------

def _render_detect(stacks: dict) -> str:
    if not stacks:
        return "No source files for a supported language found."
    lines = []
    for lang, info in stacks.items():
        state = "ready" if info["configured"] and info["available"] else (
            "configured, tool missing" if info["configured"] else "no linter config found")
        lines.append(f"{lang}: {info['files']} files, {info['lines']} lines | {info['linter']} | {state}")
    return "\n".join(lines)


def _render_measure(data: dict) -> str:
    lines = []
    for lang, rows in data.items():
        lines.append(f"[{lang}]")
        for row in rows:
            if row.get("error"):
                lines.append(f"  {row['rule']} ({row['tool']}): {row['error']}")
                continue
            above = ", ".join(f">{t}: {n}" for t, n in row["above"].items())
            lines.append(f"  {row['rule']} [{row['scope']}] ({row['tool']}): n={row['count']} p50={row['p50']} p90={row['p90']} "
                         f"p95={row['p95']} max={row['max']} | {above} | proposed={row['proposed']} "
                         f"(default {row['default']}, ceiling {row['ceiling']}), "
                         f"{row['offenders_at_proposed']} would be baselined")
            lines.extend(f"      {t['path']}:{t['line']} {t['value']}" for t in row["top"])
    return "\n".join(lines) or "Nothing to measure."


def _render_report(data: dict) -> str:
    lines = []
    for lang, entry in data.items():
        lines.append(f"[{lang}]")
        lines.append(f"  baseline left: {entry['baseline'] or 'none found'}")
        lines.append(f"  new violations: {entry['new'] or 'none'}")
        lines.extend(f"  could not check: {e}" for e in entry["errors"])
    return "\n".join(lines) or "Nothing to report."


def _render_baseline_rust(plan: dict) -> str:
    edits = sorted((rel, index + 1, text) for rel, items in plan["edits"].items() for index, text in items)
    state = "applied" if plan["applied"] else "dry run (add --apply to write)"
    lines = [f"{state}: {len(edits)} allow attribute(s) in {len(plan['edits'])} file(s)"]
    lines.extend(f"  {rel}:{line} {text.strip().replace(chr(10), ' ')}" for rel, line, text in edits)
    for title, key in (("generated files, fix the generator instead", "generated"),
                       ("could not place, handle by hand", "manual"), ("could not run", "errors")):
        if plan[key]:
            lines.append(f"{title}:")
            lines.extend(f"  {item}" for item in plan[key])
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    usage = ("usage: guardrails.py detect [repo] | measure [repo] [--lang L ...] [--tests GLOB ...] "
             "[--top N] [--json] | report [repo] [--json] | baseline-rust [repo] [--date D] "
             "[--clippy-args ARGS]... [--apply]")
    if not argv or argv[0] not in ("detect", "measure", "report", "baseline-rust"):
        print(usage, file=sys.stderr)
        return EXIT_USAGE
    command, rest = argv[0], argv[1:]
    as_json, langs, test_globs, positional, top = False, [], [], [], None
    clippy_args, date, apply = [], datetime.date.today().isoformat(), False
    index = 0
    while index < len(rest):
        arg = rest[index]
        if arg == "--json":
            as_json = True
        elif arg == "--lang" and index + 1 < len(rest):
            index += 1
            langs.append(rest[index])
        elif arg == "--top" and index + 1 < len(rest) and rest[index + 1].isdigit():
            index += 1
            top = int(rest[index])
        elif arg == "--apply":
            apply = True
        elif arg == "--date" and index + 1 < len(rest):
            index += 1
            date = rest[index]
        elif arg == "--clippy-args" and index + 1 < len(rest):
            index += 1
            clippy_args.append(shlex.split(rest[index]))
        elif arg == "--tests" and index + 1 < len(rest):
            index += 1
            test_globs.append(rest[index])
        elif arg.startswith("-"):
            print(usage, file=sys.stderr)
            return EXIT_USAGE
        else:
            positional.append(arg)
        index += 1
    if len(positional) > 1:
        print(usage, file=sys.stderr)
        return EXIT_USAGE
    repo = Path(positional[0] if positional else ".").resolve()
    if not repo.is_dir():
        print(f"Not a directory: {repo}", file=sys.stderr)
        return EXIT_USAGE
    if command == "detect":
        data, render = detect(repo), _render_detect
    elif command == "measure":
        data, render = measure(repo, langs or None, test_globs or None,
                            top if top is not None else (None if as_json else DEFAULT_TOP)), _render_measure
    elif command == "baseline-rust":
        data, render = baseline_rust(repo, clippy_args, date, apply), _render_baseline_rust
    else:
        data, render = report(repo), _render_report
    print(json.dumps(data, indent=2) if as_json else render(data))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
