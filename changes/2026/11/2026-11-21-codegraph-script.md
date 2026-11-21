---
packages: [core]
type: feat
---

# `codegraph.py`: one command for a code-only graphify graph

- `core/bin/codegraph.py` (deployed to `~/.agent-workflows/bin/`): `build [repo]` makes a code-only graphify graph (AST
  only: no LLM, no tokens) and warns when `graphify-out/` is not git-ignored; a rebuild is incremental through graphify's
  per-file cache. `status [repo]` prints `fresh` / `stale` / `missing` (older than the last commit or a changed file;
  changes in excluded folders do not count).
- What is left out, for any language: everything the repo's git ignores (`git ls-files --cached --others
  --exclude-standard`, so Rust `target/`, Gradle `build/` and `.gradle/`, `node_modules/` follow the repo's own
  `.gitignore`); a fixed list of generated and vendored folders (also the fallback outside git); and every
  `--exclude <folder name | repo-relative path>` (repeatable) for checked-in generated code or vendored copies.
- The script keeps the `__main__` guard graphify's worker pool needs on Windows (without it every worker re-imports the
  script and dies: a first ad-hoc run indexed 0 of 6,640 files).
- `core/guidelines/navigating-code.md` builds and checks the graph through the script instead of the skill's long steps.
- `tests/test_codegraph.py`: exclusions, staleness, the `.gitignore` check and the command line, in a throwaway git repo.

## Changes to existing behaviour

The guideline no longer tells agents to run `python -m graphify update .` or `/graphify .` for code graphs; the skill
stays for graphs that include docs, papers or images.
