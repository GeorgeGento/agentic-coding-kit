#!/usr/bin/env python3
"""Find every whole-word usage of a name across one or more repos. Python stdlib plus git.

Usage:
    python refs.py <name> [--repo <path>]... [--exclude <path>]... [--json] [--max N]
    python refs.py check [--repo <path>]...     # validate each repo's refs.toml

Search: `rg` when it is on PATH, otherwise `git grep`. Both honour .gitignore and match
the name as a whole word (a literal string, so `a.b` and `x|y` work). Hits are grouped by
file with line numbers and the trimmed line. Complete by design: it may over-report
(comments, docs, unrelated same-named symbols) but never misses a textual occurrence.
Without --repo it searches the git repo around the current directory.

Excludes (checked-in copies, vendored or generated code that git tracks): `--exclude`
(repo-relative file or folder, repeatable) plus `exclude` in the repo's refs.toml.

Cross-language links (`refs.toml` at the repo root; the links of every searched repo apply
to all of them). When the name has the written form of one side of a link, the other
sides' names are searched too and the new hits show under "linked: <link name>":

    exclude = ["node_modules/some-copy", "src/generated"]

    [[link]]
    name = "rpc-command"                 # shown in the output
    [[link.side]]
    form = "snake"                       # snake | camel | kebab | pascal
    pattern = 'fn {name}\\b'              # optional regex template; {name} is the side's
                                         # spelling. When set, only lines matching it count.
    [[link.side]]
    form = "kebab"
    pattern = '(allow|deny)-{name}'

A name belongs to a side when it is already written in that form (`voice_unload` is snake,
`voiceUnload` camel). Its words (split on `_`, `-` and case changes) are then re-spelled in
each other side's form. Same-spelling sides add nothing: the plain search already shows them.
See refs.example.toml for recipes.

Environment:
    REFS_NO_RG=1   skip rg and use git grep (tests, or machines where rg misbehaves)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

CONFIG_NAME = "refs.toml"
ENV_NO_RG = "REFS_NO_RG"
SEARCH_TIMEOUT_SECONDS = 300
MAX_LINE_CHARS = 200
EXIT_USAGE = 2
CHECK_COMMAND = "check"
FORMS = ("snake", "camel", "kebab", "pascal")
LINE_PATTERN = re.compile(r"(\d+)[:\x00](.*)", re.DOTALL)  # rg: `12:text`, git grep -z: `12<NUL>text`
WORD_PATTERN = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
PLACEHOLDER = "{name}"


@dataclass(frozen=True)
class Hit:
    repo: str
    path: str
    line: int
    text: str


def split_words(name: str) -> list[str]:
    """Words of an identifier: `endpointSilenceMs`, `endpoint_silence_ms`, `endpoint-silence-ms`."""
    return [w.lower() for w in WORD_PATTERN.findall(name)]


def render(words: list[str], form: str) -> str:
    """Spell words in one form: render(['a', 'bc'], 'camel') -> 'aBc'."""
    if form == "snake":
        return "_".join(words)
    if form == "kebab":
        return "-".join(words)
    if form == "pascal":
        return "".join(w.capitalize() for w in words)
    if form == "camel":
        return words[0] + "".join(w.capitalize() for w in words[1:]) if words else ""
    raise ValueError(f"unknown form: {form}")


def repo_root(path: Path) -> Path:
    result = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path, capture_output=True,
                            text=True, encoding="utf-8", timeout=SEARCH_TIMEOUT_SECONDS)
    return Path(result.stdout.strip()) if result.returncode == 0 else path


def is_git_repo(path: Path) -> bool:
    return subprocess.run(["git", "rev-parse", "--git-dir"], cwd=path, capture_output=True,
                          timeout=SEARCH_TIMEOUT_SECONDS).returncode == 0


def load_config(root: Path) -> dict:
    file = root / CONFIG_NAME
    if not file.is_file():
        return {}
    with file.open("rb") as handle:
        return tomllib.load(handle)


def validate_config(config: dict) -> list[str]:
    """Problems in a parsed refs.toml: bad forms, missing {name}, regexes that do not compile."""
    problems = []
    if not all(isinstance(item, str) for item in config.get("exclude", [])):
        problems.append("exclude must be a list of strings")
    for link in config.get("link", []):
        label = link.get("name", "<unnamed link>")
        sides = link.get("side", [])
        if len(sides) < 2:
            problems.append(f"{label}: a link needs at least two [[link.side]] entries")
        for side in sides:
            if side.get("form") not in FORMS:
                problems.append(f"{label}: form must be one of {', '.join(FORMS)}, got {side.get('form')!r}")
            pattern = side.get("pattern")
            if pattern is None:
                continue
            if PLACEHOLDER not in pattern:
                problems.append(f"{label}: pattern {pattern!r} has no {PLACEHOLDER}")
                continue
            try:
                re.compile(pattern.replace(PLACEHOLDER, "x"))
            except re.error as error:
                problems.append(f"{label}: pattern {pattern!r} does not compile: {error}")
    return problems


def _run_search(cmd: list[str], cwd: Path) -> list[tuple[str, int, str]]:
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace",
                            timeout=SEARCH_TIMEOUT_SECONDS)
    if result.returncode not in (0, 1):
        raise RuntimeError(f"{cmd[0]} failed in {cwd}: {result.stderr.strip()}")
    found = []
    for record in result.stdout.split("\n"):
        path, sep, rest = record.partition("\0")
        match = LINE_PATTERN.match(rest)
        if sep and match:
            found.append((path.replace("\\", "/"), int(match.group(1)), match.group(2)))
    return found


def search_repo(root: Path, name: str) -> list[tuple[str, int, str]]:
    """Whole-word literal matches of name: (path, line, text) tuples, .gitignore honoured."""
    if shutil.which("rg") and not os.environ.get(ENV_NO_RG):
        cmd = ["rg", "--fixed-strings", "--word-regexp", "--line-number", "--no-heading", "--null",
               "--with-filename", "--hidden", "--glob", "!.git", "--color", "never", "-e", name]
        return _run_search(cmd, root)
    mode = "--untracked" if is_git_repo(root) else "--no-index"
    cmd = ["git", "grep", "-n", "-w", "-F", "-I", "-z", mode, "-e", name]
    return _run_search(cmd, root)


def is_excluded(path: str, excludes: list[str]) -> bool:
    return any(path == ex or path.startswith(ex + "/") for ex in excludes)


def find_hits(roots: list[Path], excludes: dict[Path, list[str]], name: str,
              line_filter: re.Pattern | None = None) -> list[Hit]:
    hits = []
    for root in roots:
        for path, number, text in search_repo(root, name):
            if is_excluded(path, excludes[root]) or (line_filter and not line_filter.search(text)):
                continue
            hits.append(Hit(root.name, path, number, text.strip()[:MAX_LINE_CHARS]))
    return sorted(hits, key=lambda h: (h.repo, h.path, h.line))


def derive_links(name: str, links: list[dict]) -> list[tuple[str, str, str, str | None]]:
    """(link name, other form, derived name, pattern) for each other side of each matching link."""
    words = split_words(name)
    derived = []
    for link in links:
        sides = link.get("side", [])
        if not words or not any(render(words, s["form"]) == name for s in sides):
            continue
        for side in sides:
            other = render(words, side["form"])
            if other != name:
                derived.append((link.get("name", "link"), side["form"], other, side.get("pattern")))
    return derived


def run_refs(roots: list[Path], extra_excludes: list[str], name: str) -> dict:
    configs = {root: load_config(root) for root in roots}
    excludes = {root: [e.strip("/") for e in [*extra_excludes, *configs[root].get("exclude", [])]]
                for root in roots}
    links = [link for config in configs.values() for link in config.get("link", [])]
    hits = find_hits(roots, excludes, name)
    seen = {(h.repo, h.path, h.line) for h in hits}
    linked = []
    for link_name, form, derived_name, pattern in derive_links(name, links):
        line_filter = re.compile(pattern.replace(PLACEHOLDER, re.escape(derived_name))) if pattern else None
        extra = [h for h in find_hits(roots, excludes, derived_name, line_filter)
                 if (h.repo, h.path, h.line) not in seen]
        seen.update((h.repo, h.path, h.line) for h in extra)
        if extra:
            linked.append({"link": link_name, "form": form, "name": derived_name, "hits": extra})
    return {"name": name, "repos": [r.name for r in roots], "hits": hits, "linked": linked}


def format_section(hits: list[Hit], limit: int | None, indent: str = "") -> list[str]:
    lines, shown, last_file = [], 0, None
    for hit in hits:
        if limit is not None and shown >= limit:
            lines.append(f"{indent}... {len(hits) - shown} more (raise --max)")
            break
        if (hit.repo, hit.path) != last_file:
            lines.append(f"{indent}{hit.repo}/{hit.path}")
            last_file = (hit.repo, hit.path)
        lines.append(f"{indent}  {hit.line}: {hit.text}")
        shown += 1
    return lines


def format_text(result: dict, limit: int | None) -> str:
    def count(hits):
        return f"{len(hits)} hits in {len({(h.repo, h.path) for h in hits})} files"

    lines = [f"refs {result['name']}: {count(result['hits'])}"]
    lines += format_section(result["hits"], limit)
    for group in result["linked"]:
        lines.append(f"linked: {group['link']} ({group['form']} {group['name']}): {count(group['hits'])}")
        lines += format_section(group["hits"], limit, "  ")
    return "\n".join(lines)


def to_json(result: dict) -> dict:
    def hit(h: Hit) -> dict:
        return {"repo": h.repo, "file": h.path, "line": h.line, "text": h.text}

    return {"name": result["name"], "repos": result["repos"],
            "hits": [hit(h) for h in result["hits"]],
            "linked": [{"link": g["link"], "form": g["form"], "name": g["name"],
                        "hits": [hit(h) for h in g["hits"]]} for g in result["linked"]]}


def resolve_roots(repos: list[str]) -> list[Path]:
    return [repo_root(Path(r).resolve()) for r in repos] if repos else [repo_root(Path.cwd())]


def run_check(roots: list[Path]) -> int:
    failed = False
    for root in roots:
        file = root / CONFIG_NAME
        if not file.is_file():
            print(f"{root.name}: no {CONFIG_NAME}")
            continue
        try:
            problems = validate_config(load_config(root))
        except tomllib.TOMLDecodeError as error:
            problems = [f"not valid TOML: {error}"]
        for problem in problems:
            print(f"{root.name}: {problem}")
        print(f"{root.name}: {'FAIL' if problems else 'ok'}")
        failed = failed or bool(problems)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find every whole-word usage of a name.")
    parser.add_argument("name", help=f"the name to find, or `{CHECK_COMMAND}` to validate refs.toml")
    parser.add_argument("--repo", action="append", default=[], help="repo to search (repeatable)")
    parser.add_argument("--exclude", action="append", default=[], help="repo-relative path to skip")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--max", type=int, default=None, help="hits listed per section")
    args = parser.parse_args(argv)
    roots = resolve_roots(args.repo)
    if args.name == CHECK_COMMAND:
        return run_check(roots)
    result = run_refs(roots, args.exclude, args.name)
    if args.json:
        print(json.dumps(to_json(result), indent=2))
    else:
        print(format_text(result, args.max))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
