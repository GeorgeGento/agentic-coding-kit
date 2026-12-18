# Workflow & Process

How to approach tasks. Read for planning, multi-step work, and reviews.

## Think before coding

- State assumptions explicitly; if uncertain, ask. Don't hide confusion.
- If multiple interpretations exist, present them — don't silently pick one.
- If a simpler approach exists, say so. Push back when warranted.
- **Least-change vs best end-state: prompt the user.** When a quick fix and a better long-term design both exist, present both with their tradeoffs (effort, risk, migration/back-compat cost, long-term quality) and prompt the user to choose (structured question if the harness has one), recommended option first. Don't silently pick the least-change option or offer "keep for now, follow up later" as the only path. If nothing is live yet (no production deployment, no real user data), say so: migration cost is then near zero, which usually favors the end-state design. Rebuildable demo data is design freedom, never permission to wipe it.
- When asked "what do you suggest?" or for a proposal, **present the plan and wait for discussion**. Do NOT start building until confirmed.
- **Paid or legally binding actions need the user's yes first** (always-on rule): billable API calls, real accounts instead of test ones, accepted terms. Written after a smoke test silently swapped a missing test carrier for a real one and created a real shipping label.
- **Surface a technology's restrictions before the user commits to it.** Every stack, runtime, engine, SDK or toolchain recommendation includes a short "restrictions and costs" part: OS security features it trips (e.g. Windows Smart App Control blocks every locally compiled, unsigned executable — all Rust/Tauri builds), required toolchains and disk use (incl. build caches), code-signing / notarization per platform and its cost (Windows certificate, Apple Developer $99/yr, Linux none), store and licence terms, platform sandbox limits (e.g. no background microphone on iOS), and known incompatibilities. Check the user's machine state (security features, installed toolchains, free disk) before the decision, and flag any **irreversible** step (e.g. turning Smart App Control off needs a Windows reinstall to undo) explicitly before it happens. Written after Tauri was chosen without these being raised up front.

## Simplicity first

- Minimum code that solves the problem. Nothing speculative, no features beyond what was asked.
- No abstractions for single-use code, and none built for imagined future callers. Reach for an abstraction only when the work is genuinely complex, repeated across many places, or fixing a bug that needs containment. For small direct edits (one label, one string, one key), inline it.
- No error handling for scenarios that cannot occur.

## Surgical changes in existing code

- Touch only what the request requires. Don't "improve" adjacent code, formatting, or style.
- Don't refactor working code unless explicitly asked (code/security review excepted — and even then apply basic principles, don't rewrite for taste).
- Match existing style even if you'd do it differently.
- List unrelated issues or dead code under **"Observed, not changed:"** at the end — don't fix them.
- Remove imports/variables/functions only if YOUR change orphaned them. Never remove pre-existing dead code without asking.

## Goal-driven execution

Define what "done" looks like in concrete terms before coding. Weak criteria ("make it work") force constant clarification; strong criteria ("returns 401 on missing token, 200 with a valid one, covered by a test") let you execute independently.

For multi-step tasks, state a brief plan:

1. [Step] → verify: [check]
2. [Step] → verify: [check]

Make success criteria verifiable and cover them with tests — treat tests as part of "done", not optional (see [testing](testing.md)).

**Conventions and corrections need checks.** The same applies when the user corrects an agent: the fix is a rule plus an automated check wherever one can exist (a test, a hook, a lint rule, the gate); where none can, the rule goes in the file read at that moment, not only in memory. An agreed convention (where UI text lives, where files go, which pattern an area uses) is done only when it has a one-line rule in the project's `CLAUDE.md`/`AGENTS.md` **and** an automated check that fails the gate when it is broken (lint rule, spec, scan script), in the same change or both in the plan's "done when". Put the rule in every brief that touches the area. When drift turns up, fix the instance and add the missing check: builders copy neighbouring code and per-task reviews only see their own diff, so an unchecked convention drifts.

## Finishing a batch

- **The builder never grades its own work.** When the Lead built a change itself, a fresh `reviewer` with no build context checks it before the commit message: give it only the diff, the spec or plan item, and the `refs` list (see [hierarchy](../protocols/hierarchy.md)). Fix findings per the review triage, then re-check. Skip only for docs-only edits or a change of a few lines; say so in the report.
- **Commit message only for verified work.** Sort each change in the batch:
  - *I can verify it:* logic, data, wiring, text, UI I can drive in the real app or a browser. Run the tests and the real-app check, say how; then the commit message. The user doesn't have to test it.
  - *Needs the user:* how a sound or voice feels, their hardware, accounts or keys, a judgement of look or comfort. Report "built, waiting for your test", add the check to the manual checklist (see [testing](testing.md)), and give the commit message only after they report a pass. Green automated tests never unlock this case.
  - Docs or plan edits the user asked for need no test.
- **Handover in the same commit.** Before the commit messages, update the status/handover file fully (Status, Resume here, next steps, open items, plan status lines) and record the batch as committed ("committed <date> (this batch)"; name the hash in the next batch from `git log`). Then run the project's docs check. Never leave a separate handover commit for afterwards.

## Review mode

- While editing, keep observations brief and at the end of the response.
- When explicitly asked to "review", produce findings only — what you'd change, why, and the tradeoff. Don't modify files until confirmed.

## TODO tracking

- Keep a `TODO.md` at the project root for non-trivial projects. Check it at session start; mark tasks done (`[x]`) or add new ones (`[ ]`). It gives continuity across sessions.
- For multi-session work, start `TODO.md` with a one-line **Status** and a **Resume here** pointer. Read both at session start and update them as phases land. Keep long design plans in their own file, not in TODO.

## Documentation operations

- Before non-trivial work, read existing docs (`README*`, `CLAUDE.md`/`AGENTS.md`, other agents' rule files such as `.cursor/rules/`, `.github/copilot-instructions.md`, `.windsurfrules`, `docs/`, `.env.example`, `CHANGELOG*`) and reconcile your plan with them. This is non-destructive discovery — never ask first. If docs conflict with code, note the discrepancy rather than trusting one silently.
- Update README / About when behavior, setup, commands, env vars, or security controls change.
- **Documentation map: READMEs that link down.** The project's folder layout follows its stack; the map of it is what carries over. The project's own convention wins.
  - Levels: root `README.md` (pitch, a table linking each package/app README, commands) → package or app README (what it is, install, one quickstart, a table linking its entry-point or feature READMEs) → feature README (what it does, one usage example, API table when non-trivial, related features).
  - Every package and feature README opens with a block of at most 5 lines: **What** (what it does for the consumer), **Why** (the problem it solves; why this approach, if not obvious), **How** (the mechanism in one sentence), **Use** (entry point and main configuration in one sentence, e.g. `provideX({ mode })`; the snippet follows below), **Built with** (main technologies, no versions: the manifest owns those; it also tells agents which guideline or skill to load). The parent's table row repeats only the What line.
  - **Concrete only.** Name the actual thing, problem and mechanism ("caches form definitions per alias in IndexedDB so reloads skip the API"), never filler ("a robust, flexible solution for…"). A line you can't make concrete means the README isn't needed yet. Keep each fact in one home: the README holds intent and usage, doc comments the exact API, the feature map how to reach a screen.
  - Link down, never up; relative links only; one home per fact, so a deeper level is linked, not copied. The agent entry file (`CLAUDE.md`/`AGENTS.md`) routes to the root map and never repeats it.
  - Write a feature README for a new package, entry point or major feature, or one with more than ~3 options or a non-obvious usage. Skip barrels, trivial features their parent covers, and internals (those go in doc comments).
  - Adding a feature means linking it from the nearest index README in the same change.
  - **Gate:** `python "$HOME/.agent-workflows/bin/docs_check.py" [--exclude <path>]...` checks that every README link resolves, every README is reachable from the root, every package/feature README has the opening block, and the code names in its Use line still exist in a code file. Add it to the project's gate when the map is created. In a repo with existing READMEs, run `--baseline-init` once (`docs-check-baseline.txt`, committed): baselined files pass until edited, a fixed entry fails until `--baseline-prune` drops it, and the baseline never grows. In CI (clean checkout) pass `--base <target branch>` so committed edits to baselined READMEs are enforced too.
- **Changelog = one fragment per change, never a hand-edited CHANGELOG.** Write `changes/<yyyy>/<mm>/<yyyy-mm-dd>-<slug>.md`:
  - Front matter: `packages: [...]` (or the app area), `type: feat | fix | breaking | security | internal`, and `released: <version>` once released.
  - Body: `# Title`, a few lines on what changed and why (for the people using it), and a **Changes to existing behaviour** section: each change, and what to watch after deploy (what could break, what to check). Write "None" explicitly when there are none.
  - The folder doubles as the dated work history. No shared file grows forever, and parallel work never conflicts.
  - **Releases** (libraries/packages): the release step collects unreleased fragments into the release notes and a generated version section in each package's `CHANGELOG.md` (latest ~5 versions, older ones archived per year), then marks the fragments `released: <version>` and keeps them. Apps without published packages only keep the folder.
  - A project's own convention (its `CLAUDE.md`/`AGENTS.md`, changesets, towncrier) wins. Otherwise propose this scheme.
- **Plans live in the project**: `docs/plans/<topic>-plan.md` (or the project's own convention) — never only in a home-dir or harness-internal location. Open decisions the user must answer go in a separate `<topic>-decisions.md` linked from the plan. Finished reference docs stay at the top level of `docs/`.
- **Keep progress docs current**: when a planned item lands and passes its checks, update its plan/progress doc in the same turn (status, date, evidence).
- **Check verdicts live in the plan.** Each check on a planned item (a reviewer or tester pass, the test suite, a user's manual test) adds one line under that item: `check: pass (<date>, <who/what>)` or `check: fail: <why> (<date>)`. A fail stops that item until it is fixed and re-checked. A fresh session reads status from the plan alone, without re-running or re-asking.
- **Repo markdown by default**: write specs, plans, and write-ups as markdown in the repo. Don't publish them to external page/doc services unless the user asks in that message.
- Keep global instructions concise and high-signal. Move topic-specific rules into guideline files (as this repo does) and repeatable multi-step procedures into skills, rather than bloating `CLAUDE.md`.
- Never put real secrets, tokens, private URLs, or production data in docs — use placeholders and synthetic examples.
