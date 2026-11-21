---
packages: [core]
type: feat
---

# `code-guardrails` skill + `guardrails.py`: size, complexity and cycle limits with a ratcheting baseline

- `core/skills/code-guardrails/SKILL.md`: detect stacks, measure with the project's own linters, propose thresholds
  (`max(default, p95)`, capped), show the config diff and wait for approval, baseline with each tool's native
  mechanism (ESLint bulk suppressions, detekt `baseline.xml`, ruff noqa / per-file-ignores, clippy allow or a loose
  threshold), wire into the gate, `report` to show the shrinking baseline. Cycles: `import/no-cycle` needs a
  user-approved dev dependency; Rust and Python are documented as having no stock cycle lint.
- `core/bin/guardrails.py` (deployed to `~/.agent-workflows/bin/` via `BIN_SCRIPTS`): `detect`, `measure`, `report`.
  Stdlib only and read-only; runs ESLint, clippy (temporary `clippy.toml` through `CLIPPY_CONF_DIR`) and ruff through
  the project's own launchers with timeouts, and parses their output defensively ("could not measure", never a crash).
  Defaults: function lines 60 (ceiling 150), complexity 15 (30), statements 50 (100), file lines 400 (1000).
- `measure` reports source and test files as two distributions (test globs default to spec/test/`__tests__`/`test(s)`/
  `e2e`, replaced with `--tests GLOB`), since `describe`/`it` callbacks inflate function sizes; the skill proposes no
  function limit or a looser one for tests, and keeps a looser file-length limit.
- Test globs also cover test support (`testing/`, `__mocks__/`, `mocks/`, `fixtures/`, `__fixtures__/`, `*.spec-util.*`,
  `*.test-util.*`, `*.stories.*`) and Rust/Go/Python test files (`tests.rs`, `*_tests.rs`, `*_test.go`, `test_*.py`,
  `conftest.py`). Rust code at or after a file's first `#[cfg(test)]` line counts as tests, for clippy findings and for
  file length (limit: a `#[cfg(test)]` item mid-file misclassifies what follows).
- `measure --top N` lists the worst offenders per row as `path:line value` (10 in text, all in `--json`); the skill shows
  them with the threshold proposal.
- Kotlin (detekt) and Go (golangci-lint) are documented as manual stacks.
- `tests/test_guardrails.py`: parsers on embedded ESLint, ruff and clippy samples, percentile and proposal maths,
  stack detection in temp dirs; no real linter runs.
- README and `testing.md` mention the skill.

- First real use (two repos, 2026-11-22) changed the skill and helper: ESLint now measures file length too (`max-lines`,
  like the gate); clippy measures with `--all-targets`; `#[cfg(test)]` regions start at an inline `mod name {` (a cfg on a
  fn or `mod name;` no longer turns the rest of the file into tests); new `baseline-rust [--apply] [--clippy-args ...]`
  writes per-function `#[expect(..., reason = "guardrails baseline <date>")]` (`allow` before Rust 1.81) in rustfmt's
  format, `#[allow]` on test modules and inner `#![allow]` in test files, lists generated files and normalises paths;
  `report` counts `expect` and `allow` and test-module allows apart.
- SKILL.md gained: the 14-day release-age check before a cycle plugin, `--suppress-rule` (not `--suppress-all`), baselining
  with the project's own lint command, generated-file excludes, explicit extensions in ESLint test globs, ESLint scope
  versus `eslint .`, feature-set coverage of clippy, and the "prove the gate bites" check.
- `tests/test_guardrails_baseline.py`: cfg(test) detection, attribute formatting, plan/apply (CRLF, multi-line headers,
  generated files), report counts.

## Changes to existing behaviour

None; new skill and script only. `deploy.py` gains `guardrails.py` in `BIN_SCRIPTS`.
