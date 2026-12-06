#!/usr/bin/env python3
"""Check a project's README map: links resolve, every README is reachable from the root, and every
package/feature README opens with the What / Why / How / Use / Built with block whose Use-line code
names (`provideX(...)`) still exist in a non-markdown file (a cheap staleness check).

Usage:
    python docs_check.py [repo] [--exclude PATH ...] [--base REF]   # gate: exit 1 on any new problem
    python docs_check.py [repo] --baseline-init                      # first run: record today's offenders
    python docs_check.py [repo] --baseline-prune                     # drop baseline entries that are fixed

Python stdlib only; read-only except for the baseline file. READMEs come from `git ls-files` (so
.gitignore is honoured) or, outside git, a walk that skips SKIP_DIRS. The baseline
(`docs-check-baseline.txt`, one `<kind> <path>` per line) only shrinks: init refuses to overwrite it,
prune only removes, and a baselined README that is modified in the working tree (or since --base, which
is how CI on a clean checkout enforces it) must pass anyway. The baseline is per README and kind, so a
new problem of the same kind in an untouched baselined README is not reported.
"""

from __future__ import annotations

import argparse
import os
import re
import urllib.parse
import subprocess
import sys
from collections import deque
from pathlib import Path

# refs.py is deployed next to this script; its whole-word search (rg or git grep) checks Use-line names.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import refs  # noqa: E402

BASELINE_NAME = "docs-check-baseline.txt"
README = "readme.md"
BLOCK_LABELS = ("What", "Why", "How", "Use", "Built with")
BLOCK_WINDOW = 15  # the opening block must sit within the README's first lines
SKIP_DIRS = {".git", "node_modules", "dist", "target", ".output", "fixtures", "__pycache__"}
KINDS = ("link", "orphan", "block", "use")
DOC_SUFFIXES = (".md", ".mdx", ".markdown", ".txt", ".rst")
USE_NAME = re.compile(r"([A-Za-z_$][\w$]*)(?=$|[(<.])")

# [text](target) or [text](<target with spaces>)
LINK = re.compile(r"\]\(<([^>]+)>\)|\]\(([^)\s]+)\)")
FENCE = re.compile(r"^\s*(```|~~~)")
# Inline code and HTML comments hold format examples such as `[Title](file.md)`, not links.
NOT_PROSE = re.compile(r"`[^`]*`|<!--.*?-->")
# Any URL scheme (http:, mailto:, tel:, ...; 2+ letters so a Windows drive letter is not one),
# protocol-relative //host links, and in-page anchors are not files to check.
EXTERNAL = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]+:|//|#)")


def links_in(md: Path) -> list[tuple[int, str]]:
    """(line number, target) for every relative link in md, outside code and comments."""
    found, in_fence = [], False
    for number, line in enumerate(md.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            for angled, plain in LINK.findall(NOT_PROSE.sub("", line)):
                target = angled or plain
                if not EXTERNAL.match(target):
                    found.append((number, target))
    return found


def resolve(md: Path, target: str) -> Path:
    return (md.parent / urllib.parse.unquote(target.split("#", 1)[0])).resolve()


def _git(repo: Path, *args: str) -> list[str] | None:
    """Git output split on NUL: callers pass -z, so non-ASCII paths arrive unquoted."""
    try:
        out = subprocess.run(["git", *args], cwd=repo, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return [p for p in out.stdout.decode("utf-8", errors="replace").split("\0") if p]


def _norm(path: str) -> str:
    path = path.replace("\\", "/").strip("/")
    return path[2:] if path.startswith("./") else path


def _walk(repo: Path) -> list[Path]:
    """Every file under repo outside SKIP_DIRS, without descending into them."""
    found = []
    for folder, dirs, names in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        found += [Path(folder) / n for n in names]
    return found


def readmes(repo: Path, excludes: list[str]) -> list[Path]:
    listed = _git(repo, "ls-files", "-z", "-co", "--exclude-standard")
    paths = [repo / p for p in listed] if listed is not None else _walk(repo)
    excludes = [_norm(e) for e in excludes]
    keep = []
    for p in paths:
        rel = p.relative_to(repo).as_posix()
        if p.name.lower() != README or not p.is_file() or SKIP_DIRS.intersection(Path(rel).parts):
            continue
        if any(rel == e or rel.startswith(e + "/") for e in excludes):
            continue
        resolved = p.resolve()
        if repo in resolved.parents:  # a symlink or junction pointing outside the repo is not ours
            keep.append(resolved)
    return sorted(keep)


def modified(repo: Path, base: str | None = None) -> set[str]:
    """Repo-relative paths changed against HEAD (or against base, e.g. a CI branch point), plus untracked ones."""
    changed = _git(repo, "diff", "-z", "--name-only", "--relative", base or "HEAD") or []
    return set(changed) | set(_git(repo, "ls-files", "-z", "-o", "--exclude-standard") or [])


def _label(label: str) -> re.Pattern:
    return re.compile(rf"^\s*(?:[-*]\s+)?\*\*{re.escape(label)}:\*\*")


def missing_labels(md: Path) -> list[str]:
    head = md.read_text(encoding="utf-8", errors="replace").splitlines()[:BLOCK_WINDOW]
    return [label for label in BLOCK_LABELS if not any(_label(label).match(line) for line in head)]


def use_names(md: Path) -> list[str]:
    """Code names in the Use line's backticks: `provideX({ mode })` -> provideX, `Foo.bar()` -> Foo.
    A span that does not start with a name followed by `(`, `<`, `.` or its end (a shell command,
    a sentence) is not a code reference and is skipped."""
    head = md.read_text(encoding="utf-8", errors="replace").splitlines()[:BLOCK_WINDOW]
    line = next((line for line in head if _label("Use").match(line)), "")
    return sorted({m.group(1) for span in re.findall(r"`([^`]+)`", line)
                   if (m := USE_NAME.match(span.strip()))})


def counts_as_code(path: str, excludes: list[str]) -> bool:
    """A hit proves the name exists only in the project's own non-doc files: not in docs, the
    baseline, SKIP_DIRS (vendored or built copies) or an excluded folder."""
    if path.lower().endswith(DOC_SUFFIXES) or Path(path).name == BASELINE_NAME:
        return False
    if SKIP_DIRS.intersection(Path(path).parts[:-1]):
        return False
    return not any(path == e or path.startswith(e + "/") for e in excludes)


def stale_names(repo: Path, names: list[str], cache: dict[str, bool], excludes: list[str]) -> list[str]:
    """Names with no whole-word hit in a code file (the README itself does not count)."""
    stale = []
    for name in names:
        if name not in cache:
            try:
                hits = refs.search_repo(repo, name)
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:  # no rg/git, or timeout
                if not cache:
                    print(f"docs check: Use-line names not checked ({error})", file=sys.stderr)
                hits = [("unchecked", 0, "")]
            cache[name] = any(path == "unchecked" or counts_as_code(path, excludes) for path, _, _ in hits)
        if not cache[name]:
            stale.append(name)
    return stale


def find_problems(repo: Path, excludes: list[str]) -> list[tuple[str, str, str]]:
    """(kind, path, detail) for every problem in the repo's README map."""
    repo = repo.resolve()
    files = readmes(repo, excludes)
    def rel(path: Path) -> str:
        return path.relative_to(repo).as_posix()

    problems, found_names = [], {}
    root = next((f for f in files if f.parent == repo), None)
    for md in files:
        for number, target in links_in(md):
            if not resolve(md, target).exists():
                problems.append(("link", rel(md), f"line {number}: {target} does not exist"))
        if md == root:
            continue
        if labels := missing_labels(md):
            problems.append(("block", rel(md), "opening block lacks " + ", ".join(labels)))
        if stale := stale_names(repo, use_names(md), found_names, [_norm(e) for e in excludes]):
            problems.append(("use", rel(md), "Use line names " + ", ".join(stale) + ", found in no code file"))
    if root is None:
        problems.append(("orphan", "README.md", "no root README.md"))
        return problems
    # Walk every linked .md (an index page may link the READMEs), starting at the root README.
    seen, queue = {root}, deque([root])
    while queue:
        md = queue.popleft()
        for _, target in links_in(md):
            path = resolve(md, target)
            if path.is_dir():  # [pkg](packages/a/) reaches that folder's README
                path = next((c.resolve() for c in path.iterdir() if c.name.lower() == README), path)
            if path.suffix.lower() == ".md" and path.is_file() and path not in seen and repo in path.parents:
                seen.add(path)
                queue.append(path)
    problems += [("orphan", rel(md), "not reachable by links from the root README")
                 for md in files if md not in seen]
    return problems


def read_baseline(path: Path) -> set[tuple[str, str]]:
    if not path.is_file():
        return set()
    entries = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        kind, _, file = line.strip().partition(" ")
        if kind in KINDS and file:
            entries.add((kind, file))
    return entries


def write_baseline(path: Path, entries: set[tuple[str, str]]) -> None:
    path.write_text("".join(f"{k} {f}\n" for k, f in sorted(entries)), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a project's README map.")
    parser.add_argument("repo", nargs="?", default=".")
    parser.add_argument("--exclude", action="append", default=[], help="repo-relative path to skip")
    parser.add_argument("--base", help="git ref (e.g. origin/main in CI): baselined READMEs changed since it must pass")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--baseline-init", action="store_true")
    mode.add_argument("--baseline-prune", action="store_true")
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        print(f"not a directory: {repo}", file=sys.stderr)
        return 2
    if args.base and _git(repo, "rev-parse", "--verify", "--quiet", args.base + "^{commit}") is None:
        print(f"--base: not a commit in this repo: {args.base}", file=sys.stderr)
        return 2
    baseline_path = repo / BASELINE_NAME
    problems = find_problems(repo, args.exclude)
    current = {(k, f) for k, f, _ in problems}

    if args.baseline_init:
        if baseline_path.exists():
            print(f"{BASELINE_NAME} exists; it only shrinks (use --baseline-prune)", file=sys.stderr)
            return 2
        write_baseline(baseline_path, current)
        print(f"wrote {BASELINE_NAME}: {len(current)} entr{'y' if len(current) == 1 else 'ies'}")
        return 0

    baseline = read_baseline(baseline_path)
    if args.baseline_prune:
        if not baseline_path.is_file():
            print(f"no {BASELINE_NAME} to prune")
            return 0
        kept = baseline & current
        write_baseline(baseline_path, kept)
        print(f"pruned {len(baseline) - len(kept)}; {len(kept)} left in {BASELINE_NAME}")
        return 0

    touched = modified(repo, args.base)
    new = [p for p in problems if (p[0], p[1]) not in baseline or p[1] in touched]
    fixed = sorted(baseline - current)
    for kind, file, detail in new:
        print(f"{file}: [{kind}] {detail}")
    for kind, file in fixed:
        print(f"{file}: [{kind}] fixed; run --baseline-prune to drop it from {BASELINE_NAME}")
    left = len(baseline & current)
    if new or fixed:
        print(f"docs check: {len(new)} problem(s), {len(fixed)} stale baseline entr(ies), {left} baselined")
        return 1
    print(f"docs check: ok ({left} baselined)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
