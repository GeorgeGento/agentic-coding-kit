---
packages: [core, deploy, tests]
type: feat
---

# docs_check.py: a gate for the README map

- `core/bin/docs_check.py` (deployed to `~/.agent-workflows/bin/`): fails when a README link does not resolve, a README
  is not reachable by links from the root README, or a package/feature README lacks the What / Why / How / Use /
  Built with opening block in its first 15 lines. READMEs come from `git ls-files`, so `.gitignore` is honoured.
- Shrink-only baseline for repos with existing READMEs: `--baseline-init` records today's offenders in
  `docs-check-baseline.txt` (refuses to overwrite), a baselined README that is modified in the working tree must pass,
  a fixed entry fails until `--baseline-prune` drops it, and prune never adds.
  `--base <ref>` (CI on a clean checkout) also enforces baselined READMEs changed since that ref.
- Handles subfolder-of-git repos, non-ASCII paths (`git -z`), percent-encoded and `<angled>` link targets, any URL
  scheme or `//host` link (skipped), links to a folder (reach its README), and symlinks pointing outside the repo.
- Use-line staleness check: backticked code names on the **Use** line (`provideX(...)` -> `provideX`) must have a
  whole-word hit in a non-markdown file, via `refs.py`'s search (deployed next to it); a renamed entry point fails.
- `core/guidelines/workflow.md`: "Concrete only" rule for the opening block (no filler; one home per fact); the
  documentation-map gate line now names the command and the baseline steps.
- `tests/test_core_links.py` reuses `docs_check.links_in` instead of its own copy; `tests/test_docs_check.py` covers
  the checks and the baseline.

## Changes to existing behaviour

- Agents creating or adopting a README map add `docs_check.py` to the project's gate (and a baseline when READMEs
  already exist).
