---
packages: [core]
type: feat
---

# refs: complete usage search with cross-language links; graphify for orientation only

- `core/bin/refs.py` (deployed to `~/.agent-workflows/bin/`, with `refs.example.toml`): `refs.py <name> [--repo <path>]...
  [--exclude <path>]... [--json] [--max N]` lists every whole-word occurrence of a name, grouped by file, honouring
  `.gitignore` (`rg` when on PATH, else `git grep`; `REFS_NO_RG=1` forces `git grep`). It may over-report and never
  misses a textual occurrence. Several `--repo` values search several repos in one call.
- A per-repo `refs.toml` holds `exclude` paths and cross-language `[[link]]` entries: sides with a case form (`snake`,
  `camel`, `kebab`, `pascal`) and an optional regex template with `{name}`. A name written in one side's form also
  searches the other sides' spellings; the new hits show under `linked:`. `refs.py check` validates the file. The
  script ships no stack-specific links; `refs.example.toml` has stack-neutral recipes.
- `core/guidelines/codebase-graph.md` is now `core/guidelines/navigating-code.md` with two jobs: `refs` for usages and
  blast radius, graphify (through `codegraph.py`) for orientation. A graph's `affected` is no longer trusted as complete:
  on a real repo it found 2 of the 16 files that use a type.
- Follow-up, not built: an exact, compiler-backed `--exact` mode (TypeScript language service, rust-analyzer SCIP), with
  its triggers, design and effort in `docs/plans/refs-level-2.md`.
- `tests/test_refs.py`: whole word, `.gitignore`, `--exclude`, transforms, links, several repos, `--json`, `check`, and the
  `git grep` fallback, in a throwaway git repo.

## Changes to existing behaviour

- Agents use `refs` for blast radius (reviewer and tester roles, brief template) and graphify only for orientation:
  the reviewer and tester roles no longer run `graphify affected`.
- The guideline file moved: router row, README and the deploy test now point at `guidelines/navigating-code.md`. After
  deploying, the old `codebase-graph.md` disappears from the target (guidelines are replaced wholesale).
- `deploy.py` also installs `refs.py` and `refs.example.toml` to `~/.agent-workflows/bin/`.
