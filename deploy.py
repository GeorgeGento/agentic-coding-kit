#!/usr/bin/env python3
"""Deploy agent-workflows into an AI coding agent's config directory.

Renders core/ (rules, guidelines, roles, protocols, skills) for one harness:

  claude-code -> ~/.claude : CLAUDE.md (@imports), agents/<role>.md, skills/,
                             a PreToolUse hook routing heavy commands to the queue,
                             a SessionStart hook reporting leftover agent worktrees,
                             a PreToolUse guard hook (secret files, destructive commands),
                             a PostToolUse hook masking secrets in tool output,
                             the Lead model in settings.json when the user chose one,
                             the harness sandbox when settings.toml asks for it
  codex       -> ~/.codex  : AGENTS.md (always-loaded files inlined),
                             agents/<role>.toml, skills in ~/.agents/skills,
                             the queue's lock dir and the memory dir made writable in its
                             sandbox (config.toml)
  opencode    -> ~/.config/opencode : AGENTS.md (inlined), agents/<role>.md,
                             skills/, a plugin routing heavy bash commands to the queue

Role models and max_parallel come from profiles/<name>.toml, overridden by the
user's ~/.agent-memory/settings.toml, overridden by --max-parallel. The scripts in
core/bin/ (heavy queue, worktree cleanup) are shared by all harnesses at
~/.agent-workflows/bin/.
Anything overwritten is backed up to <target>/.deploy-backups/ first; backups of all but
the newest `deploy_backup_keep` runs (settings.toml, default 5) and the oldest run are
removed. Exit code 2 means a required step (settings.toml, queue hook, sandbox roots) was
skipped.

The user's personal memory (~/.agent-memory/, tool-neutral) is referenced from every
harness's instructions. It is seeded once if missing and NEVER modified afterwards.

Usage:
    python deploy.py                          # claude-code, profile "claude"
    python deploy.py --tool codex             # codex, profile "openai"
    python deploy.py --tool opencode          # opencode, profile "opencode"
    python deploy.py --profile local          # pick another role->model profile
    python deploy.py --max-parallel 3         # default parallel code-changing agents
    python deploy.py --dry-run                # show what would happen, change nothing
    python deploy.py --link                   # symlink copied dirs (edits stay live)
    python deploy.py --target PATH            # deploy somewhere other than the default
    python deploy.py --no-hook                # don't install the queue hook/plugin/sandbox root
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

if sys.version_info < (3, 11):  # before tomllib, which only exists from 3.11
    sys.exit(f"deploy.py requires Python >= 3.11 (this is {sys.version.split()[0]}).")
import tomllib  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent
CORE = REPO_ROOT / "core"
ADAPTERS = REPO_ROOT / "adapters"
PROFILES_DIR = REPO_ROOT / "profiles"
RULES_FILE = CORE / "rules.md"
AGENT_PROTOCOL = CORE / "protocols" / "agent-protocol.md"
# Deployed together to ~/.agent-workflows/bin/ (heavy.py imports heavy_parsers).
BIN_SCRIPTS = ("heavy.py", "heavy_parsers.py", "worktrees.py", "codegraph.py",
               "refs.py", "refs.example.toml", "guardrails.py", "docs_check.py", "cargo_prune.py",
               "guard.py", "redact.py")

# core/ dirs the repo fully owns -> replaced wholesale at <target>/<name>.
OWNED_DIRS = ("guidelines", "roles", "protocols")
# Files the instructions file loads every session (paths relative to <target>).
ALWAYS_LOADED = (
    "guidelines/coding-standards.md",
    "roles/lead.md",
)
ALWAYS_LOADED_MARKER = "{{ALWAYS_LOADED}}"
MAX_PARALLEL_MARKER = "{{MAX_PARALLEL}}"
HARNESS_NOTES_MARKER = "{{HARNESS_NOTES}}"
HARNESS_NOTES_FILE = "harness-notes.md"  # adapters/<tool>/: tool-specific lines kept out of core/
DEFAULT_MAX_PARALLEL = 1
# Range the harness accepts for a subagent's autoCompactWindow (profiles/claude.toml).
AUTO_COMPACT_RANGE = (100_000, 1_000_000)
# Deploy runs whose backups are kept in <target>/.deploy-backups/ (settings.toml: deploy_backup_keep).
DEFAULT_BACKUP_KEEP = 5
BACKUPS_DIRNAME = ".deploy-backups"
BACKUP_NAME = re.compile(r"\.bak-(?P<stamp>\d{8}-\d{6})$")
# Exit code when the deploy finished but a required step (settings.toml, queue hook, sandbox roots) was skipped.
EXIT_INCOMPLETE = 2
# Numeric settings.toml keys (deploy's own and those core/bin scripts read):
# key -> (accepted types, minimum, maximum or None).
NUMERIC_SETTINGS = {
    "max_parallel": ((int,), 1, None),
    "auto_compact_window": ((int,), *AUTO_COMPACT_RANGE),
    "deploy_backup_keep": ((int,), 1, None),
    "heavy_log_keep": ((int,), 1, None),
    "min_free_disk_gb": ((int, float), 0, None),
    "cargo_prune_incremental_days": ((int, float), 0, None),
    "cargo_prune_artifact_days": ((int, float), 0, None),
    "cargo_prune_max_gb": ((int, float), 0, None),
}
# Roles that fall back to the profile's `specialist` model when they have no own entry.
SPECIALIST_ROLES = ("reviewer", "security", "tester", "e2e", "ui-ux")
# Tier agents replaced by executor/specialists/escalation; removed (backed up) from old deploys.
RETIRED_AGENTS = ("senior", "mid", "junior")
# The Lead is the main session, not a subagent; it is loaded via the instructions file.
MAIN_SESSION_ROLE = "lead"
# Skills folded into protocols/task-types.md; removed (backed up) from old deploys.
RETIRED_SKILLS = ("agent-orchestrator", "analyze-team", "feature-team", "implement-team",
                  "refactor-team", "review-team", "security-team", "test-team")
# Shared, harness-neutral home for the heavy queue (script + lock files).
SHARED_DIRNAME = ".agent-workflows"
# User-owned, tool-neutral memory. Deploy seeds missing files only and never touches existing ones.
MEMORY_DIRNAME = ".agent-memory"
MEMORY_INDEX_FILE = "MEMORY.md"
MEMORY_DIR_MARKER = "{{MEMORY_DIR}}"
MEMORY_INDEX_MARKER = "{{MEMORY_INDEX}}"
MEMORY_SEED_DIR = CORE / "memory-seed"
SETTINGS_FILE = "settings.toml"
HOOK_MATCHER = "Bash|PowerShell"
OPENCODE_PLUGIN = ADAPTERS / "opencode" / "plugins" / "heavy-queue.js"
HOOK_ID = "heavy.py\" hook"  # identifies our hook entry inside settings.json
SESSION_HOOK_ID = "worktrees.py\" list"  # identifies our SessionStart hook entry
GUARD_HOOK_ID = "guard.py\" hook"  # identifies our guard entry (PreToolUse)
GUARD_MATCHER = "Read|Edit|Write|Grep|Bash|PowerShell"
REDACT_HOOK_ID = "redact.py\" hook"  # identifies our redactor entry (PostToolUse)
# File reads are left out on purpose: a masked line would no longer match the file on the next edit.
REDACT_MATCHER = "Bash|PowerShell|Grep|WebFetch|WebSearch|mcp__.*"
# Second layer under the guard, for stores no project needs the agent to read. `.env` is not
# listed: a deny rule can't be lifted per project and would also block `.env.example`.
SECRET_STORE_DENY = ("Read(~/.ssh/**)", "Read(~/.aws/**)", "Read(~/.gnupg/**)")
CODEX_SANDBOX_TABLE = "sandbox_workspace_write"
CODEX_SANDBOX_HEADER = re.compile(rf"^\[{CODEX_SANDBOX_TABLE}\][ \t]*(#.*)?$", re.MULTILINE)
INLINE_WRITABLE_ROOTS = re.compile(
    r"^[ \t]*writable_roots[ \t]*=[ \t]*\[(?P<inner>[^\n\]]*)\][ \t]*(#.*)?$", re.MULTILINE)
RELATIVE_LINK = re.compile(r"\]\((guidelines|protocols|roles)/")


@dataclass(frozen=True)
class Tool:
    """How one harness consumes the rendered config."""
    name: str
    default_target: Path
    default_profile: str
    instructions_file: str
    agent_format: str  # "claude" | "codex" | "opencode"
    inline_always_loaded: bool  # False -> @import lines (Claude Code)
    hook: str | None  # how the heavy queue is wired in: "settings" | "plugin" | "sandbox" | None
    home_depth: int = 1  # how many levels above the target the user's home is

    @property
    def agent_ext(self) -> str:
        return ".toml" if self.agent_format == "codex" else ".md"

    def home(self, target: Path) -> Path:
        """The home dir implied by target, so --target sandboxes everything (tests, dry runs).

        Raises ValueError when target is too shallow for that home to be a real folder
        (e.g. "/" or a drive root), instead of seeding the filesystem root.
        """
        if len(target.parents) <= self.home_depth:
            raise ValueError(
                f"--target {target} is too shallow: {self.name} puts the home folder "
                f"{self.home_depth} level(s) above the target, and that must not be the "
                "filesystem root.")
        return target.parents[self.home_depth - 1]

    def skills_dir(self, target: Path) -> Path:
        # Codex reads user skills from ~/.agents/skills, not from inside ~/.codex.
        return self.home(target) / ".agents" / "skills" if self.name == "codex" else target / "skills"


TOOLS = {
    "claude-code": Tool("claude-code", Path.home() / ".claude", "claude", "CLAUDE.md",
                        "claude", inline_always_loaded=False, hook="settings"),
    "codex": Tool("codex", Path.home() / ".codex", "openai", "AGENTS.md",
                  "codex", inline_always_loaded=True, hook="sandbox"),
    "opencode": Tool("opencode", Path.home() / ".config" / "opencode", "opencode", "AGENTS.md",
                     "opencode", inline_always_loaded=True, hook="plugin", home_depth=2),
}


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _load_profile_file(name: str) -> dict:
    with open(PROFILES_DIR / f"{name}.toml", "rb") as fh:
        return tomllib.load(fh)


@dataclass(frozen=True)
class Settings:
    """Effective deploy settings after applying flag > user settings > profile."""
    models: dict[str, str]
    max_parallel: int
    lead_chosen: bool  # True when the user's settings.toml names the Lead model
    auto_compact_window: int | None = None  # subagent auto-compact window (Claude Code only)
    backup_keep: int = DEFAULT_BACKUP_KEEP  # deploy runs kept in .deploy-backups/
    sandbox: bool = False  # turn the harness's OS sandbox on (Claude Code; macOS, Linux, WSL2)


class SettingsError(ValueError):
    """A value in the user's settings.toml has the wrong type or is out of range."""


def validate_user_settings(user: dict) -> None:
    """Raise SettingsError naming the first numeric key whose value is unusable.

    Example:
        validate_user_settings({"max_parallel": 0})
        # -> SettingsError: max_parallel must be an integer >= 1, got 0
    """
    for key, (types, low, high) in NUMERIC_SETTINGS.items():
        if key not in user:
            continue
        value = user[key]
        # bool is an int subclass in Python; `true` is never a valid count.
        valid = (isinstance(value, types) and not isinstance(value, bool)
                 and value >= low and (high is None or value <= high))
        if not valid:
            kind = "a number" if float in types else "an integer"
            bounds = f"from {low} to {high}" if high is not None else f">= {low}"
            raise SettingsError(f"{key} must be {kind} {bounds}, got {value!r}")
    if not isinstance(user.get("sandbox", False), bool):
        raise SettingsError(f"sandbox must be true or false, got {user['sandbox']!r}")


def resolve_settings(tool_name: str, profile: dict, user: dict,
                     max_parallel_flag: int | None) -> Settings:
    """Merge the profile with the user's settings.toml and the CLI flag.

    `user["models"][tool_name]` overrides profile models per role; a specialist role
    without its own entry uses the `specialist` model. Inputs are not mutated.
    Raises SettingsError when a numeric value in `user` is unusable.

    Example:
        resolve_settings("claude-code", {"models": {"lead": "a"}, "max_parallel": 1},
                         {"models": {"claude-code": {"lead": "b"}}}, None)
        # -> Settings(models={"lead": "b", ...}, max_parallel=1, lead_chosen=True)
    """
    validate_user_settings(user)
    user_models = user.get("models", {}).get(tool_name, {})
    models = {**profile.get("models", {}), **user_models}
    specialist = models.get("specialist", "")
    for role in SPECIALIST_ROLES:
        models.setdefault(role, specialist)
    max_parallel = (max_parallel_flag or user.get("max_parallel")
                    or profile.get("max_parallel") or DEFAULT_MAX_PARALLEL)
    window = user.get("auto_compact_window") or profile.get("auto_compact_window")
    return Settings(models, int(max_parallel), bool(user_models.get(MAIN_SESSION_ROLE)),
                    int(window) if window else None,
                    user.get("deploy_backup_keep", DEFAULT_BACKUP_KEEP),
                    user.get("sandbox", False))


class FrontmatterError(ValueError):
    """A role or guideline file's '---' frontmatter block is missing or malformed."""


def split_frontmatter(text: str, source: str = "<text>") -> tuple[dict[str, str], str]:
    """Split a '---'-delimited frontmatter block (simple `key: value` lines) from the body.

    Raises FrontmatterError naming `source` (the file) and the problem.
    """
    if not text.startswith("---"):
        raise FrontmatterError(f"{source}: no '---' frontmatter block at the top of the file")
    parts = text.split("---", 2)
    if len(parts) < 3:
        raise FrontmatterError(f"{source}: frontmatter block is not closed by a second '---' line")
    _, front, body = parts
    meta = {}
    for number, line in enumerate(front.strip().splitlines(), start=2):
        if ":" not in line:
            raise FrontmatterError(
                f"{source}: frontmatter line {number} is not `key: value`: {line!r}")
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip()
    return meta, body.strip()


def absolutize_links(text: str, root: Path) -> str:
    """Point relative guideline/protocol/role links at the deployed copies.

    The model reads these paths from the project's working directory, where a
    relative `guidelines/x.md` would not resolve.
    """
    text = RELATIVE_LINK.sub(lambda m: f"]({root.as_posix()}/{m.group(1)}/", text)
    return text.replace("](README.md)", f"]({root.as_posix()}/README.md)")


def render_instructions(tool: Tool, rules: str, target: Path,
                        max_parallel: int = DEFAULT_MAX_PARALLEL) -> str:
    """Render core/rules.md as the harness's global instructions file.

    Example:
        render_instructions(TOOLS["codex"], RULES_FILE.read_text(), Path("~/.codex"), 1)
    """
    if tool.inline_always_loaded:
        parts = []
        for rel in ALWAYS_LOADED:
            text = (CORE / rel).read_text(encoding="utf-8")
            if text.startswith("---"):
                text = split_frontmatter(text, f"core/{rel}")[1]
            parts.append(f"<!-- {rel} -->\n\n{text.strip()}")
        loaded = "\n\n".join(parts)
    else:
        loaded = "\n".join(f"@{rel}" for rel in ALWAYS_LOADED)
    memory_dir = (tool.home(target) / MEMORY_DIRNAME).as_posix()
    if tool.inline_always_loaded:
        memory_index = (f"**At session start, read `{memory_dir}/{MEMORY_INDEX_FILE}`**"
                        " — the index; open individual entries on demand.")
    else:
        memory_index = f"@{memory_dir}/{MEMORY_INDEX_FILE}"
    notes_path = ADAPTERS / tool.name / HARNESS_NOTES_FILE
    notes = notes_path.read_text(encoding="utf-8").strip() if notes_path.is_file() else ""
    rendered = (rules.replace(ALWAYS_LOADED_MARKER, loaded)
                     .replace(HARNESS_NOTES_MARKER, notes)
                     .replace(MEMORY_INDEX_MARKER, memory_index)
                     .replace(MEMORY_DIR_MARKER, memory_dir)
                     .replace(MAX_PARALLEL_MARKER, str(max_parallel)))
    return absolutize_links(rendered, target)


def render_agent(tool: Tool, role_text: str, model: str, protocol_text: str,
                 target: Path, auto_compact_window: int | None = None,
                 source: str = "<role>") -> str:
    """Render a role file as a subagent definition for the given harness.

    The protocol is inlined so each agent is self-contained: a subagent starts
    with no context beyond its definition and the brief it is handed.
    `source` names the role file in frontmatter errors.

    Example:
        render_agent(TOOLS["claude-code"], Path("core/roles/executor.md").read_text(),
                     "claude-sonnet-5-5", AGENT_PROTOCOL.read_text(), Path("~/.claude"))
    """
    meta, body = split_frontmatter(role_text, source)
    instructions = absolutize_links(
        f"{body}\n\n"
        f"Coding, testing, performance and other guidelines live in `{target.as_posix()}/guidelines/` "
        "— read the ones the brief or the task touches (performance.md always).\n\n"
        f"{protocol_text.strip()}\n",
        target,
    )
    if tool.agent_format == "codex":
        # Literal multi-line string: no escaping needed as long as ''' never appears.
        if "'''" in instructions:
            raise ValueError(f"role {meta['name']} contains ''' and can't be rendered to TOML")
        model_line = f"model = {json.dumps(model)}\n" if model else ""
        return (f"name = {json.dumps(meta['name'])}\n"
                f"description = {json.dumps(meta['description'])}\n"
                f"{model_line}developer_instructions = '''\n{instructions}'''\n")
    if tool.agent_format == "opencode":
        # opencode names the agent after the file; `mode: subagent` keeps it out of the main picker.
        model_line = f"model: {model}\n" if model else ""
        return (f"---\ndescription: {meta['description']}\nmode: subagent\n{model_line}---\n\n"
                f"{instructions}")
    front = "\n".join(f"{k}: {v}" for k, v in meta.items())
    # A plain integer: Claude Code reads a `700k` suffix in frontmatter as 700.
    window_line = f"\nautoCompactWindow: {auto_compact_window}" if auto_compact_window else ""
    return f"---\n{front}\nmodel: {model or 'inherit'}{window_line}\n---\n\n{instructions}"


def hook_command(script_path: Path) -> str:
    """`"<python>" "<script>" hook`: the hook entry point of heavy.py, guard.py and redact.py."""
    return f'"{Path(sys.executable).as_posix()}" "{script_path.as_posix()}" hook'


def sandbox_supported() -> bool:
    """Whether the harness's OS sandbox can run here (not on native Windows)."""
    return os.name != "nt"


def session_hook_command(worktrees_path: Path) -> str:
    return f'"{Path(sys.executable).as_posix()}" "{worktrees_path.as_posix()}" list --quiet'


def render_opencode_plugin(template: str, heavy_path: Path) -> str:
    """Fill the opencode queue plugin with this machine's python and heavy.py paths."""
    return (template.replace("__PYTHON__", json.dumps(Path(sys.executable).as_posix()))
                    .replace("__HEAVY__", json.dumps(heavy_path.as_posix())))


def merge_hook(settings: dict, command: str) -> dict:
    """Return settings with our PreToolUse queue hook added or refreshed (idempotent).

    Other hooks and keys are preserved; the input is not mutated.

    Example:
        merge_hook({}, '"python" "/h/.agent-workflows/bin/heavy.py" hook')
    """
    merged = json.loads(json.dumps(settings))
    _upsert_command_hook(merged, "PreToolUse", HOOK_ID, command, HOOK_MATCHER)
    return merged


def merge_settings(settings: dict, hook_cmd: str, session_cmd: str,
                   lead_model: str | None, *, guard_cmd: str | None = None,
                   redact_cmd: str | None = None, sandbox: bool = False) -> dict:
    """Return settings with our hooks and (if given) the Lead model; input not mutated.

    `guard_cmd` adds the guard hook and the secret-store deny rules, `redact_cmd` the
    redactor hook, `sandbox` turns the harness sandbox on. The user's own hooks, deny
    rules and an explicit `sandbox.enabled` are kept.
    """
    merged = merge_hook(settings, hook_cmd)
    _upsert_command_hook(merged, "SessionStart", SESSION_HOOK_ID, session_cmd, None)
    if guard_cmd:
        _upsert_command_hook(merged, "PreToolUse", GUARD_HOOK_ID, guard_cmd, GUARD_MATCHER)
        deny = merged.setdefault("permissions", {}).setdefault("deny", [])
        deny.extend(rule for rule in SECRET_STORE_DENY if rule not in deny)
    if redact_cmd:
        _upsert_command_hook(merged, "PostToolUse", REDACT_HOOK_ID, redact_cmd, REDACT_MATCHER)
    if sandbox:
        merged.setdefault("sandbox", {}).setdefault("enabled", True)
    if lead_model:
        merged["model"] = lead_model
    return merged


def settings_shape_error(settings: object) -> str | None:
    """Why a harness settings.json can't be merged into (a key we extend has the wrong type), else None.

    Example:
        >>> settings_shape_error({"permissions": {"deny": "Read(x)"}})
        '"permissions.deny" is not a list'
    """
    if not isinstance(settings, dict):
        return "the top level is not an object"
    for key in ("hooks", "permissions", "sandbox"):
        if key in settings and not isinstance(settings[key], dict):
            return f'"{key}" is not an object'
    for event, entries in settings.get("hooks", {}).items():
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            return f'"hooks.{event}" is not a list of objects'
    if not isinstance(settings.get("permissions", {}).get("deny", []), list):
        return '"permissions.deny" is not a list'
    return None


def _upsert_command_hook(settings: dict, event: str, hook_id: str, command: str,
                         matcher: str | None) -> None:
    """Refresh our hook entry for `event` in place, or append it."""
    entries = settings.setdefault("hooks", {}).setdefault(event, [])
    for entry in entries:
        for hook in entry.get("hooks", []):
            if hook_id in hook.get("command", ""):
                hook["command"] = command
                return
    entry = {"hooks": [{"type": "command", "command": command}]}
    if matcher:
        entry = {"matcher": matcher, **entry}
    entries.append(entry)


def add_codex_writable_root(text: str, root: str) -> str | None:
    """Return config.toml text with `root` in [sandbox_workspace_write].writable_roots.

    Returns the text unchanged if `root` is already listed, or None if the
    existing writable_roots can't be edited safely as text (left to the user).
    A simple single-line list (`writable_roots = ["a"]`) gets `root` appended.
    Raises tomllib.TOMLDecodeError on invalid TOML.

    Example:
        add_codex_writable_root("", "/h/.agent-workflows/heavy")
        # -> '[sandbox_workspace_write]\nwritable_roots = ["/h/.agent-workflows/heavy"]\n'
    """
    table = tomllib.loads(text).get(CODEX_SANDBOX_TABLE, {})
    roots = table.get("writable_roots")
    if isinstance(roots, list) and root in roots:
        return text
    if roots is not None:
        return _append_to_inline_roots(text, root, roots)
    entry = f"writable_roots = [{json.dumps(root)}]"
    header = CODEX_SANDBOX_HEADER.search(text)
    if header:
        updated = f"{text[:header.end()]}\n{entry}{text[header.end():]}"
    else:
        section = (f"# agent-workflows heavy-command queue: lock files must be writable from the sandbox\n"
                   f"[{CODEX_SANDBOX_TABLE}]\n{entry}\n")
        updated = f"{text.rstrip()}\n\n{section}" if text.strip() else section
    # Text edits can't handle every layout (e.g. the table set via dotted keys).
    try:
        ok = root in tomllib.loads(updated)[CODEX_SANDBOX_TABLE]["writable_roots"]
    except (tomllib.TOMLDecodeError, KeyError, TypeError):
        ok = False
    return updated if ok else None


def _append_to_inline_roots(text: str, root: str, roots: object) -> str | None:
    """Append `root` to a single-line `writable_roots = [...]`; None if not safely editable."""
    matches = list(INLINE_WRITABLE_ROOTS.finditer(text))
    if len(matches) != 1 or not isinstance(roots, list):
        return None
    m = matches[0]
    inner = m.group("inner").rstrip().rstrip(",").rstrip()
    items = f"{inner}, {json.dumps(root)}" if inner.strip() else json.dumps(root)
    updated = f"{text[:m.start('inner')]}{items}{text[m.end('inner'):]}"
    # Verified by re-parsing: comments, odd quoting or other tables can fool the regex.
    try:
        ok = tomllib.loads(updated)[CODEX_SANDBOX_TABLE]["writable_roots"] == [*roots, root]
    except (tomllib.TOMLDecodeError, KeyError, TypeError):
        ok = False
    return updated if ok else None


def stale_backups(bak_dir: Path, keep: int) -> dict[str, list[Path]]:
    """Backups from all but the newest `keep` deploy runs and the oldest one, grouped by run stamp.

    The oldest run stays because it holds what was there before the first deploy (the
    user's own files); later runs only hold earlier deploy output. Every entry a run backs
    up ends in `.bak-<stamp>` with that run's stamp; anything else in bak_dir is left alone.
    """
    if not bak_dir.is_dir():
        return {}
    by_stamp: dict[str, list[Path]] = {}
    for entry in bak_dir.iterdir():
        match = BACKUP_NAME.search(entry.name)
        if match:
            by_stamp.setdefault(match.group("stamp"), []).append(entry)
    # Stamps are %Y%m%d-%H%M%S, so text order is time order.
    old = sorted(by_stamp, reverse=True)[keep:-1]
    return {stamp: sorted(by_stamp[stamp]) for stamp in sorted(old)}


def _remove(path: Path) -> None:
    """Delete a backed-up file, folder or symlink; a symlink's target is never followed."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
        return
    try:
        path.unlink()
    except OSError:
        os.rmdir(path)  # a Windows directory symlink can't be unlinked, only rmdir'd


class Deployer:
    def __init__(self, tool: Tool, target: Path, *, profile: str, link: bool,
                 dry_run: bool, hook: bool, stamp: str,
                 max_parallel: int | None = None) -> None:
        self.tool = tool
        self.target = target
        self.profile = profile
        self.max_parallel_flag = max_parallel
        self.link = link
        self.dry = dry_run
        self.hook = hook
        self.stamp = stamp
        self.shared = tool.home(target) / SHARED_DIRNAME
        self.memory = tool.home(target) / MEMORY_DIRNAME
        self.steps = 0
        self.warnings = 0
        self.skipped: list[str] = []  # required steps that could not be done
        self.backups: set[str] = set()  # backup names this run uses (non-empty: it counts as a kept run)

    def log(self, msg: str) -> None:
        print(("[dry-run] " if self.dry else "") + msg)
        self.steps += 1

    def warn(self, msg: str, *, required: bool = False) -> None:
        """Log a warning; `required` marks a skipped step that makes the deploy incomplete."""
        self.log(f"! {msg}")
        self.warnings += 1
        if required:
            self.skipped.append(msg)

    def prune_backups(self, keep: int) -> None:
        """Keep the newest `keep` deploy runs' backups, and the oldest run's, in <target>/.deploy-backups/."""
        # A dry run wrote no backups of its own, so its run is not on disk to be counted.
        on_disk = keep - 1 if self.dry and self.backups else keep
        for stamp, entries in stale_backups(self.target / BACKUPS_DIRNAME, on_disk).items():
            self.log(f"prune   {BACKUPS_DIRNAME}/*.bak-{stamp} ({len(entries)} item(s); "
                     f"keeping the newest {keep} run(s) and the oldest)")
            if not self.dry:
                for entry in entries:
                    _remove(entry)

    def _backup(self, dest: Path) -> None:
        """Move an existing dest out of the way before we write over it.

        Backups live in <target>/.deploy-backups/, NOT next to dest: a sibling
        `<skill>.bak-*` inside skills/ shows up as a phantom skill in Claude Code.
        """
        if dest.is_symlink() or dest.exists():
            bak = self._backup_path(dest.name)
            self.log(f"backup  {dest}  ->  .deploy-backups/{bak.name}")
            if not self.dry:
                shutil.move(os.fspath(dest), os.fspath(bak))  # handles file/dir/symlink

    def _backup_path(self, name: str) -> Path:
        """Where this run backs up an entry called `name`; creates the backups folder.

        All backups share one flat folder, so a second entry of the same name in one run
        (e.g. `bin/x.py` and a skill's `x.py`) gets `x.py~2.bak-<stamp>` instead of
        overwriting the first.
        """
        bak_dir = self.target / BACKUPS_DIRNAME
        unique, count = name, 1
        while f"{unique}.bak-{self.stamp}" in self.backups:
            count += 1
            unique = f"{name}~{count}"
        self.backups.add(f"{unique}.bak-{self.stamp}")
        if not self.dry:
            bak_dir.mkdir(parents=True, exist_ok=True)
        return bak_dir / f"{unique}.bak-{self.stamp}"

    def _place(self, src: Path, dest: Path) -> None:
        """Symlink or copy src -> dest. Caller has already cleared dest."""
        if not self.dry:
            dest.parent.mkdir(parents=True, exist_ok=True)
        if self.link:
            try:
                if not self.dry:
                    os.symlink(os.fspath(src), os.fspath(dest),
                               target_is_directory=src.is_dir())
                self.log(f"link    {dest}  ->  {src}")
                return
            except OSError as exc:  # Windows without privilege, etc.
                self.warn(f"symlink failed ({exc}); copying instead")
        if src.is_dir():
            if not self.dry:
                shutil.copytree(src, dest)
        elif not self.dry:
            shutil.copy2(src, dest)
        self.log(f"copy    {src}  ->  {dest}")

    def _write(self, dest: Path, content: str) -> None:
        """Back up dest, then write generated content (never symlinked)."""
        self._backup(dest)
        if not self.dry:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
        self.log(f"render  {dest}")

    def deploy_owned(self) -> None:
        for name in OWNED_DIRS:
            dest = self.target / name
            self._backup(dest)
            self._place(CORE / name, dest)
        self._backup(self.target / "README.md")
        self._place(REPO_ROOT / "README.md", self.target / "README.md")

    def deploy_instructions(self, max_parallel: int) -> None:
        rules = RULES_FILE.read_text(encoding="utf-8")
        self._write(self.target / self.tool.instructions_file,
                    render_instructions(self.tool, rules, self.target, max_parallel))

    def deploy_agents(self, models: dict[str, str], auto_compact_window: int | None = None) -> None:
        protocol = AGENT_PROTOCOL.read_text(encoding="utf-8")
        for role_path in sorted((CORE / "roles").glob("*.md")):
            role = role_path.stem
            if role == MAIN_SESSION_ROLE:
                continue
            content = render_agent(self.tool, role_path.read_text(encoding="utf-8"),
                                   models.get(role, ""), protocol, self.target,
                                   auto_compact_window, f"core/roles/{role_path.name}")
            self._write(self.target / "agents" / f"{role}{self.tool.agent_ext}", content)
        for name in RETIRED_AGENTS:
            old = self.target / "agents" / f"{name}{self.tool.agent_ext}"
            if old.exists():
                self.log(f"retire  agent {name} (replaced by executor/specialists/escalation)")
                self._backup(old)

    def load_user_settings(self) -> dict:
        """Read ~/.agent-memory/settings.toml; {} if missing or invalid (never fatal).

        An invalid file leaves the deploy incomplete: the user's choices were not applied.
        """
        path = self.memory / SETTINGS_FILE
        if not path.is_file():
            return {}
        try:
            return tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            self.warn(f"{path} is not valid TOML ({exc}); using profile defaults",
                      required=True)
            return {}

    def deploy_skills(self) -> None:
        """Merge skills child-by-child so sibling (user-installed) skills survive."""
        skills_dir = self.tool.skills_dir(self.target)
        sources = [CORE / "skills", ADAPTERS / self.tool.name / "skills"]
        for src_dir in (s for s in sources if s.is_dir()):
            for child in sorted(src_dir.iterdir()):
                dest = skills_dir / child.name
                self._backup(dest)
                self._place(child, dest)
        for name in RETIRED_SKILLS:
            if (skills_dir / name).exists():
                self.log(f"retire  {name} (folded into protocols/task-types.md)")
                self._backup(skills_dir / name)

    def deploy_bin(self) -> None:
        for name in BIN_SCRIPTS:
            dest = self.shared / "bin" / name
            self._backup(dest)
            self._place(CORE / "bin" / name, dest)
        # Harness-specific helpers (e.g. Claude Code's session log reader) live in the adapter.
        adapter_bin = ADAPTERS / self.tool.name / "bin"
        for src in sorted(adapter_bin.glob("*.py")) if adapter_bin.is_dir() else []:
            dest = self.shared / "bin" / src.name
            self._backup(dest)
            self._place(src, dest)

    def deploy_plugin(self) -> None:
        content = render_opencode_plugin(OPENCODE_PLUGIN.read_text(encoding="utf-8"),
                                         self.shared / "bin" / "heavy.py")
        self._write(self.target / "plugins" / OPENCODE_PLUGIN.name, content)

    def deploy_hook(self, lead_model: str | None, sandbox: bool = False) -> None:
        settings_path = self.target / "settings.json"
        settings = {}
        if settings_path.exists():
            try:
                settings = json.loads(settings_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                self.warn(f"{settings_path} is not valid JSON ({exc}); queue hook NOT installed "
                          "(nor the guard and redactor hooks)", required=True)
                return
        shape_error = settings_shape_error(settings)
        if shape_error:
            self.warn(f"{settings_path}: {shape_error}; queue hook NOT installed "
                      "(nor the guard and redactor hooks)", required=True)
            return
        if sandbox and not sandbox_supported():
            self.warn("sandbox = true in settings.toml, but the harness sandbox runs on macOS, "
                      "Linux and WSL2 only; not enabled on native Windows")
            sandbox = False
        bin_dir = self.shared / "bin"
        merged = merge_settings(settings, hook_command(bin_dir / "heavy.py"),
                                session_hook_command(bin_dir / "worktrees.py"), lead_model,
                                guard_cmd=hook_command(bin_dir / "guard.py"),
                                redact_cmd=hook_command(bin_dir / "redact.py"), sandbox=sandbox)
        if merged == settings:
            self.log(f"ok      {settings_path} (hooks and model already present)")
            return
        if settings_path.exists():
            bak = self._backup_path(settings_path.name)
            if not self.dry:
                shutil.copy2(settings_path, bak)
        self._write_settings(settings_path, merged)

    def deploy_memory(self) -> None:
        """Seed each missing file from core/memory-seed/; existing files are never touched.

        Always a real copy (never a symlink, even with --link): the folder is user-owned.
        """
        seeded = False
        for src in sorted(p for p in MEMORY_SEED_DIR.iterdir() if p.is_file()):
            dest = self.memory / src.name
            if dest.exists() or dest.is_symlink():
                continue
            seeded = True
            if not self.dry:
                self.memory.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dest)
            self.log(f"seed    {dest}")
        if not seeded:
            self.log(f"ok      {self.memory} (user-owned, untouched)")
        if not (self.memory / ".git").exists():
            self.log(f"hint    make {self.memory} a private git repo to sync memory across "
                     "machines (git init, add a private remote); deploy never runs git")

    def deploy_sandbox_root(self) -> None:
        """Let Codex's workspace-write sandbox write the queue's lock files and the memory dir."""
        config_path = self.target / "config.toml"
        text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        if not self.dry:
            # The sandbox can't create these later: their parents aren't writable there.
            for root in (self.shared / "heavy", self.memory):
                root.mkdir(parents=True, exist_ok=True)
        updated = text
        for root in (self.shared / "heavy", self.memory):
            try:
                step = add_codex_writable_root(updated, root.as_posix())
            except tomllib.TOMLDecodeError as exc:
                self.warn(f"{config_path} is not valid TOML ({exc}); sandbox roots NOT added",
                          required=True)
                return
            if step is None:
                self.warn(f"{config_path}: add {root.as_posix()!r} to "
                          f"[{CODEX_SANDBOX_TABLE}] writable_roots yourself", required=True)
            else:
                updated = step
        if updated == text:
            self.log(f"ok      {config_path} (queue lock dir and memory dir already writable)")
            return
        if config_path.exists():
            bak = self._backup_path(config_path.name)
            if not self.dry:
                shutil.copy2(config_path, bak)
        if not self.dry:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(updated, encoding="utf-8")
        self.log(f"sandbox {config_path} (writable_roots updated)")

    def _write_settings(self, path: Path, settings: dict) -> None:
        if not self.dry:
            path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        model = f"; model {settings['model']}" if settings.get("model") else ""
        sandbox = "; sandbox on" if settings.get("sandbox", {}).get("enabled") else ""
        self.log(f"hook    {path} (PreToolUse {HOOK_MATCHER} -> heavy queue; "
                 f"SessionStart -> leftover worktrees; PreToolUse -> guard; "
                 f"PostToolUse -> redactor{model}{sandbox})")

    def run(self) -> int:
        """Deploy everything; return 0, or EXIT_INCOMPLETE when a required step was skipped."""
        user = self.load_user_settings()
        try:
            settings = resolve_settings(self.tool.name, _load_profile_file(self.profile), user,
                                        self.max_parallel_flag)
        except SettingsError as exc:
            raise SettingsError(f"{(self.memory / SETTINGS_FILE).as_posix()}: {exc}") from None
        models = settings.models
        self.log(f"tool:    {self.tool.name}")
        self.log(f"target:  {self.target}")
        self.log(f"profile: {self.profile}")
        self.log(f"mode:    {'symlink' if self.link else 'copy'}")
        self.log(f"max_parallel: {settings.max_parallel}")
        if not user.get("models", {}).get(self.tool.name):
            self.log(f"hint    no models for {self.tool.name} in {self.memory / SETTINGS_FILE}; "
                     "using profile defaults (run /setup to choose)")
        self.deploy_owned()
        self.deploy_instructions(settings.max_parallel)
        self.deploy_agents(models, settings.auto_compact_window)
        self.deploy_skills()
        self.deploy_bin()
        self.deploy_memory()
        if self.hook and self.tool.hook == "settings":
            self.deploy_hook(models.get(MAIN_SESSION_ROLE) if settings.lead_chosen else None,
                             settings.sandbox)
        elif self.hook and self.tool.hook == "plugin":
            self.deploy_plugin()
        elif self.hook and self.tool.hook == "sandbox":
            self.deploy_sandbox_root()
        self.prune_backups(settings.backup_keep)
        print()
        if self.warnings:
            print(f"Done with {self.warnings} warning(s) ({self.steps} step(s)).")
        else:
            print(f"Done ({self.steps} step(s)).")
        # The Lead model is written into settings.json when chosen and the hook step runs.
        if not (settings.lead_chosen and self.tool.hook == "settings" and self.hook):
            lead = models.get(MAIN_SESSION_ROLE) or "(your choice)"
            where = {"claude-code": "/config or settings.json \"model\"",
                     "codex": "\"model\" in ~/.codex/config.toml",
                     "opencode": "\"model\" in ~/.config/opencode/opencode.json"}[self.tool.name]
            print(f"Reminder: set the Lead (main session) model to {lead} via {where}.")
        if not self.skipped:
            return 0
        print("Incomplete, required step(s) skipped:")
        for msg in self.skipped:
            print(f"  - {msg}")
        return EXIT_INCOMPLETE


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploy agent-workflows into a harness config dir.")
    parser.add_argument("--tool", choices=sorted(TOOLS), default="claude-code",
                        help="target harness (default: claude-code)")
    parser.add_argument("--profile", help="role->model profile in profiles/<name>.toml "
                                          "(default: claude / openai / opencode per tool)")
    parser.add_argument("--target", type=Path,
                        help="destination dir (default: ~/.claude, ~/.codex or ~/.config/opencode)")
    parser.add_argument("--max-parallel", type=int, metavar="N",
                        help="default number of parallel code-changing agents "
                             "(overrides settings.toml and the profile)")
    parser.add_argument("--link", action="store_true", help="symlink copied dirs (live edits)")
    parser.add_argument("--dry-run", action="store_true", help="show actions without changing anything")
    parser.add_argument("--no-hook", action="store_true",
                        help="don't install the heavy-queue hook (claude-code) / plugin (opencode)"
                             " / sandbox writable root (codex)")
    args = parser.parse_args()

    tool = TOOLS[args.tool]
    profile = args.profile or tool.default_profile
    target = (args.target or tool.default_target).expanduser().resolve()
    if target == REPO_ROOT or REPO_ROOT in target.parents:
        print("Refusing to deploy into the repo itself.")
        return 1
    if not (PROFILES_DIR / f"{profile}.toml").is_file():
        print(f"Unknown profile '{profile}' (no profiles/{profile}.toml).")
        return 1
    if args.max_parallel is not None and args.max_parallel < 1:
        print("--max-parallel must be at least 1.")
        return 1
    try:
        tool.home(target)
    except ValueError as exc:
        print(exc)
        return 1

    try:
        return Deployer(tool, target, profile=profile, link=args.link, dry_run=args.dry_run,
                        hook=not args.no_hook, stamp=_stamp(),
                        max_parallel=args.max_parallel).run()
    except (SettingsError, FrontmatterError) as exc:
        print(f"Deploy stopped: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
