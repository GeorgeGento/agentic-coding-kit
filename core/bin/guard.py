#!/usr/bin/env python3
"""Guard for agent tool calls: blocks secret-file reads, asks before destructive commands.

Rules that must hold are enforced here instead of relying on the model obeying text.
Silent for ordinary work; a block always names the allowed alternative. Python stdlib only.

Usage:
    python guard.py hook            # pre-tool hook (JSON on stdin) -> decision JSON, or nothing
    python guard.py check <tool>    # path or command on stdin -> "deny\\t<why>" / "ask\\t<why>" / nothing
                                    # tool: read | edit | write | grep | bash | powershell

Rules (name: decision):
    env-file          deny   read/edit/print of .env files (.env.example and other templates are fine)
    secret-file       deny   keys and credential files (*.pem, *.key, id_rsa, .npmrc, ~/.ssh, ~/.aws, ...)
    env-dump          deny   printing the whole environment (bare env/printenv, Env:, docker compose config)
    delete-outside    deny   recursive delete outside the project (or of a home / drive root)
    delete-recursive  ask    recursive delete inside the project
    db-destructive    ask    DROP / TRUNCATE / DELETE without WHERE / FLUSHALL / dropDatabase
    git-destructive   ask    push --force, reset --hard, clean -f, add -A / add .
    infra-destroy     ask    terraform/pulumi destroy, kubectl delete, cloud CLI deletes, docker volume removal
    upload            ask    sending a file or piped output to a remote host (curl, scp, ...)

Settings (`[guard]` in ~/.agent-memory/settings.toml, or the file AW_SETTINGS names). They live
outside every repo on purpose: a repo must not be able to switch its own guard off.
    enabled = false
    [guard.projects."C:/path/to/project"]
    allow = ["env-file"]            # rule names this project may break without a block

It matches known command shapes: a script that opens a secret file itself gets through.
It is one layer, not a sandbox.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

ENV_SETTINGS = "AW_SETTINGS"
DEFAULT_SETTINGS = Path.home() / ".agent-memory" / "settings.toml"
SETTINGS_TABLE = "guard"
EXIT_USAGE = 2
MAX_NESTING = 3
DENY, ASK = "deny", "ask"
HOOK_EVENT = "PreToolUse"
IS_WINDOWS = os.name == "nt"

ALLOW_HINT = (' The user can allow this for one project: allow = ["{rule}"] under '
              '[guard.projects."<project path>"] in settings.toml.')
# rule -> (decision, message). The message says what to do instead.
RULES: dict[str, tuple[str, str]] = {
    "env-file": (DENY, "{detail}: .env files hold secrets and are off-limits. Use the project's own "
                       "config loader (the db-query skill shows how); .env.example is readable; "
                       "the user edits .env themselves."),
    "secret-file": (DENY, "{detail}: key and credential files are off-limits. Ask the user for the "
                          "one value you need, or use the tool that already reads this file."),
    "env-dump": (DENY, "{detail}: this prints every environment variable, secrets included. "
                       "Print one named, non-secret variable instead."),
    "delete-outside": (DENY, "{detail}: recursive delete outside the project. Delete only inside the "
                             "project or your own temp folder, or ask the user to run it."),
    "delete-recursive": (ASK, "{detail}: recursive delete; confirm the target."),
    "db-destructive": (ASK, "{detail}: destroys database data. Confirm the database and that the "
                            "user asked for it."),
    "git-destructive": (ASK, "{detail}: rewrites history, discards work or stages everything. "
                             "Only on the user's explicit instruction."),
    "infra-destroy": (ASK, "{detail}: destroys infrastructure or volumes. Only on the user's "
                           "explicit instruction."),
    "upload": (ASK, "{detail}: sends local data to a remote host. Confirm what is sent and where."),
}

# --- secret files ----------------------------------------------------------------
ENV_FILE = re.compile(r"^(?:.*\.env|\.env\..+|\.envrc)$")
ENV_TEMPLATE = re.compile(r"\.(?:example|sample|template|dist|defaults?|schema)$")
SECRET_FILE = re.compile(
    r"(?:\.(?:pem|key|p12|pfx|jks|keystore)|^id_(?:rsa|dsa|ecdsa|ed25519)|^\.npmrc|^\.netrc|^\.pypirc"
    r"|^\.git-credentials|^credentials(?:\.(?:json|ya?ml|toml|ini|csv))?|^secrets?\.(?:json|ya?ml|toml|env))$")
SECRET_DIRS = frozenset({".ssh", ".aws", ".gnupg"})
PATH_SEPARATOR = re.compile(r"[\\/]+")


def secret_rule(path: str) -> str | None:
    """'env-file' or 'secret-file' when `path` names a secret file, else None.

    Only the name and the folder names are looked at, so relative paths, `..` and
    either slash direction give the same answer.

    Example:
        >>> secret_rule("./api/../.env.local"), secret_rule(".env.example"), secret_rule("src/app.ts")
        ('env-file', None, None)
    """
    parts = [part.lower() for part in PATH_SEPARATOR.split(path.strip().strip("\"'")) if part]
    if not parts:
        return None
    name = parts[-1]
    if ENV_FILE.match(name) and not ENV_TEMPLATE.search(name):
        return "env-file"
    if SECRET_FILE.search(name) or SECRET_DIRS.intersection(parts):
        return "secret-file"
    return None


# --- shell parsing ---------------------------------------------------------------
@dataclass(frozen=True)
class Finding:
    rule: str
    detail: str


@dataclass(frozen=True)
class Segment:
    """One command of a pipeline or list; `piped` = it reads the previous command's output."""
    tokens: tuple[str, ...]
    piped: bool


LEXER = re.compile(r"(?P<sep>\|\||&&|[;|\n&])|(?P<word>(?:[^\s\"';|&]+|\"(?:[^\"\\]|\\.)*\"|'[^']*')+)")
QUOTED = re.compile(r"\"((?:[^\"\\]|\\.)*)\"|'([^']*)'")
ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
COMMAND_PREFIXES = frozenset({"sudo", "command", "exec", "time", "nohup", "env"})
EXECUTABLE_SUFFIX = re.compile(r"\.(?:exe|cmd|bat|ps1|sh)$")


def _unquote(word: str) -> str:
    return QUOTED.sub(lambda m: m.group(1) if m.group(1) is not None else m.group(2), word)


def split_segments(command: str) -> list[Segment]:
    """Split a shell command line on `;`, `&&`, `||`, `|`, `&` and newlines, outside quotes."""
    segments: list[Segment] = []
    tokens: list[str] = []
    piped = False
    for match in LEXER.finditer(command):
        if match.group("word") is not None:
            tokens.append(_unquote(match.group("word")))
            continue
        if tokens:
            segments.append(Segment(tuple(tokens), piped))
        tokens, piped = [], match.group("sep") == "|"
    if tokens:
        segments.append(Segment(tuple(tokens), piped))
    return segments


def _strip_prefixes(tokens: tuple[str, ...]) -> tuple[str, ...]:
    """Drop leading `VAR=x`, `sudo`, `env VAR=x` and the like; a bare `env` stays."""
    index = 0
    while index < len(tokens) - 1:
        token, following = tokens[index].lower(), tokens[index + 1]
        # `env` is a prefix only when it sets a variable or takes a flag: `env > all.txt` is a dump.
        runs_command = ENV_ASSIGNMENT.match(following) or following.startswith("-")
        if not (ENV_ASSIGNMENT.match(tokens[index]) or (token in COMMAND_PREFIXES and (token != "env" or runs_command))):
            break
        index += 1
    return tokens[index:]


def _command_name(token: str) -> str:
    """'get-content' for `(Get-Content`, 'python' for `C:/py/python.exe`."""
    return EXECUTABLE_SUFFIX.sub("", PATH_SEPARATOR.split(token.lower().lstrip("({"))[-1])


# --- rule: secret files reached through the shell ---------------------------------
READERS = frozenset({
    "cat", "type", "less", "more", "head", "tail", "bat", "nl", "strings", "xxd", "od", "hexdump",
    "grep", "egrep", "fgrep", "rg", "ag", "findstr", "awk", "sed", "cut", "sort", "uniq", "tee",
    "base64", "jq", "yq", "diff", "wc", "vi", "vim", "nano", "code", "notepad",
    "get-content", "gc", "select-string", "sls", "import-csv", "out-file", "set-content", "add-content",
})
# The last path is the destination; a secret file may be written there (e.g. from .env.example).
COPIERS = frozenset({"cp", "copy", "mv", "move", "scp", "rsync", "copy-item", "cpi", "move-item", "mi",
                     "xcopy", "robocopy", "ln"})
GIT_CONTENT_COMMANDS = frozenset({"show", "diff", "add", "blame", "cat-file", "grep", "log"})
INTERPRETERS = frozenset({"python", "python3", "py", "node", "ruby", "perl", "php", "deno", "bun"})
INLINE_CODE_FLAGS = frozenset({"-c", "-e", "-r", "-p", "--eval", "--print"})
STRING_LITERAL = re.compile(r"[\"']([^\"'\n]{1,200})[\"']")
TOKEN_EDGES = "()`<>@,;"
# Their first plain argument is a pattern or program, not a file: `grep process.env src`, `jq .env x.json`.
PROGRAM_FIRST = frozenset({"grep", "egrep", "fgrep", "rg", "ag", "findstr", "select-string", "sls",
                           "sed", "awk", "jq", "yq"})
# With one of these the pattern is given by flag, so every plain argument is a file.
PATTERN_FLAGS = frozenset({"-e", "--regexp", "-f", "--file", "-pattern"})
# The value of these is a pattern or a filter, never a file that gets read.
NON_PATH_VALUE_FLAGS = frozenset({"-e", "--regexp", "-g", "--glob", "--iglob", "--exclude", "--exclude-dir",
                                  "--include", "-t", "--type", "-S", "-G", "--grep", "-pattern"})
# Readers that often sit in the middle of a PowerShell line: `$c = Get-Content .env`.
INLINE_READERS = frozenset({"get-content", "gc", "select-string", "sls", "import-csv", "cat"})
REDIRECT = re.compile(r"^\d?(?:<|>{1,2})(?!<)(?P<target>[^<>&].*)$")
REDIRECT_OPERATORS = frozenset({"<", ">", ">>"})
# A file opened by name in code: `[IO.File]::ReadAllText(".env")`, `readFileSync('.env')`.
FILE_READ_CALL = re.compile(
    r"(?:ReadAll(?:Text|Lines|Bytes)|readFileSync|readFile|\bopen)\s*\(\s*[\"']([^\"'\n]{1,200})[\"']",
    re.IGNORECASE)


def _path_candidates(token: str) -> list[str]:
    """Spellings of a token that may be a path: `--file=.env`, `@.env`, `HEAD:.env`, `.env*`."""
    stripped = token.strip(TOKEN_EDGES)
    candidates = [stripped]
    for separator in ("=", ":"):
        if separator in stripped:
            candidates.append(stripped.rsplit(separator, 1)[1].strip(TOKEN_EDGES))
    # `cat .env*` reads .env: test the name without its wildcards too.
    return candidates + [re.sub(r"[*?]", "", candidate) for candidate in candidates
                         if "*" in candidate or "?" in candidate]


def _flag_name(arg: str) -> str:
    """The flag without its `=value`; long flags lower-cased (PowerShell), short ones as typed (`-S` is not `-s`)."""
    flag = arg.split("=", 1)[0]
    return flag.lower() if len(flag) > 2 else flag


def _file_operands(args: tuple[str, ...], program_first: bool) -> list[str]:
    """The arguments that may name a file that is read: no patterns, no filter values, no `!exclusions`."""
    pattern_pending = program_first and not any(_flag_name(arg) in PATTERN_FLAGS for arg in args)
    operands, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif _flag_name(arg) in NON_PATH_VALUE_FLAGS:
            skip = "=" not in arg
        elif arg.startswith("!"):
            continue
        elif pattern_pending and not arg.startswith("-"):
            pattern_pending = False
        else:
            operands.append(arg)
    return operands


def _secret_in(tokens) -> Finding | None:
    for token in tokens:
        for candidate in _path_candidates(token):
            rule = secret_rule(candidate)
            if rule:
                return Finding(rule, candidate)
    return None


def _secret_file_findings(name: str, args: tuple[str, ...]) -> list[Finding]:
    found: Finding | None = None
    if name in READERS:
        found = _secret_in(_file_operands(args, name in PROGRAM_FIRST))
    elif name in COPIERS:
        paths = [arg for arg in args if not arg.startswith("-")]
        found = _secret_in(paths[:-1])
    elif name == "git":
        subcommand, rest = _git_subcommand(args)
        if subcommand in GIT_CONTENT_COMMANDS:
            found = _secret_in(_file_operands(rest, subcommand == "grep"))
    elif name in INTERPRETERS:
        for flag, code in zip(args, args[1:]):
            if flag in INLINE_CODE_FLAGS:
                found = found or _secret_in(STRING_LITERAL.findall(code))
    if not found:  # a reader later in the line: `$c = Get-Content .env`, `foreach ($l in (gc .env))`
        for index, arg in enumerate(args):
            if _command_name(arg) in INLINE_READERS:
                found = _secret_in(_file_operands(args[index + 1:], False))
                break
    if not found:  # redirection works with any command: `mail x < .env`, `echo KEY=1 >> .env`
        redirected = [match.group("target") for match in map(REDIRECT.match, args) if match]
        redirected += [after for before, after in zip(args, args[1:]) if before in REDIRECT_OPERATORS]
        found = _secret_in(redirected)
    return [found] if found else []


# --- rule: dumping the environment ------------------------------------------------
ENV_DRIVE = re.compile(r"^env:[\\/*]?$", re.IGNORECASE)
BARE_ENV_COMMANDS = frozenset({"env", "printenv", "set"})
# `env | grep NODE` shows a few lines, and the redactor masks secret-named ones.
OUTPUT_FILTERS = frozenset({"grep", "egrep", "rg", "findstr", "select-string", "sls"})
# `docker compose config` forms that print names only, no values.
COMPOSE_NAMES_ONLY = frozenset({"--services", "--quiet", "-q", "--profiles", "--images", "--volumes", "--hash"})


def _env_dump_findings(name: str, args: tuple[str, ...], filtered: bool) -> list[Finding]:
    """`filtered`: the output is piped into a search command."""
    lowered = [arg.lower() for arg in args]
    if filtered:
        return []
    # `env > all.txt` is still the whole environment: redirections are not arguments.
    plain = [arg for index, arg in enumerate(args)
             if not REDIRECT.match(arg) and arg not in REDIRECT_OPERATORS
             and not (index and args[index - 1] in REDIRECT_OPERATORS)]
    if name in BARE_ENV_COMMANDS and not plain:
        return [Finding("env-dump", name)]
    if any(ENV_DRIVE.match(arg) for arg in args):
        return [Finding("env-dump", f"{name} Env:")]
    compose = (name == "docker" and lowered[:2] == ["compose", "config"]) or (
        name == "docker-compose" and lowered[:1] == ["config"])
    if compose and not COMPOSE_NAMES_ONLY.intersection(lowered):
        return [Finding("env-dump", "docker compose config")]
    return []


# --- rule: recursive delete -------------------------------------------------------
DELETERS = frozenset({"rm", "remove-item", "ri", "del", "erase", "rd", "rmdir"})
# cmd-style switches (`/s`, `/q`) exist only for these; elsewhere `/c` may be a real path.
SLASH_SWITCH_DELETERS = frozenset({"del", "erase", "rd", "rmdir"})
SLASH_SWITCH = re.compile(r"^/[a-zA-Z]$")
# `-Recurse` and its PowerShell abbreviations, or a POSIX flag cluster with r/R (`-rf`, `-R`).
# `-Force` is neither.
RECURSE_FLAG = re.compile(r"^(?:--recursive|-r(?:e(?:c(?:u(?:r(?:s(?:e)?)?)?)?)?)?|-(?=[a-z]{1,3}$)[a-z]*r[a-z]*)$",
                          re.IGNORECASE)
# PowerShell parameters whose next token is a value, not a path to delete.
VALUE_FLAGS = frozenset({"-erroraction", "-ea", "-include", "-exclude", "-filter", "-warningaction"})
PATH_FLAG_WITH_VALUE = re.compile(r"^-(?:path|literalpath|lp):(?P<value>.+)$", re.IGNORECASE)
HOME_VARIABLES = re.compile(r"^(?:~|\$HOME|\$\{HOME\}|\$env:USERPROFILE|\$env:HOME|%USERPROFILE%)(?=$|[\\/])",
                            re.IGNORECASE)
TEMP_VARIABLES = re.compile(
    r"^(?:/tmp|\$TMPDIR|\$\{TMPDIR\}|\$env:TEMP|\$env:TMP|%TEMP%|%TMP%)(?=$|[\\/])", re.IGNORECASE)
UNRESOLVED = re.compile(r"[$%`]")
MSYS_DRIVE = re.compile(r"^/([A-Za-z])(?=$|/)")
TRAILING_WILDCARD = re.compile(r"[\\/]\*+$")


def _delete_targets(name: str, args: tuple[str, ...]) -> list[str] | None:
    """Paths a recursive delete would remove, or None when the command is not one."""
    if name not in DELETERS:
        return None
    slash_switches = name in SLASH_SWITCH_DELETERS
    if not any(RECURSE_FLAG.match(arg) or (slash_switches and arg.lower() == "/s") for arg in args):
        return None
    targets, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg.lower() in VALUE_FLAGS:
            skip = True
        elif PATH_FLAG_WITH_VALUE.match(arg):  # `-Path:dist`
            targets.extend(part for part in PATH_FLAG_WITH_VALUE.match(arg).group("value").split(",") if part)
        elif not arg.startswith("-") and not (slash_switches and SLASH_SWITCH.match(arg)):
            targets.extend(part for part in arg.split(",") if part)
    return targets


def _canonical(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _is_within(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def project_root(cwd: str) -> str:
    """The folder holding `.git` at or above `cwd`, else `cwd`."""
    start = Path(cwd)
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return str(candidate)
    return cwd


def classify_delete(target: str, cwd: str, home: str | None = None, temp: str | None = None) -> str | None:
    """'delete-outside', 'delete-recursive' or None (inside the temp folder: fine) for one target."""
    home = home or str(Path.home())
    temp = temp or tempfile.gettempdir()
    # `dir/*` empties `dir`, so it counts as `dir`; `/*` is the root itself.
    expanded = TRAILING_WILDCARD.sub("", target) or os.sep
    expanded = HOME_VARIABLES.sub(lambda m: home, expanded)
    expanded = TEMP_VARIABLES.sub(lambda m: temp, expanded)
    if UNRESOLVED.search(expanded):
        return "delete-recursive"  # a variable we can't resolve: let the user look
    if IS_WINDOWS:
        expanded = MSYS_DRIVE.sub(lambda m: f"{m.group(1)}:", expanded)
    path = _canonical(os.path.join(cwd, expanded))
    project, home_path, temp_path = _canonical(project_root(cwd)), _canonical(home), _canonical(temp)
    if os.path.dirname(path) == path or _is_within(home_path, path):
        return "delete-outside"  # a filesystem or drive root, the home folder or a parent of it
    if _is_within(path, project):
        return "delete-recursive"
    if _is_within(project, path):
        return "delete-outside"  # a parent of the project, even when the project lives in temp
    if _is_within(path, temp_path) and path != temp_path:
        return None
    return "delete-outside"


def _delete_findings(name: str, args: tuple[str, ...], cwd: str) -> list[Finding]:
    targets = _delete_targets(name, args)
    if targets is None:
        return []
    findings = []
    for target in targets:
        rule = classify_delete(target, cwd)
        if rule:
            findings.append(Finding(rule, f"{name} {target}"))
    return findings


# --- rule: destructive database statements ----------------------------------------
DB_DESTRUCTIVE = re.compile(
    r"\bdrop\s+(?:table|database|schema|collection|index|view|user|role)\b|\btruncate\s+(?:table\s+)?[\w.\"`\[]"
    r"|\bdelete\s+from\s+[\w.\"`\[\]]+(?![^;]*\bwhere\b)|\bflush(?:all|db)\b"
    r"|\bdropDatabase\s*\(|\.drop\s*\(\s*\)|\.(?:deleteMany|remove)\s*\(\s*\{\s*\}\s*\)",
    re.IGNORECASE)
# The statement only counts when a database client is there to run it: a commit message,
# a search or a migration file being written merely mentions it.
DB_CLIENTS = frozenset({"psql", "mysql", "mariadb", "sqlite3", "sqlcmd", "mongosh", "mongo", "redis-cli",
                        "cockroach", "clickhouse-client"})
# Tool commands that wipe a database without any SQL on the command line.
DB_TOOL_RESET = re.compile(
    r"\bprisma\s+migrate\s+reset\b|--force-reset\b|\bmanage\.py\s+flush\b|\bschema:drop\b|\bdb:drop\b"
    r"|\bmigrate:fresh\b", re.IGNORECASE)
TEXT_ONLY_COMMANDS = frozenset({"grep", "egrep", "fgrep", "rg", "ag", "findstr", "select-string", "sls",
                                "echo", "write-output", "write-host", "printf", "git", "gh", "cat", "tee"})


def _db_finding(text: str) -> list[Finding]:
    match = DB_DESTRUCTIVE.search(text)
    return [Finding("db-destructive", " ".join(match.group(0).split()))] if match else []


def _db_findings(command: str, segments: list["Segment"]) -> list[Finding]:
    """Destructive statements a database client or inline script would run, and tool resets.

    With a client anywhere on the line the whole line is read, so a statement piped in
    (`echo "DROP TABLE x" | psql`) or given as a here-document counts too.
    """
    findings: list[Finding] = []
    names = []
    for segment in segments:
        tokens = _strip_prefixes(segment.tokens)
        name = _command_name(tokens[0])
        names.append(name)
        text = " ".join(tokens)
        if name in INTERPRETERS and INLINE_CODE_FLAGS.intersection(tokens[1:]):
            findings += _db_finding(text)
        if name not in TEXT_ONLY_COMMANDS and DB_TOOL_RESET.search(text):
            findings.append(Finding("db-destructive", " ".join(DB_TOOL_RESET.search(text).group(0).split())))
    if DB_CLIENTS.intersection(names):
        findings += _db_finding(command)
    return findings[:1]


# --- rule: git ----------------------------------------------------------------------
GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})


def _git_subcommand(args: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    """('push', ('--force', 'origin')) for `git -C repo push --force origin`."""
    index = 0
    while index < len(args):
        if args[index] in GIT_VALUE_OPTIONS:
            index += 2
        elif args[index].startswith("-"):
            index += 1
        else:
            return args[index].lower(), args[index + 1:]
    return "", ()


def _short_flag(args: tuple[str, ...], letter: str) -> bool:
    return any(arg.startswith("-") and not arg.startswith("--") and letter in arg for arg in args)


def _git_findings(args: tuple[str, ...]) -> list[Finding]:
    subcommand, rest = _git_subcommand(args)
    risky = (
        (subcommand == "push" and (_short_flag(rest, "f") or any(
            arg.startswith("--force") or (arg.startswith("+") and len(arg) > 1) for arg in rest)))
        or (subcommand == "reset" and "--hard" in rest)
        or (subcommand == "clean" and (_short_flag(rest, "f") or "--force" in rest))
        or (subcommand == "add" and any(arg in ("-A", "--all", ".") for arg in rest))
    )
    return [Finding("git-destructive", " ".join(("git", subcommand, *rest)))] if risky else []


# --- rule: infrastructure -----------------------------------------------------------
CLOUD_CLIS = frozenset({"aws", "az", "gcloud", "doctl", "flyctl", "fly", "railway", "heroku"})
# `delete-bucket`, `rb`, and the `apps:destroy` / `pg:reset` colon form.
CLOUD_DELETE = re.compile(r"^(?:delete|destroy|terminate|purge|rb|rm|remove)(?:-|$)|:(?:destroy|delete|reset)$",
                          re.IGNORECASE)
COMPOSE_VOLUME_FLAGS = frozenset({"-v", "--volumes"})


def _infra_findings(name: str, args: tuple[str, ...]) -> list[Finding]:
    lowered = [arg.lower() for arg in args]
    words = [arg for arg in lowered if not arg.startswith("-")]
    compose_down = (name == "docker" and words[:2] == ["compose", "down"]) or (
        name == "docker-compose" and words[:1] == ["down"])
    risky = (
        (name in ("terraform", "tofu", "pulumi") and ("destroy" in words or "-destroy" in lowered))
        or (name == "kubectl" and words[:1] == ["delete"])
        or (name == "helm" and words[:1] in (["uninstall"], ["delete"]))
        or (name in CLOUD_CLIS and any(CLOUD_DELETE.search(word) for word in words))
        or (name == "docker" and (words[:2] in (["volume", "rm"], ["volume", "prune"], ["system", "prune"])))
        or (compose_down and COMPOSE_VOLUME_FLAGS.intersection(args))
    )
    return [Finding("infra-destroy", " ".join((name, *args)))] if risky else []


# --- rule: uploads ------------------------------------------------------------------
# The host of a URL argument, not the word anywhere (`https://evil.example/localhost` is remote).
LOCAL_HOST = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)(?:[:/?]|$)",
                        re.IGNORECASE)
REMOTE_PATH = re.compile(r"^[^\\/:]{2,}:")  # `user@host:/path`; a drive letter (`C:`) is one character
NETWORK_SINKS = frozenset({"curl", "wget", "nc", "ncat", "netcat", "invoke-webrequest", "iwr",
                           "invoke-restmethod", "irm"})
REMOTE_COPIERS = frozenset({"scp", "sftp", "ftp"})
CURL_DATA_FLAGS = frozenset({"-d", "--data", "--data-binary", "--data-urlencode"})
CURL_FORM_FLAGS = frozenset({"-F", "--form"})
CURL_FILE_FLAGS = frozenset({"-T", "--upload-file"})
FORM_FILE = re.compile(r"=[@<]")
WEB_REQUEST_FILE_FLAG = "-infile"


def _upload_findings(name: str, args: tuple[str, ...], piped: bool) -> list[Finding]:
    if any(LOCAL_HOST.match(arg) for arg in args):
        return []  # talking to a local dev server is ordinary testing
    if name in REMOTE_COPIERS:  # only sending counts: `scp host:/a .` is a download
        paths = [arg for arg in args if not arg.startswith("-")]
        sends = name != "scp" or (bool(paths) and bool(REMOTE_PATH.match(paths[-1])))
        return [Finding("upload", " ".join((name, *args))[:120])] if sends else []
    sends_file = False
    if name == "curl":
        for index, arg in enumerate(args):
            flag, _, inline = arg.partition("=")
            value = inline or (args[index + 1] if index + 1 < len(args) else "")
            # `-d @file` reads a file; `-d '{"mail":"a@b.io"}'` is an ordinary request body.
            if (flag in CURL_FILE_FLAGS or (flag in CURL_DATA_FLAGS and value.startswith("@"))
                    or (flag in CURL_FORM_FLAGS and FORM_FILE.search(value))
                    or arg.startswith("-d@") or (arg.startswith("-F") and FORM_FILE.search(arg))):
                sends_file = True
    elif name == "wget":
        sends_file = any(arg.startswith("--post-file") or arg.startswith("--body-file") for arg in args)
    elif name in ("invoke-webrequest", "iwr", "invoke-restmethod", "irm"):
        sends_file = any(arg.lower() == WEB_REQUEST_FILE_FLAG for arg in args)
    if sends_file or (piped and name in NETWORK_SINKS):
        return [Finding("upload", " ".join((name, *args))[:120])]
    return []


# --- commands inside commands ---------------------------------------------------------
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "powershell", "pwsh", "cmd"})
SHELL_COMMAND_FLAGS = frozenset({"-c", "-lc", "-command", "/c", "/k"})
# Anchored at the start: text that merely mentions the wrapper must not hide what precedes it.
HEAVY_BASH = re.compile(r"^\"[^\"]*\" \"[^\"]*heavy\.py\" run (?:--raw )?--shell \w+ -- (?P<quoted>.+)$",
                        re.DOTALL)
HEAVY_POWERSHELL = re.compile(r"^\$env:AW_HEAVY_CMD = '(?P<literal>(?:[^']|'')*)';")
# `$(...)` and backtick bodies run as commands of their own.
SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")


def unwrap_queued(command: str) -> str:
    """The original command when the heavy queue already wrapped it, else `command`."""
    powershell = HEAVY_POWERSHELL.match(command)
    if powershell:
        return powershell.group("literal").replace("''", "'")
    bash = HEAVY_BASH.match(command)
    if bash:
        try:
            return shlex.split(bash.group("quoted"))[0]
        except (ValueError, IndexError):
            return command
    return command


def check_command(command: str, cwd: str, depth: int = 0) -> list[Finding]:
    """Every rule a shell command line breaks (bash or PowerShell syntax)."""
    command = unwrap_queued(command)
    segments = split_segments(command)
    findings: list[Finding] = _db_findings(command, segments)
    for path in FILE_READ_CALL.findall(command):
        rule = secret_rule(path)
        if rule:
            findings.append(Finding(rule, path))
    for index, segment in enumerate(segments):
        tokens = _strip_prefixes(segment.tokens)
        name, args = _command_name(tokens[0]), tokens[1:]
        following = segments[index + 1] if index + 1 < len(segments) else None
        filtered = bool(following and following.piped
                        and _command_name(_strip_prefixes(following.tokens)[0]) in OUTPUT_FILTERS)
        findings += _secret_file_findings(name, args)
        findings += _env_dump_findings(name, args, filtered)
        findings += _delete_findings(name, args, cwd)
        findings += _upload_findings(name, args, segment.piped)
        findings += _infra_findings(name, args)
        if name == "git":
            findings += _git_findings(args)
        if name in SHELLS and depth < MAX_NESTING:
            for flag, inner in zip(args, args[1:]):
                if flag.lower() in SHELL_COMMAND_FLAGS:
                    findings += check_command(inner, cwd, depth + 1)
    if depth < MAX_NESTING:
        for match in SUBSTITUTION.finditer(command):
            findings += check_command(match.group(1) or match.group(2) or "", cwd, depth + 1)
    return findings


# --- file tools -------------------------------------------------------------------------
PATH_TOOLS = {"read": ("file_path",), "edit": ("file_path",), "write": ("file_path",),
              "grep": ("path", "glob")}
SHELL_TOOLS = frozenset({"bash", "powershell"})


def check_tool(tool: str, tool_input: dict, cwd: str) -> list[Finding]:
    """Findings for one tool call. `tool` is case-insensitive; unknown tools give none."""
    tool = tool.lower()
    if tool in SHELL_TOOLS:
        command = tool_input.get("command")
        return check_command(command, cwd) if isinstance(command, str) else []
    findings = []
    for field in PATH_TOOLS.get(tool, ()):
        value = tool_input.get(field)
        if not isinstance(value, str):
            continue
        # A search glob such as `.env*` or `**/*.pem` targets the same files as the name itself.
        rule = secret_rule(value.replace("*", "") if field == "glob" else value)
        if rule:
            findings.append(Finding(rule, f"{tool} {value}"))
    return findings


# --- decision ---------------------------------------------------------------------------
def load_settings() -> dict:
    """The `[guard]` table of the user's settings.toml; {} when missing or unreadable."""
    path = Path(os.environ.get(ENV_SETTINGS) or DEFAULT_SETTINGS)
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get(SETTINGS_TABLE)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return table if isinstance(table, dict) else {}


def allowed_rules(settings: dict, cwd: str) -> frozenset[str]:
    """Rule names the user allowed for the project that contains `cwd`."""
    allowed: set[str] = set()
    projects = settings.get("projects")
    for path, entry in (projects.items() if isinstance(projects, dict) else ()):
        if not isinstance(entry, dict) or not _is_within(_canonical(cwd), _canonical(path)):
            continue
        allowed.update(rule for rule in entry.get("allow", []) if isinstance(rule, str))
    return frozenset(allowed)


def decide(findings: list[Finding], allowed: frozenset[str] = frozenset()) -> tuple[str, str] | None:
    """(decision, reason) for the strictest finding that is not allowed, else None.

    Example:
        >>> decide([Finding("delete-recursive", "rm dist"), Finding("env-file", ".env")])[0]
        'deny'
    """
    open_findings = [finding for finding in findings if finding.rule not in allowed]
    if not open_findings:
        return None
    worst = min(open_findings, key=lambda finding: RULES[finding.rule][0] != DENY)
    decision, message = RULES[worst.rule]
    return decision, "Guard: " + message.format(detail=worst.detail) + ALLOW_HINT.format(rule=worst.rule)


def _decision_json(decision: str, reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": HOOK_EVENT, "permissionDecision": decision,
                                   "permissionDecisionReason": reason}}


def hook_output(payload: object, settings: dict) -> dict | None:
    """The pre-tool hook result for a payload, or None to stay silent."""
    if settings.get("enabled") is False or not isinstance(payload, dict):
        return None
    tool, tool_input = payload.get("tool_name"), payload.get("tool_input")
    if not isinstance(tool, str) or not isinstance(tool_input, dict):
        return None
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else os.getcwd()
    verdict = decide(check_tool(tool, tool_input, cwd), allowed_rules(settings, cwd))
    return _decision_json(*verdict) if verdict else None


def _read_stdin() -> str:
    """UTF-8, whatever the console code page is; a byte-order mark (PowerShell pipes add one) is dropped."""
    return sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")


def _hook() -> int:
    try:
        payload = json.loads(_read_stdin())
        output = hook_output(payload, load_settings())
    except Exception as exc:  # a broken guard asks the user: no silent pass, no dead stop
        output = _decision_json(ASK, f"Guard failed ({type(exc).__name__}: {exc}); this call was not "
                                     "checked. Look at it before allowing.")
    if output:
        sys.stdout.write(json.dumps(output))
    return 0


def _check(tool: str) -> int:
    """`check` CLI for harnesses without the JSON hook: stdin -> one verdict line."""
    text = _read_stdin().strip()
    tool = tool.lower()
    field = "command" if tool in SHELL_TOOLS else PATH_TOOLS.get(tool, ("file_path",))[0]
    settings = load_settings()
    if settings.get("enabled") is False:
        return 0
    cwd = os.getcwd()
    verdict = decide(check_tool(tool, {field: text}, cwd), allowed_rules(settings, cwd))
    if verdict:
        sys.stdout.write(f"{verdict[0]}\t{verdict[1]}")
    return 0


def main(argv: list[str]) -> int:
    """CLI entry point; see module docstring."""
    if argv == ["hook"]:
        return _hook()
    if len(argv) == 2 and argv[0] == "check":
        return _check(argv[1])
    print("usage: guard.py hook | check read|edit|write|grep|bash|powershell", file=sys.stderr)
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
