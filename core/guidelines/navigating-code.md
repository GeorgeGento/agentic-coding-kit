# Navigating Code: refs and graphify

Read when you need to understand an unfamiliar codebase or find what a change touches. Two tools, two jobs:

- **Blast radius / usages** ("what does changing X touch"): `refs`. Complete by design; it may over-report but never misses a textual occurrence.
- **Orientation** (overview, communities, hub nodes, code plus docs together): graphify through `codegraph.py`. It is a map, not a reference list.

Never use a graph's `affected` as the list of what a change touches: name-based linking across files measurably misses re-exports, module paths and cross-language links (on one real repo it found 2 of 16 files that use a type).

## Usages and blast radius: refs

`python "$HOME/.agent-workflows/bin/refs.py" <name> [--repo <path>]... [--exclude <path>]... [--json] [--max N]`

- Run it before changing a public symbol, in reviewer and tester briefs (paste the file list into SCOPE/CONTEXT), and whenever a change crosses languages.
- It matches the name as a whole word, in every language, honouring `.gitignore`, grouped by file with line numbers. Several `--repo` values search several repos in one call: use that when an app consumes a library through copies or a published package.
- **Over-reporting is expected.** Comments, docs, changelogs and same-named symbols in other modules all show. Skim by file path and keep the ones that are real uses. A hit you cannot place is a hit to read, not to drop.
- **Copies:** tracked vendored or generated copies repeat every hit. Exclude them with `--exclude <path>` or `exclude` in the repo's `refs.toml`.
- **Cross-language links:** the repo's `refs.toml` derives other spellings (`voice_unload` to `voice-unload`, `endpoint_silence_ms` to `endpointSilenceMs`) and shows the extra hits under `linked:`. When you meet a new naming convention that crosses a boundary (a command name, a schema to its generated type), add a link there instead of remembering it. `refs.py check` validates the file; `core/bin/refs.example.toml` (next to the script, deployed with it) has stack-neutral recipes.
- Zero hits is real: the name appears nowhere as a whole word. Try the other spellings before concluding it is unused (dynamic names built at runtime can never be found textually).

## Orientation: graphify

### When it pays

- **Use it:** repos with roughly 150+ source files, multi-session work on the same repo, onboarding into code you didn't write, seeing how areas and hub modules connect before a larger design change. For what a specific change touches, use `refs`.
- **Skip it:** small repos, single-file fixes, or when you already know the exact files. Reading 2–3 known files is cheaper than any query.

### Build once, keep it fresh

- **First build:** `python "$HOME/.agent-workflows/bin/codegraph.py" build <repo>`. It reads only source code (no LLM, no token cost), skips everything the repo's `.gitignore` ignores plus generated and vendored folders (`node_modules`, `dist`, `target`, `build`, `.gradle`, worktrees, ...; add more with `--exclude <folder>`, repeatable), writes `graphify-out/` without the HTML view, and warns when `graphify-out/` is not git-ignored. Docs, papers, and images go through LLM extraction in the graphify skill, which costs tokens: run that only when the question is about them, and never `--mode deep` by default.
- **Keep it fresh:**
  - `codegraph.py status <repo>` prints `fresh`, `stale` or `missing` (exit 1 unless fresh). Run it before trusting the graph.
  - `codegraph.py build <repo>` again refreshes it: extraction is cached per file, so only changed files are re-read. Run it after pulling or switching branches, and before a review.
  - `python -m graphify hook install` adds a post-commit hook that does the same automatically. It writes to `.git/hooks`, so ask the user first.
  - After refactors that delete code, delete `graphify-out/` and build again (graphify refuses to shrink a graph in place).
- **Staleness check:** `status` covers it: a graph older than the latest commit or than your own edits is stale.
- **Git:** `graphify-out/` is generated output, so add it to `.gitignore` unless the project deliberately shares the graph.
- **Don't:**
  - run `graphify claude install` (it writes its own section into the project's `CLAUDE.md`; this guideline replaces it);
  - run the MCP server (`--mcp`) or `watch` (background process);
  - use the Neo4j/Obsidian exports, unless the user asks.

### Query it in this order

1. **Orientation:** read the top of `graphify-out/GRAPH_REPORT.md` (overview, main communities, hub nodes), not the whole file.
2. **Focused question:** `python -m graphify query "<question>" --budget 1500`. BFS by default (what is X connected to); `--dfs` traces a chain (how does X reach Y). Matching is literal substring on node labels, so use the code's own identifiers (`TenantGuard`, `resolveScope`), not prose synonyms.
3. **One thing:** `python -m graphify explain "X"` (a node and its neighbours) or `python -m graphify path "A" "B"` (the shortest connection).
4. **Then read only those files.** The graph tells you where to look; the code is the truth.

### Trust, but verify

- The graph is a map, not proof. Edges are tagged EXTRACTED (from the code), INFERRED, or AMBIGUOUS. Confirm anything you're going to act on or report by reading the code.
- A query that returns nothing usually means a vocabulary mismatch or a stale graph, not "no usages". Retry with the exact identifier, then fall back to grep.

## Moving or renaming files

- **Find every referrer first:** `refs`/grep, links, configs, scripts, CI paths, and consumers outside the repo (ask the user; nothing in the tree names them). A file with a live referrer moves only if every referrer is updated in the same change. Apparent disuse is not proof.
- **Copy, verify, then remove.** Copy to the new home, check parity (file count, content), update referrers, then remove the original. Never a blind move of many files.
- **Case collisions:** Windows and macOS file systems ignore case, so renaming to `CONTEXT.md` silently overwrites an existing `context.md`. Check the destination case-insensitively before every rename or copy.

## Live, leftover, ghost

When orienting in unfamiliar code, label what you find before building on it:

- **Live:** in force on the main path. Cite and build against it.
- **Leftover:** still present but no longer the main path (an old route, a v1 service). Touch it only when that path is in scope.
- **Ghost:** named but not wired: stubs, dead types, docs or comments for functions that don't exist. Never build against it; report it.

When product names and code names disagree, state both once ("Chat = `Incubator`") in your notes or the brief.

## In briefs (the Lead)

- **Reviewer and tester briefs:** for each public symbol the diff changes, run `refs` and paste the resulting file list into SCOPE/CONTEXT. The specialist then reads those files instead of exploring.
- **Executor briefs:** paste the relevant `explain`/`path` output when the task crosses modules, so the executor doesn't rediscover the structure.
- **Fan-outs:** for multi-agent work, the *analyze* task type starts from `GRAPH_REPORT.md` when `graphify-out/` exists (see `protocols/task-types.md`).
