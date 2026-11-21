# refs level 2: exact, compiler-backed references

Status: NOT STARTED (follow-up, recorded 2026-11-21). Build only when a trigger below happens.

`core/bin/refs.py` (level 1) is a whole-word text search plus per-repo cross-language links (`refs.toml`). It is complete
by design but over-reports. Level 2 adds an `--exact` mode that asks each language's own tooling for the real references,
so a hit means "this code uses that symbol", not "this word appears here".

## When to build it (triggers)

- Agents repeatedly misread level-1 output: a common name (`config`, `load`, `Error`) gives hundreds of hits and the real uses get lost, or a same-named symbol in another module is changed by mistake.
- Renames and signature changes need the exact list (a builder must edit every call site and nothing else).
- A user asks for "who calls this method of this class" where the method name is shared by many classes.

Not a trigger: speed. Level 1 is fast enough; level 2 is slower (index or language server start-up).

## What it does

`refs.py <name> --exact [--repo <path>]... [--lang ts|rust|py|...] [--at <file>:<line>]`

1. Find the definition(s) of `<name>`: with `--at`, the symbol at that position; otherwise every definition the level-1
   hits contain (a `class`/`fn`/`def`/`const` line). Several definitions are listed and each gets its own reference list.
2. Ask the language backend for references to each definition (resolves imports, re-exports, aliases, module paths,
   methods of a specific type).
3. Add the level-1 `linked:` hits from `refs.toml` unchanged: no compiler sees across languages, so the links stay the
   bridge (command names, snake/camel fields, schema to generated type).
4. Output: the same grouped format, each hit marked `exact` (from the backend) or `text` (level 1, not confirmed), plus a
   `missed by exact` section: level-1 hits in the same language the backend did not return (dynamic access, strings,
   comments). A short `--json` shape extends the level-1 one with `kind`.

Fallback: a language with no backend available prints a one-line notice and returns the level-1 result for it. `--exact`
never returns less than level 1 silently.

## Backends (one small adapter each, same interface)

Interface: `definitions(root, name, at?) -> [Location]`, `references(root, location) -> [Location]`, `available(root) -> bool`.
Pick per file extension; a repo with several languages runs several backends.

| Language | Backend | How | Notes |
|---|---|---|---|
| TypeScript / JavaScript | the TypeScript language service from the repo's own `node_modules/typescript` | a small Node script run by `refs.py`: create a `LanguageService` from the repo's `tsconfig.json`, call `findReferences` | no new dependency (every TS repo has `typescript`); several tsconfigs (monorepo packages, apps) need a project per config |
| Rust | `rust-analyzer` (rustup component) | `rust-analyzer scip <workspace>` writes a SCIP index once; read definitions and occurrences from it | index per workspace, cached under the user's cache dir keyed by commit + dirty-file hashes; feature-gated code is only seen for the features rust-analyzer enables (default features; document it) |
| Python | `pyright` if installed, else `jedi` if importable | LSP `textDocument/references`, or `jedi.Script.get_references` | optional; skip with a notice when neither exists |
| Kotlin / Java | none by default | text only | a JetBrains or `kotlin-language-server` adapter can be added later; note it |
| Others | none | text only | the interface makes adding one a single file |

Reuse installed tooling only: no new third-party packages in the skillset (`typescript` comes from the project, `rust-analyzer`
from rustup).

## Generic, not project-specific

The skillset is general-purpose. Everything project-specific (which tsconfigs, which Cargo workspaces, excludes) comes from
`refs.toml`:

```toml
[exact]
tsconfig = ["tsconfig.json", "packages/*/tsconfig.lib.json"]   # globs; default: every tsconfig.json not ignored
cargo = ["Cargo.toml"]                                          # workspace roots; default: top-level Cargo.toml
```

`refs.py check` validates these too.

## Caching and cost

- SCIP and the TS program are built once per repo and cached (key: HEAD commit + hash of changed files from
  `git status`), so a second query is fast. `--no-cache` rebuilds.
- Large repos: the first Rust index can take minutes; print progress and the cache path.
- Never write into the repo; cache under the OS cache dir (`%LOCALAPPDATA%`, `~/.cache`).

## Tests (stdlib unittest, throwaway repos)

- Backend selection and the fallback notice (backend absent).
- Merge logic with a fake backend: `exact` vs `text` marking, `missed by exact`, links kept.
- TS adapter on a tiny temp project (a re-export through `index.ts` and an alias import): skipped when `node`/`typescript`
  are absent.
- Rust adapter on a tiny temp crate with `crate::module::Type` and `use ... as ...`: skipped when `rust-analyzer` is absent.
- Cache key changes when a file changes.

## Effort

About 2-3 days: the interface and merge (half a day), the TS adapter (1 day, incl. monorepo tsconfigs), the Rust SCIP
adapter (1 day), tests and the guideline update (`navigating-code.md`: when to add `--exact`).

## Open questions

- Generic names with many definitions: list each definition's references separately (planned) or ask for `--at`?
- Rust features: index with `--all-features` (more code seen, slower, may not build) or the defaults?
- Should reviewer briefs default to `--exact` once it exists, keeping level 1 for cross-language links?
