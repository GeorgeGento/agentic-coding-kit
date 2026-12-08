---
packages: [core]
type: feat
---

# Rust: split by kind, tests out of source files, workspace deps, efficient defaults

- `core/guidelines/languages/rust.md`, new sections:
  - **Layout:** one kind per file (folder module per concern), ~400/800-line file budget, `impl` blocks over ~300 lines split,
    one module style per repo, thin `lib.rs`, unit tests in `foo/tests.rs` or `foo/tests/` (no `foo_tests.rs` siblings),
    integration helpers in `tests/common/mod.rs`, no `#[cfg(test)] pub fn` in production files, file-size gate with a shrinking baseline,
    visibility widened one step per new user (private -> `pub(crate)` in `types.rs` -> `pub` re-export -> shared crate).
  - **Workspace manifests:** shared versions in `[workspace.dependencies]` / `[workspace.package]`, `cargo tree -d` as a review item,
    `[lints] workspace = true` on every member, minimal features.
  - **Errors, panics, output:** typed errors per library crate, no `unwrap`/`expect` on production paths (clippy-enforced,
    allowed in tests), one lock-poisoning policy, logger instead of `println!`, documented `unsafe`.
  - **Efficient by default:** borrow over clone, allocate once, typed deserialization over `serde_json::Value`, `From`/`TryFrom`
    over `as`, tolerant parsing of protocols we don't own (`#[serde(other)]`, `#[serde(default)]`) with fail-closed success flags, no blocking in async, `LazyLock`/`OnceLock`, tuned and measured release profile.

## Changes to existing behaviour

- New Rust code follows the layout and lint rules; agents touching an oversized file or inline test module may propose splitting it.
