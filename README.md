# agent-workflows

A portable setup for AI coding agents (**Claude Code, Codex, opencode**, and local models through any of them). It provides:

- a lean set of global rules;
- topic guidelines that load **on demand**;
- a flat **agent setup**: the Lead plans and builds, executors take parallel work, specialists check it, and the Lead audits once;
- a machine-wide **queue for heavy commands**, so parallel agents don't freeze the PC, which also turns raw test/build output into short summaries;
- **agent worktree cleanup**, so isolated agent work never piles up on disk;
- **safety guards**: a guard that blocks secret-file reads and asks before destructive commands, and a redactor that masks secrets and personal data before the model sees them.

One source in `core/` is rendered for each tool by `deploy.py`. Works on Windows, macOS and Linux.

## Layout

| Path | What |
| --- | --- |
| `core/rules.md` | Global always-on rules + the "when to read what" router. Rendered as `CLAUDE.md` / `AGENTS.md` |
| `core/guidelines/` | Topic rules: coding-standards (loads every session), plus workflow, testing, performance, debugging, review-standards, navigating-code, design-directions, motion-3d, ui-testing-platforms, git-and-versioning, security-privacy-logging, dependencies-supply-chain, angular-frontend, backend-nodejs, library-design, ux-ui-seo (on demand; their must-dos are a checklist in `rules.md`) |
| `core/guidelines/languages/` | Language-specific rules (on demand): `README.md` index → one file per language (`javascript-typescript.md`, …) |
| `core/roles/` | `lead` (your main session, loads every session); `executor`, `escalation` and the specialists `reviewer` / `security` / `tester` / `e2e` / `ui-ux` (rendered as subagents) |
| `core/protocols/` | `hierarchy.md` (roles, briefs, the three-stage audit, worktree lifecycle; read by the Lead) · `agent-protocol.md` (the short part inlined into every agent) · `task-types.md` (feature, analyze, review, security, implement, test, refactor) · `teams.md` (multi-agent mechanics: `.team/` state, adversarial verify, dedup, stop conditions) |
| `core/skills/` | Harness-neutral skills (`ionic-capacitor`, vendored; `code-guardrails`; `db-query`) |
| `core/bin/` | `heavy.py` (heavy-command queue) + `heavy_parsers.py` (output summaries) · `worktrees.py` (agent worktree list/apply/clean) · `codegraph.py` (code-only graphify graph, for orientation) · `guardrails.py` (measure code size/complexity with the project's own linters, for the `code-guardrails` skill) · `refs.py` + `refs.example.toml` (complete whole-word usage search across repos, with cross-language links from a per-repo `refs.toml`) · `docs_check.py` (README map gate: links, reachability from the root, opening block; shrink-only baseline) · `guard.py` (blocks secret-file reads, asks before destructive commands and uploads) · `redact.py` (masks secrets and personal data in tool output, queue logs, database rows and the staged diff). Python stdlib only |
| `adapters/claude-code/` | Claude-only extras: the `/setup` skill, `bin/session_cost.py` (token use per session and agent from the local logs) |
| `adapters/opencode/` | opencode plugin that routes heavy commands to the queue |
| `profiles/*.toml` | Role → model defaults and `max_parallel`: `claude`, `openai` (Codex), `opencode`, `local` |
| `deploy.py` | Renders and installs everything for one tool |
| [`core/memory-seed/`](core/memory-seed/README.md) | Seeded into `~/.agent-memory/` if missing: `MEMORY.md`, `README.md`, `settings.toml` |
| `tests/` | `python -m unittest discover tests` |
| `adapters/<tool>/harness-notes.md` | Tool-specific lines rendered into that tool's instructions ("This harness"), so `core/` stays harness-neutral |
| `adapters/claude-code/skills/setup/overlays/` | `<skill>.md` replaces that fetched skill's upstream `SKILL.md` (kept as `UPSTREAM-SKILL.md`) |
| `changes/` | One change fragment per change, `changes/<yyyy>/<mm>/<yyyy-mm-dd>-<slug>.md` (no CHANGELOG.md) |
| `docs/plans/` | Design plans for larger changes |
| `CLAUDE.md` | Rules for working *on* this repo (not deployed) |
| `LICENSE` | MIT |

## Deploy

Requires Python ≥ 3.11. Anything overwritten is backed up to `<target>/.deploy-backups/`; backups from all but the newest `deploy_backup_keep` deploy runs (`settings.toml`, default 5) and the oldest run (what was there before the first deploy) are removed. A deploy whose `settings.toml` could not be read, or whose queue hook or sandbox roots could not be installed, ends with `Done with N warning(s)`, lists the skipped steps and exits 2.

```sh
python deploy.py                       # Claude Code -> ~/.claude (profile: claude)
python deploy.py --tool codex          # Codex       -> ~/.codex, skills in ~/.agents/skills (profile: openai)
python deploy.py --tool opencode       # opencode    -> ~/.config/opencode (profile: opencode)
python deploy.py --profile local       # any tool, different role->model mapping
python deploy.py --max-parallel 3      # default parallel code-changing agents
python deploy.py --dry-run             # preview, change nothing
python deploy.py --link                # symlink guidelines/roles/protocols/skills (live edits)
python deploy.py --no-hook             # skip the queue hook (Claude Code) / plugin (opencode) / sandbox root (Codex)
python deploy.py --target /custom/path
```

**`--target`** moves the home folder too: the folder above the target (two above for opencode) is used as the home, so `~/.agent-memory/`, `~/.agent-workflows/` (scripts, queue, logs) and Codex's `~/.agents/skills/` go there, not into your real home. Use `<temp>/home/.claude` (or `.codex`, `.config/opencode`) to sandbox a test deploy. A target whose home would be the filesystem root (`/`, `/.claude`, a drive root) is rejected.

**Python path:** the Claude Code hooks and the opencode plugin call the Python that ran the deploy (its absolute path is written into them). Deploy with a Python that stays installed, not a temporary venv; if that Python moves or is removed, the heavy-queue hook fails on every command until you re-deploy.

What each tool gets:

| | Claude Code | Codex | opencode |
| --- | --- | --- | --- |
| Instructions | `CLAUDE.md` with `@imports` | `AGENTS.md`, always-loaded files inlined | `AGENTS.md`, inlined |
| Role agents | `agents/<role>.md` (`model:`) | `agents/<role>.toml` (`model`, `developer_instructions`) | `agents/<role>.md` (`mode: subagent`, `model: provider/id`) |
| Skills | `~/.claude/skills/` (+ `/setup`) | `~/.agents/skills/` | `~/.config/opencode/skills/` |
| Heavy queue | PreToolUse hook merged into `settings.json` (+ a SessionStart hook reporting leftover agent worktrees) | instruction (agents call `heavy.py`); lock dir added to `[sandbox_workspace_write] writable_roots` in `config.toml` | `plugins/heavy-queue.js` |
| Safety guards | `PreToolUse` guard hook + `PostToolUse` redactor hook + deny rules for `~/.ssh`, `~/.aws`, `~/.gnupg` in `settings.json`; the harness sandbox when `sandbox = true` | rules, the `db-query` skill and the scripts only (no hooks) | rules, skill and scripts only (no plugin yet) |
| Personal memory | `@~/.agent-memory/MEMORY.md` import (live) | "read `~/.agent-memory/MEMORY.md` at session start" line; memory dir added to `writable_roots` | same instruction line as Codex |

The instructions file is always **rendered** (never symlinked). After editing `core/rules.md`, re-run the deploy.

**Settings:** which model each role uses and `max_parallel` come from, highest first: the `--max-parallel` flag → your `~/.agent-memory/settings.toml` (per tool: `[models.claude-code]`, `[models.codex]`, …) → `profiles/<name>.toml`. A specialist without its own model uses `specialist`. An empty string means the agent inherits the session model. In Claude Code, a `lead` model set in `settings.toml` is written into `settings.json`; otherwise deploy prints where to set it. `/setup` asks for these defaults and writes `settings.toml`.

### Personal memory

`~/.agent-memory/` is one tool-neutral memory folder shared by every harness and project. `MEMORY.md` is the index (`- [Title](file.md) — hook`, one line per entry); each entry is its own file. Every deploy renders the path into the tool's instructions, and **seeds `MEMORY.md`, an explainer `README.md` and a commented-out `settings.toml` (from `core/memory-seed/`), each only if missing**. After that the folder is yours: deploy never overwrites, backs up, links or edits it, even with `--link`. `--dry-run` creates nothing. To sync across machines, make it a private git repo yourself (deploy prints a hint and never runs git).

## Agents

Flat on purpose, to keep token use low without dropping checks:

- **Lead**: the session you talk to. It plans (and waits for your approval), writes small and medium changes itself, and audits everything once.
- **Executor**: one task with a tight file list, including its tests. Spawned only for parallel work or work that would flood the main session.
- **Specialists**: `reviewer`, `security`, `tester`, `e2e` (Playwright), `ui-ux`. Spawned per task type, read-only unless you opt into fixes.
- **Escalation**: strong model, only when an executor fails twice or hits a real design problem.

How they work together:

- The Lead hands down a full **brief** (goal, exact files, acceptance criteria) and gets back a **report** with evidence (the heavy-queue summaries).
- **One audit, three stages:** spec compliance first (bounced at once on a miss), then pattern conformance (every new piece copies an existing project pattern; a second way or an invented one bounces), then quality, performance included. Rework goes back to the same agent, at most twice.
- **`max_parallel`** caps code-changing agents (default from settings; Pro 1, Max 3). The Lead asks once per session, at the first task that would spawn agents: the default, its recommendation for the task, or your own number.
- **Worktrees** only when file lists overlap or a task is experimental, created by hand at `<workspace>/.worktrees/<repo>-<task>` (outside every repo; never the harness's built-in isolation). They share one `.git`. Their changes are applied to your checkout **uncommitted**, tested there, then the worktree and its `agent/*` branch are removed. A task isn't done while one of its worktrees exists.

Roles are not models, so the same protocol runs on any LLM set; without subagents the Lead runs the roles in sequence. Full rules: [`core/protocols/hierarchy.md`](core/protocols/hierarchy.md). Multi-agent task types (feature, review, security, test, …) are in [`core/protocols/task-types.md`](core/protocols/task-types.md).

## Heavy-command queue

Test runners, builds, type-checks and linters (`npm test`, `ng build`, `tsc`, `jest`, `vitest`, `pytest`, `docker build`, `cargo test`, …) wait for one of **2 slots**, shared across every session, project and tool on the machine. They run at **below-normal CPU priority**.

- Cheap commands (`grep`, `git`, `ls`, reading files) are never queued. Neither are dev servers or watch mode (`ng serve`, `npm run dev`, `--watch`), because they never finish.
- On POSIX, a crashed caller's supervisor stops its workload before releasing the OS file lock. Cancellation and normal shell exit also clean up remaining background workers. Windows has no supervisor: the wrapper holds the slot and the OS frees the lock when it exits.
- POSIX workers use a process group. Linux also cleans up adopted descendants that create a separate session. On macOS, descendants that deliberately detach from the process group are outside this cleanup guarantee.
- A heavy command that calls another heavy command doesn't wait in the queue twice.
- If the lock dir can't be written (e.g. a sandbox without it in its writable roots), the command still runs, unqueued, with a warning.

**Output summaries.** The full output goes to `~/.agent-workflows/logs/<project>-<hash>/` (newest `heavy_log_keep` kept, default 20) and the agent sees a summary instead: one line on success, otherwise the failures with `file:line`, capped at ~60 lines. Parsers cover jest, vitest, Playwright, pytest, cargo, tsc / `ng build` and eslint; anything else gets error-like lines plus the tail. The exit code is always the command's own, and a failure is never summarized to nothing. Use `run --raw` or `HEAVY_RAW=1` for raw output.

**Cargo build output.** Cargo never deletes old build output, so a target folder only grows. A command that runs `cargo` also starts `cargo_prune.py --auto` in the background, at most once a day: incremental caches untouched for 7 days and compiled crates untouched for 30 days go, then the oldest until the folder is under 80 GB. A profile with a build running (Cargo's own `.cargo-lock` held) is skipped. Targets: `$CARGO_TARGET_DIR`, `cargo_prune_targets`, else the project's `./target`. Tune or turn it off with the `cargo_prune*` keys in `settings.toml`; by hand: `python ~/.agent-workflows/bin/cargo_prune.py --dry-run [--incremental-days N] [--artifact-days N] [--max-gb N] [--target DIR]`. Results of automatic runs go to `~/.agent-workflows/heavy/cargo-prune.log`.

```sh
python3 ~/.agent-workflows/bin/heavy.py status                                # what's running
python3 ~/.agent-workflows/bin/heavy.py run --shell bash -- "npm test"        # manual use
```

| Env var | Default | Meaning |
| --- | --- | --- |
| `AW_HEAVY_SLOTS` | `2` | concurrent heavy commands |
| `AW_HEAVY_MAX_WAIT` | `480` | seconds to wait for a slot before giving up (exit 75). Keep it under Claude Code's 10-minute tool timeout |
| `AW_HEAVY_DIR` | `~/.agent-workflows/heavy` | lock directory |
| `AW_HEAVY_LOG_DIR` | `~/.agent-workflows/logs` | full-output logs |
| `HEAVY_RAW` | unset | `1` = raw output, no summary |

Claude Code: the hook rewrites matching `Bash`/`PowerShell` commands. Normal permission prompts still apply to the rewritten command.

## Safety guards

Rules in text depend on the model obeying them. These two scripts enforce the ones that matter most. They are silent during ordinary work and cost no context.

**Guard** (`guard.py`, Claude Code `PreToolUse` hook). A block always says what to do instead.

| Rule | What it catches | Decision |
| --- | --- | --- |
| `env-file` | read, edit or print of `.env*` (`.env.example`, `.sample`, `.template` stay readable; writing `.env` from the example is fine) | deny |
| `secret-file` | `*.pem`, `*.key`, `id_rsa*`, `.npmrc`, `.netrc`, `credentials*`, `secrets.*`, anything in `.ssh`, `.aws`, `.gnupg` | deny |
| `env-dump` | bare `env` / `printenv` / `set`, `Get-ChildItem Env:`, `docker compose config` (piped into a search, as in `env \| grep NODE`, is fine: the redactor masks secret-named lines) | deny |
| `delete-outside` | recursive delete outside the project, of a home or drive root, or of a parent of the project (inside the temp folder is fine) | deny |
| `delete-recursive` | recursive delete inside the project | asks you |
| `db-destructive` | `DROP`, `TRUNCATE`, `DELETE` without `WHERE`, `FLUSHALL`, `dropDatabase()` run through a database client (`psql`, `mysql`, `mongosh`, `redis-cli`, …) or an inline script; `prisma migrate reset` and similar. A commit message or a migration file that mentions them is not a run | asks you |
| `git-destructive` | `push --force`, `reset --hard`, `clean -f`, `add -A`, `add .` | asks you |
| `infra-destroy` | `terraform`/`pulumi destroy`, `kubectl delete`, cloud CLI deletes, docker volume removal (`docker compose down -v` included) | asks you |
| `upload` | a file or piped output sent to a remote host (`curl -d @file`, `-F x=@file`, `scp`, `-InFile`); `localhost` is fine | asks you |

Allow a rule for one project in `~/.agent-memory/settings.toml` (outside every repo on purpose: a cloned repo must not be able to switch its own guard off):

```toml
[guard.projects."C:/code/my-app"]
allow = ["env-file"]
```

`[guard] enabled = false` turns it off. A guard that crashes asks you instead of passing or blocking.

**Redactor** (`redact.py`). Masked values become `[redacted:<type>]`.

- Claude Code `PostToolUse` hook on shell, search, web and MCP results. File reads are not rewritten (a masked line would break the next edit of that file; secret files are blocked by the guard).
- The heavy queue's summaries and log files.
- `redact.py rows`: database rows as JSON, masked by column name (email, phone, password, token, address, …) and then by pattern. Prints nothing when the input is not JSON.
- `redact.py check --staged`: secrets in the staged diff as `file:line type`, exit 1.
- Catches private keys, JWTs, vendor-prefixed API keys, `Authorization` header values, connection-string passwords, `KEY=value` and `key: value` pairs named like a secret, emails, international phone numbers written with separators, valid IBANs. Leaves git hashes, UUIDs, ids, and settings that only describe a secret (`TOKEN_TTL`, `SECRET_NAME`) alone.
- `[redact] allow = ["<literal or regex>"]` keeps a value (fixtures, public keys); `enabled = false` turns the hook and the queue masking off.

**Limits, stated plainly:**

- The guard matches known command shapes. A script that opens a secret file itself, or an unusual shell form, gets through. It is one layer, with the deny rules as a second.
- The redactor matches known shapes. A secret with no recognisable shape and personal data in free text (names, addresses) are not caught.
- The redactor changes what the model sees. If you turned on the harness's own telemetry export, that still records the original output.
- Raw queue output (`--raw`, `HEAVY_RAW=1`) streams straight through unmasked by the queue (the hook still masks it in Claude Code).
- Codex and opencode get no enforcement yet: only the rules, the `db-query` skill and the scripts.

**Sandbox (optional).** `sandbox = true` in `settings.toml` turns on Claude Code's OS sandbox for shell commands (file and network limits enforced by the operating system, so it also stops what the guard's patterns miss). It runs on macOS, Linux and WSL2; on native Windows deploy skips it with a warning. An explicit `sandbox.enabled` already in `settings.json` is kept.

## Where the tokens go (Claude Code)

```sh
python ~/.agent-workflows/bin/session_cost.py                     # last 10 sessions, all projects
python ~/.agent-workflows/bin/session_cost.py --project myapp --last 3
python ~/.agent-workflows/bin/session_cost.py --session <id> --json
```

Per session and per agent: turns, the first call's context size (the fixed cost every session pays), fresh input, cache writes and reads, output, one comparable "input-equivalent" number weighted by API price ratios, and which tools' results filled the context. It reads the local logs only; use it before and after a rule change to see whether it helped.

## Finding usages

```
python3 ~/.agent-workflows/bin/refs.py <name> [--repo <path>]... [--exclude <path>]... [--json] [--max N]
python3 ~/.agent-workflows/bin/refs.py check [--repo <path>]...   # validate refs.toml
```

Whole-word, every language, `.gitignore` honoured (`rg` when installed, else `git grep`). Cross-language links (snake/camel/kebab/pascal spellings, command names, schema to generated type) come from a `refs.toml` at each repo root; copy `refs.example.toml` and see `guidelines/navigating-code.md`.

## Agent worktrees

```sh
python3 ~/.agent-workflows/bin/worktrees.py list          # agent/* worktrees: size, age, dirty, applied
python3 ~/.agent-workflows/bin/worktrees.py apply <path>  # its changes -> your checkout, uncommitted
python3 ~/.agent-workflows/bin/worktrees.py clean         # remove the applied ones + their branches
python3 ~/.agent-workflows/bin/worktrees.py discard <path>
python3 ~/.agent-workflows/bin/worktrees.py check-disk    # exit 1 below min_free_disk_gb (default 10)
```

`clean` only removes worktrees whose changes it verified are already in your checkout; everything else is listed for you to decide. In Claude Code, a session-start hook prints one line when leftovers exist (e.g. after a crash).

## Skills

A skill is a folder with a `SKILL.md` (frontmatter: `name`, `description`). Claude Code, Codex and opencode all read this format. **Treat every third-party skill, hook, MCP server and plugin as executable code, and review the source before enabling it** (see [dependencies-supply-chain](core/guidelines/dependencies-supply-chain.md)).

- **`ionic-capacitor`** (bundled, vendored, MIT): Ionic + Capacitor patterns, dormant until an Ionic project triggers it.
- **`code-guardrails`** (bundled): turns on size, complexity and cycle limits in any repo, measured with the project's own linters, today's offenders baselined so only new problems fail.
- **`db-query`** (bundled): query or script against a project's database without reading its secrets: reuse the project's own config loader, print the target, read-only by default, rows through the redactor. Step-by-step reference included for smaller models.
- **`/setup`** (Claude Code only): installs the curated stack skills and subagents, fetched fresh from source.
  - Defaults: `angular-developer`, `frontend-design`, `webapp-testing`, `modern-web-guidance`, `typescript-pro`, `nestjs-expert`, `caveman`, `graphify`. `modern-web-guidance` (Google Chrome, pinned) holds the web-platform guides, read offline; `chrome-extensions` from the same repo is opt-in. `caveman` is the terse-tone skill, on by default via `core/rules.md` when installed; turn it off with "stop caveman". `graphify` builds a queryable knowledge graph of a folder, used for orientation; `refs.py` (not the graph) answers "what does changing X touch".
  - Opt-in catalog (`/setup --list`): React, Vue, JS, Electron, Flutter, quality reviewers, and more.

```sh
/setup                                   # defaults
/setup --only react-expert,vue-expert    # pick your stack
/setup --all                             # everything
```

### MCP servers & plugins (install manually)

- **MCP:** **Context7** (version-specific library docs) · **Playwright** (`claude mcp add playwright npx @playwright/mcp@latest`) · **Figma**.
- **Claude Code plugins:** TypeScript LSP · Code Review (a built-in `/code-review` also ships).
- **Browse:** `github.com/anthropics/skills` · `github.com/hesreallyhim/awesome-claude-code` · `github.com/VoltAgent/awesome-agent-skills`.

## New-machine checklist

- [ ] `python deploy.py` (plus `--tool codex` / `--tool opencode` for the tools you use)
- [ ] Claude Code: `/setup` asks for your defaults (models, `max_parallel`, disk threshold) and writes `~/.agent-memory/settings.toml`; otherwise set the Lead model yourself (Codex: `~/.codex/config.toml`; opencode: `opencode.json`)
- [ ] Claude Code: `/setup` for stack skills; add MCP + plugins; add a permissions allowlist (`/fewer-permission-prompts`)
- [ ] Confirm git identity (`git config --global user.name/.email`) and SSH keys

## Editing

Edit files in `core/` (or `adapters/`, `profiles/`), run `python -m unittest discover tests` and `python core/bin/docs_check.py .` (README map gate), record the change as a fragment in `changes/<yyyy>/<mm>/`, then re-deploy. Keep `core/rules.md` lean: put deep, situational rules in `core/guidelines/` or `core/protocols/` and let the router point to them. Rules for working *on* this repo are in [`CLAUDE.md`](CLAUDE.md).

## License

[MIT](LICENSE). Use, copy and adapt freely; keep the copyright notice in copies. Vendored skills keep their own licenses (`core/skills/ionic-capacitor/UPSTREAM-LICENSE`).
