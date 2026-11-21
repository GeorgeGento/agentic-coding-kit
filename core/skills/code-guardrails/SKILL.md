---
name: code-guardrails
description: >
  Turn on sensible code-size, complexity and import-cycle limits in any repo without the gate going red
  on day one: measure with the project's own linters, propose thresholds, baseline today's offenders with
  each tool's native mechanism, so only NEW problems fail and the baseline only shrinks. Use when the user
  asks for guardrails, function or file size limits, complexity limits, cycle checks, a lint baseline, or
  to see how much baselined debt remains.
---

# Code guardrails

Helper: `python ~/.agent-workflows/bin/guardrails.py` (stdlib only). `detect`, `measure` and `report` are
**read-only**; only `baseline-rust --apply` edits source (step 5).
Commands: `detect [repo]`, `measure [repo] [--lang L ...] [--json]`, `report [repo]`,
`baseline-rust [repo] [--date D] [--clippy-args "ARGS"]... [--apply]`.
Every edit below happens only after the user approves the exact diff. A rewrite of config files is per case:
show the diff, wait, then apply. Never install anything silently.

## Steps

1. **Detect.** `guardrails.py detect`. It lists each stack (ESLint for TS/JS, clippy for Rust, ruff for Python;
   detekt for Kotlin and golangci-lint for Go are manual: see "Manual stacks"), the linter, whether it is
   configured and whether it is installed. Other stacks: say they are not covered.
2. **Measure first, with the project's own tools.** `guardrails.py measure` (add `--json` to read exact numbers).
   Each linter rule runs at threshold 1 so every function reports its real size, then the sizes become a
   distribution (p50, p90, p95, max, count above candidate thresholds). A tool that is missing, times out or
   prints an unknown format shows "could not measure"; skip it and say so. No dependency is added to measure.
   - ESLint: `max-lines-per-function`, `complexity` and `max-lines` (file length, blank lines and comments
     skipped like the gate will) via `--rule`, `--no-inline-config`. It runs `eslint .`: a repo whose lint
     script lints only some globs (or whose config matches fewer files) is measured on a different file set than
     the gate sees. Compare with the lint script's globs before trusting the counts.
   - clippy: `too_many_lines` and `cognitive_complexity` via a temporary `clippy.toml` in a temp dir
     (`CLIPPY_CONF_DIR`), so the repo is untouched (cargo's normal `target/` output still appears). It runs
     `--workspace --all-targets` (without `--all-targets` the `#[cfg(test)]` code is never compiled and the
     `[tests]` rows stay empty). Feature-gated code is only seen with the default features.
   - ruff: `C901` (complexity) and `PLR0915` (statements, not lines) via `--config` overrides.
   - File length: counted directly, per language.
   - **Source and test files are two distributions** (`[source]` and `[tests]` rows). Test callbacks
     (`describe`/`it`) count as functions and inflate the numbers. Default test globs: `**/*.spec.*`,
     `**/*.test.*`, `**/*-spec.*`, `**/__tests__/**`, `**/test/**`, `**/tests/**`, `**/e2e/**`, test support
     (`**/testing/**`, `**/__mocks__/**`, `**/mocks/**`, `**/fixtures/**`, `**/__fixtures__/**`,
     `**/*.spec-util.*`, `**/*.test-util.*`, `**/*.stories.*`), and Rust, Go and Python test files
     (`**/tests.rs`, `**/*_tests.rs`, `**/*_test.rs`, `**/*_test.go`, `**/test_*.py`, `**/*_test.py`,
     `**/conftest.py`). Replace them with `--tests GLOB` (repeatable).
   - **Rust inline tests:** code at or after a file's first `#[cfg(test)] mod name {` line counts as tests
     (clippy findings by line; file length is split into the part before it and the rest), as do `tests/`
     folders. A `#[cfg(test)]` on a fn, `use`, impl or `mod name;` declaration does not start the region.
     Limit: it assumes the test module closes the file (clippy's `items_after_test_module` flags code after it).
   - **ESLint test globs must name extensions** (`**/*.spec.{ts,js}`, not `**/*.spec.*`) when you put them in a
     flat-config `files`: a pattern ending in `.*` makes ESLint lint every matching file type
     (`tsconfig.spec.json` failed to parse). If the config only lints some folders, a test override must AND
     the test glob with those folders (nested arrays in `files`), or it pulls unparsed files into the lint.
   - `--top N` lists the N worst offenders per row as `path:line value` (default 10 in text, all in `--json`).
   - Measure **before** a baseline exists: already-baselined offenders are hidden from the numbers.
3. **Propose thresholds.** Rule: `max(default, p95 rounded up)`, never above the ceiling.

   | Rule | Default | Ceiling | Tools |
   | --- | --- | --- | --- |
   | Function length (lines) | 60 | 150 | ESLint `max-lines-per-function` (skip blank lines, comments), clippy `too-many-lines-threshold` |
   | Complexity | 15 | 30 | ESLint `complexity`, clippy `cognitive-complexity-threshold`, ruff `lint.mccabe.max-complexity` |
   | Statements per function | 50 | 100 | ruff `lint.pylint.max-statements` (PLR0915) |
   | File length (lines) | 400 | 1000 | ESLint `max-lines`; Rust and Python have no stock rule: measure only, or a CI line count |

   The helper prints `proposed` and how many offenders it would baseline. Propose the table above from the
   `[source]` rows only. For tests propose one of, and explain the choice:
   - **No function-length or complexity limit for tests** (recommended when the `[tests]` p95 is far above
     the source limit): in ESLint, a flat-config override for the test globs that sets
     `max-lines-per-function` and `complexity` to `off`. A `describe` block wraps a whole suite, so its
     length says little about quality.
   - **A looser limit**: `max-lines-per-function` with `max` at about the `[tests]` p95 (ESLint cannot skip
     `describe`/`it` callbacks by name, so a looser number is the only per-callback option), and complexity
     at the source value.
   - **Keep file length (`max-lines`) for tests too**, with a looser ceiling than source (default 800 for
     tests, never above 1500), because a huge spec file is still hard to read.
   Show the user the numbers, the **top offenders** of each row (`--top`) so they can judge a limit, and the
   **exact config diff per tool**; wait for approval before writing.
4. **Cycles.**
   - **TS/JS:** `import-x/no-cycle` needs `eslint-plugin-import-x` (or `eslint-plugin-import`). Adding a dev
     dependency needs the user's OK, after checking the package (maintainers, weekly downloads, last release,
     per the dependency guideline). Never install it silently. **Check the release age of the exact version
     first** (`npm view <pkg> time --json`, the guideline's cooldown): an approved version that is too new
     blocks the install, so report "wait until <date>" and do not pick another version. The rest of the
     guardrails do not depend on it. Once installed: measure the lint time with and without the rule; when it
     adds a minute or more, enable it only in the full gate. List every cycle found; fix the trivial ones
     (`import type`, importing the defining file instead of a barrel that loops back), baseline the rest.
   - **Rust:** crate cycles are impossible in cargo. Module cycles inside a crate are legal and not flagged by
     default; say so, there is no stock lint.
   - **Python:** ruff has no cycle rule. `import-linter` is an optional dev dependency, user-approved.
5. **Baseline today's offenders with the tool's native mechanism**, only after approval:
   - **ESLint:** bulk suppressions (`eslint ... --suppress-rule max-lines-per-function --suppress-rule
     complexity --suppress-rule max-lines`, writes `eslint-suppressions.json`), needs ESLint >= 9.24. Name the
     guarded rules with `--suppress-rule` rather than `--suppress-all`, so an unrelated lint failure is never
     baselined silently. Run it with **the project's own lint command** (its globs), not `eslint .`; a different
     file set leaves suppressions unused or violations unsuppressed. Set the rules to `error` (warnings are
     not suppressed). Exclude generator output (`**/*.generated.*`, `**/generated/**`) in the rule block
     instead of baselining it. Check `npx eslint --version`; if older, propose an upgrade or fall back to a
     looser threshold tightened later. Commit the suppressions file. Run `eslint --prune-suppressions` as
     offenders get fixed so the baseline shrinks (ESLint also fails on a suppression that is no longer
     needed).
   - **detekt:** `baseline.xml` (gradle task `detektBaseline`).
   - **ruff:** per-file `noqa` is not a baseline. Either `ruff check --add-noqa` (user's OK, noisy diff,
     lines the reviewer must read) or a generated `per-file-ignores` list for the guarded codes. Say the
     trade-off.
   - **clippy:** no native baseline. Offer (a) generated per-item attributes, reviewable and greppable, but
     they edit source; or (b) leave the threshold loose (the proposed value) and tighten it later. Recommend
     (b) for a few offenders, (a) when the user wants a hard ratchet. For (a) first put the lints and
     thresholds in place (`[workspace.lints.clippy]` with `too_many_lines`/`cognitive_complexity` = `warn`,
     `[lints] workspace = true` in every member crate, `too-many-lines-threshold` and
     `cognitive-complexity-threshold` in `clippy.toml`; check a crate's own `[lints]` table, which cannot also
     inherit the workspace one), then run `guardrails.py baseline-rust` (dry run, shows the list), and with the
     user's OK `--apply`. Pass one `--clippy-args "..."` per feature set (`--workspace --all-targets`, plus
     `--all-features` and the CI feature sets: code behind a feature or another OS is only seen when built).
     - Source functions get `#[expect(clippy::too_many_lines, reason = "guardrails baseline <date>")]` on
       toolchains >= 1.81 (`allow` before): an unfulfilled `expect` fails under `-D warnings`, so a fixed
       function forces its line out and the baseline only shrinks. Only the lints that fire are named.
     - Test code gets no limit: findings in a test file get an inner `#![allow]` at its top, findings in an
       inline `#[cfg(test)] mod` an `#[allow]` on that module (`reason = "guardrails tests"`; a new module
       with a long test needs its own). The attributes are written the way rustfmt formats them.
     - Generated files are listed, not edited: fix the generator. Re-run until the dry run is empty, then run
       `cargo fmt --check`.
6. **Wire into the gate.** The project's lint script or CI already runs these linters: check the new rules and
   the baseline file are what it uses (config discovered, no `--no-config`/`--isolated`, suppression file not
   ignored). Rust: check which clippy commands the gate or CI runs (feature sets, `--all-targets`, `-D warnings`)
   and run each one; a local gate that has no clippy leaves the Rust limits to CI. Then add one line to the agent rules file (CLAUDE.md or AGENTS.md) under a "Code guardrails"
   heading, for example: *Size, complexity and cycle limits are enforced by the linter. The baseline only
   shrinks; new code must meet the limits; never add to the baseline to get green.*
7. **Re-run mode.** `guardrails.py report` shows the baseline left per rule (ESLint suppression counts, ruff
   `noqa` counts, clippy `expect`/`allow` counts, test-module allows apart) and any new violations from the
   project's configured rules (clippy: `--workspace --all-targets` default features). Use it to
   show progress and to confirm nothing new slipped in.

## Manual stacks

- **Kotlin (detekt):** rules `LongMethod`, `CyclomaticComplexMethod`, `LargeClass`; baseline with
  `detektBaseline`. Measure by running detekt with a temporary config at a threshold of 1.
- **Go (golangci-lint):** linters `funlen`, `gocyclo` (or `gocognit`); baseline with `--new-from-rev=<rev>` so
  only code changed since the revision is checked.
- Anything else: tell the user it is not covered, and ask which tool they use.

## Don't

- After the baseline, prove the gate bites: add a scratch function over the limit in each language, confirm
  the lint fails, remove it; for Rust also check that an `expect` on a short function fails.
- Don't write config before the user approves the diff. Don't raise a threshold or grow the baseline to make a
  gate green. Don't run the helper's measure as a gate: it uses threshold 1 on purpose.
