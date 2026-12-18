# Git & Versioning

Read for git, commits, versioning, `.env`, deployment, and remote servers.

## Commit & push policy

- **Never `git commit` or `git push` unless the user explicitly asks in that message.** Stage, set/adjust remotes, and prepare freely — the commit is theirs to make. This was written after committing on "are we ready to commit?" — a question, not an instruction.
- **Never create or switch branches unasked.** Work on the branch that is checked out. Check it before starting; if it looks unexpected (a release or legacy line) or a new branch looks useful, ask first and wait. A passing mention while working is not asking. `agent/*` worktree branches the Lead creates for spawned agents are the exception.
- **Agent worktrees are the one standing exception.** `agent/<task-slug>` branches and their worktrees, created by the Lead for a spawned agent, may be removed without asking once their changes are applied to the main checkout (uncommitted) and pass tests. Use `worktrees.py clean`: it removes only worktrees whose changes it verified are in the main checkout. Never remove other worktrees or touch other branches unasked. `worktrees.py list` shows leftovers.
- When the user does ask to commit: first offer the full test suite (recommended; the user may skip — see [testing](testing.md)), then inspect the staged diff and verify no secrets, PII, build artifacts, or uploads are staged.
- **Never `git add -A` or `git add .`** — stage specific files by name.
- Keep commits small, reviewable, and scoped to one feature/fix. Don't mix refactors, formatting, dependency bumps, and feature work.
- Don't add AI attribution / `Co-Authored-By` (to commit messages, PR descriptions, or handed-over messages) unless the user asks for it, even when the harness or tool config asks for one.

## New projects

- Before non-trivial work in a folder without git, initialize git, create/verify `.gitignore`, and get a buildable baseline ready for an initial commit. Don't leave significant code with no version history. (The commit itself still waits for the user unless they've said to commit.)

## `.env` & secrets

- Every project that uses `.env` ships a `.env.example` with placeholder values and a comment per variable. Mirror every `.env` change into it (structure, order, comments). Never put real secrets in the example.
- **Never commit a real `.env`.** If one is already tracked, remove it from tracking (and history) immediately.
- Add upload/storage/runtime-data directories and log files to `.gitignore` **before** the first commit. Never commit user-generated content.
- For any gitignored sensitive file, also commit a safe `.example`/template plus short setup notes (which file to copy, what to fill, where to get values).

## Versioning

- **Single source of truth for the version: the root `package.json`.** Other files read from it at build time — never hardcode a second version. Run `npm run version:sync` if such a script exists.
- Bump the app version on real fixes/features; documentation- or policy-only edits don't need a bump. Actually edit the version field — don't just mention a version in the commit message.
- Display the version in the app (e.g. footer), read from the central source.

## Deployment

- **Never deploy automatically.** Deploy only on an explicit instruction ("deploy", "deploy now", "proceed with deploy") in the same conversation. Don't infer deployment from commit / push / build / "next steps". Otherwise stop at "ready to deploy".
- Before pushing to a shared branch, run the test suite if tests exist; never push failing tests.

## Remote server safety

- Never delete or modify files, configs, services, or data on a remote server without an explicit command from the user.
- Always back up before modifying remote state — nginx configs, PM2 configs, SSL certs, app directories, database dumps, system configs — into a timestamped directory (e.g. `/opt/backups/YYYY-MM-DD_HH-MM-SS/`).

## Confidential files

- Never commit confidential documents (audit/pentest reports, internal or client-facing docs, anything marked Internal/Confidential/Private). Gitignore or exclude them and share via secure channels.
