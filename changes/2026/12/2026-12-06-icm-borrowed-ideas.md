---
packages: [core, tests]
type: feat
---

# Docs map, plan verdicts, brief exclusions, safe moves, core link check

Ideas borrowed from the icm-architect skill (folder structure as agent architecture), rewritten for this repo; no package added.

- `tests/test_core_links.py`: every relative markdown link in `core/` must resolve (fenced code, inline code and HTML
  comments skipped), so a rename can't silently break the router.
- `core/guidelines/workflow.md`: new "Documentation map" rules (root README → package/app README → feature README,
  links go down, one home per fact, entry file routes to the map, a reachability gate); and "Check verdicts live in the plan" (`check: pass` / `check: fail: <why>` under
  each planned item).
- `core/protocols/hierarchy.md`: briefs name the feature README(s) for SCOPE in CONTEXT, gain an optional `EXCLUDE:`
  field, and ACCEPTANCE asks for the feature README to be updated when public API or usage changes.
- `core/guidelines/navigating-code.md`: also label code as live, leftover or ghost before building on it.
- `core/guidelines/navigating-code.md`: new "Moving or renaming files": find every referrer first, copy-verify-remove,
  check case-insensitive collisions before a rename.
- `CLAUDE.md` (this repo): no private project names in `core/`, `changes/` or other docs.

## Changes to existing behaviour

- Agents now record check verdicts in the plan doc and stop an item on `check: fail`.
- Briefs get longer by up to two lines (feature README paths, EXCLUDE).
- In projects with no README map, agents may propose one plus a reachability check; the project's own convention wins.
- Moves and renames take an extra referrer and case-collision check first.
