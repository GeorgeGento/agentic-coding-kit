#!/usr/bin/env python3
"""Build and check a code-only graphify graph for a repo: no LLM, no token cost.

Usage:
    python codegraph.py build [repo] [--exclude <folder>]...    # (re)build graphify-out/ (cached per file: incremental)
    python codegraph.py status [repo] [--exclude <folder>]...   # fresh | stale | missing; exit 1 unless fresh

`build` reads only source code (graphify's AST extraction), writes graphify-out/graph.json and GRAPH_REPORT.md, and warns
when graphify-out/ is not git-ignored. Docs, papers and images are never sent to a model here: that costs tokens and is a
separate, deliberate step.

What is left out: in a git repo, everything git ignores (`git ls-files --cached --others --exclude-standard`), so each
language's own ignores apply (Rust `target/`, Gradle `build/` and `.gradle/`, `node_modules/`, ...); EXCLUDED_DIRS always
(also the fallback outside git); and every `--exclude` folder name or repo-relative path (checked-in generated code,
vendored copies).

`status` compares graph.json with the last commit and with changed or new files in the working tree.

graphify must be importable by the Python that runs this script (`pip install graphifyy`, or a uv/pipx tool install whose
python runs this file). The worker pool needs the `__main__` guard below: on Windows each worker re-imports this module.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

OUT_DIR = "graphify-out"
GRAPH_FILE = "graph.json"
REPORT_FILE = "GRAPH_REPORT.md"
# Generated, vendored or copied trees: indexing them duplicates code and buries the repo's own structure.
EXCLUDED_DIRS = frozenset(
    {
        "node_modules",
        "dist",
        "target",
        "build",
        "out",
        ".gradle",
        ".output",
        ".angular",
        ".next",
        ".venv",
        "venv",
        "__pycache__",
        ".git",
        ".worktrees",
        OUT_DIR,
    }
)
GIT_TIMEOUT = 30


def is_excluded(path: Path, root: Path, extra: tuple[str, ...] = ()) -> bool:
    """True when `path` is outside `root`, or a folder of it is in EXCLUDED_DIRS or matches an `extra` entry (a folder
    name, or a repo-relative folder path such as `src/generated`)."""
    try:
        parts = path.resolve().relative_to(root.resolve()).parts
    except ValueError:
        return True
    folders = parts[:-1]
    if any(part in EXCLUDED_DIRS for part in folders):
        return True
    for entry in extra:
        wanted = tuple(p for p in entry.replace("\\", "/").strip("/").split("/") if p)
        if not wanted:
            continue
        if len(wanted) == 1 and wanted[0] in folders:
            return True
        if folders[: len(wanted)] == wanted:
            return True
    return False


def git_visible(root: Path) -> set[Path] | None:
    """The files git does not ignore (tracked plus untracked), or None outside a git repo."""
    listed = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if listed.returncode != 0:
        return None
    return {(root / name).resolve() for name in listed.stdout.split("\0") if name}


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=GIT_TIMEOUT, check=False
    )


def is_ignored(root: Path) -> bool:
    """True when git ignores graphify-out/ (or the folder is not a git repo, where there is nothing to protect)."""
    if git(root, "rev-parse", "--git-dir").returncode != 0:
        return True
    return git(root, "check-ignore", "-q", f"{OUT_DIR}/{GRAPH_FILE}").returncode == 0


def status(root: Path, extra: tuple[str, ...] = ()) -> str:
    """`missing`, `stale` (older than the last commit or a changed file) or `fresh`."""
    graph = root / OUT_DIR / GRAPH_FILE
    if not graph.is_file():
        return "missing"
    built = graph.stat().st_mtime
    last_commit = git(root, "log", "-1", "--format=%ct")
    if last_commit.returncode == 0 and last_commit.stdout.strip() and float(last_commit.stdout.strip()) > built:
        return "stale"
    changed = git(root, "status", "--porcelain", "--untracked-files=all")
    for line in changed.stdout.splitlines() if changed.returncode == 0 else []:
        name = line[3:].split(" -> ")[-1].strip('"')
        path = root / name
        if path.is_file() and not is_excluded(path, root, extra) and path.stat().st_mtime > built:
            return "stale"
    return "fresh"


def build(root: Path, extra: tuple[str, ...] = ()) -> int:
    try:
        from graphify.analyze import god_nodes, suggest_questions, surprising_connections
        from graphify.build import build_from_json
        from graphify.cluster import cluster, score_all
        from graphify.detect import detect, save_manifest
        from graphify.export import to_json
        from graphify.extract import collect_files, extract
        from graphify.report import generate
    except ImportError:
        print(f"codegraph: graphify is not importable by {sys.executable} (pip install graphifyy)", file=sys.stderr)
        return 2

    out = root / OUT_DIR
    out.mkdir(exist_ok=True)
    (out / ".graphify_python").write_text(sys.executable, encoding="utf-8")
    (out / ".graphify_root").write_text(str(root), encoding="utf-8")

    found = detect(root)
    visible = git_visible(root)
    code: list[Path] = []
    for entry in found.get("files", {}).get("code", []):
        path = Path(entry)
        for file in collect_files(path) if path.is_dir() else [path]:
            if is_excluded(file, root, extra):
                continue
            if visible is not None and file.resolve() not in visible:
                continue
            code.append(file)
    if not code:
        print(f"codegraph: no code files in {root}", file=sys.stderr)
        return 1

    extraction = extract(code, cache_root=root)
    extraction = {
        "nodes": extraction["nodes"],
        "edges": extraction["edges"],
        "hyperedges": [],
        "input_tokens": 0,
        "output_tokens": 0,
    }
    graph = build_from_json(extraction, root=str(root), directed=False)
    if graph.number_of_nodes() == 0:
        print("codegraph: the extraction produced no nodes; nothing written", file=sys.stderr)
        return 1
    communities = cluster(graph)
    cohesion = score_all(graph, communities)
    labels = {cid: f"Community {cid}" for cid in communities}
    gods = god_nodes(graph)
    surprises = surprising_connections(graph, communities)
    questions = suggest_questions(graph, communities, labels)
    if not to_json(graph, communities, str(out / GRAPH_FILE)):
        print("codegraph: graphify refused to shrink graph.json; delete graphify-out/ for a clean rebuild", file=sys.stderr)
        return 1
    files = [str(f) for f in code]
    detection = {"files": {"code": files}, "total_files": len(files), "total_words": found.get("total_words", 0)}
    report = generate(
        graph, communities, cohesion, labels, gods, surprises, detection, {"input": 0, "output": 0}, str(root),
        suggested_questions=questions,
    )
    (out / REPORT_FILE).write_text(report, encoding="utf-8")
    save_manifest({"code": files}, root=str(root))
    print(
        f"codegraph: {root.name}: {len(files)} code files, {graph.number_of_nodes()} nodes, "
        f"{graph.number_of_edges()} edges, {len(communities)} communities, 0 tokens"
    )
    if not is_ignored(root):
        print(f"codegraph: warning: {OUT_DIR}/ is not git-ignored in {root}; add it to .gitignore", file=sys.stderr)
    return 0


def parse(argv: list[str]) -> tuple[str, Path, tuple[str, ...]] | None:
    """`(command, repo, extra excludes)`, or None for a bad command line."""
    if not argv or argv[0] not in {"build", "status"}:
        return None
    command, rest = argv[0], argv[1:]
    repo: str | None = None
    extra: list[str] = []
    i = 0
    while i < len(rest):
        if rest[i] == "--exclude":
            if i + 1 >= len(rest):
                return None
            extra.append(rest[i + 1])
            i += 2
        elif rest[i].startswith("--exclude="):
            extra.append(rest[i].split("=", 1)[1])
            i += 1
        elif rest[i].startswith("-") or repo is not None:
            return None
        else:
            repo = rest[i]
            i += 1
    return command, Path(repo or ".").resolve(), tuple(extra)


def main(argv: list[str]) -> int:
    parsed = parse(argv)
    if parsed is None:
        print(__doc__.strip().split("\n\n")[1], file=sys.stderr)
        return 2
    command, root, extra = parsed
    if not root.is_dir():
        print(f"codegraph: not a folder: {root}", file=sys.stderr)
        return 2
    if command == "build":
        return build(root, extra)
    state = status(root, extra)
    print(f"codegraph: {state}")
    return 0 if state == "fresh" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
