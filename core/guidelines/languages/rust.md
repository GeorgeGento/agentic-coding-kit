# Rust

Read before writing or editing Rust code. Language-agnostic rules stay in [`coding-standards.md`](../coding-standards.md); packaging rules (features, workspaces) live in [`library-design.md`](../library-design.md).

- **One shared `CARGO_TARGET_DIR` per machine, outside every repo** (e.g. `<local app data>/cargo-target/shared`, set as a user env var so every tool picks it up). Every dependency compiles once. Parallel worktree agents use a second one (`.../cargo-target/worktrees`), because the OS locks the running dev app's executable and a worktree build into the same folder fails to link. **Never create a target folder per task, agent, or spike** (they each compile the whole dependency tree, 1.5–5 GB, and pile up), and never brief an agent to. Builds wait on Cargo's folder lock; that's expected. Cargo never removes old output itself: the heavy queue prunes it at most once a day before a cargo command (`cargo_prune.py`: incremental caches untouched 7 days, compiled crates untouched 30 days, then oldest first above 80 GB; settings `cargo_prune_*`). Run `cargo_prune.py --dry-run` to see what would go; never `cargo clean` a folder another agent may be building in.
- Apps and binaries commit `Cargo.lock`. A crate shipped as source inside another package (e.g. an npm package) doesn't: the consumer resolves its own lock.
- Keep the dev profile slim (reduced `debug` info) when build size or time hurts.

## Layout: split by kind, tests out of the source file

A file grows by accretion: types, validation, a manager `impl`, an I/O pump and 80 tests end up in one 6,000-line file that every agent must read whole. Defaults (a project's own numbers win):
- **One kind per file.** When a module holds several kinds (wire types, validation, the stateful manager, I/O, helpers), turn it into a folder module with one file each: `mcp/{types,validate,manager,io}.rs`, the parent only declaring and re-exporting. Budget: about 400 lines of production code per file, 800 at most. A single `impl` block over about 300 lines splits too: the same type may have `impl` blocks in several files of its module, one per concern.
- **One module style per repo:** `foo.rs` + `foo/` or `foo/mod.rs`. Match the existing majority; don't add the other one.
- **`lib.rs` / `main.rs` only wire things up:** module declarations, re-exports, crate docs, the entry point. No logic, no tests.
- **Unit tests leave the source file** once they pass about 100 lines: `#[cfg(test)] mod tests;` in `foo.rs` (or `foo/mod.rs`), body in `foo/tests.rs`; a large suite becomes `foo/tests/` with one file per behaviour (`foo/tests/{parse,limits,errors}.rs`). They stay child modules, so private items remain testable. No flat siblings named `foo_tests.rs` / `tests_foo.rs` next to the code.
- **Integration tests** (public API only) go in the crate's `tests/`, one file per feature; shared helpers in `tests/common/mod.rs`, not `tests/common.rs` (which Cargo builds as a test of its own). Test files have the same size budget: split by behaviour, not by `part2`.
- **Widen visibility only when a second user appears.** Types and enums are as reusable as in TS; the question is how far to open them. A type starts private in the module that uses it; a second module of the crate needs it -> `pub(crate)`, moved to the parent module's `types.rs`; another crate needs it -> `pub`, re-exported from `lib.rs`; two or more crates share it -> a shared crate. Split modules talk through `pub(super)`, never a blanket `pub`.
- **No test-only code in production files.** No `#[cfg(test)] pub fn` helpers between production items: put them in the tests module, or in a `test_support` module behind `#[cfg(any(test, feature = "test-support"))]` when other crates' tests need them.
- **Guard it:** a file-size check in the gate with a baseline of today's offenders that only shrinks, so new files can't regress while the old ones get split.

## Workspace manifests

- **Every shared dependency is declared once** in the root `[workspace.dependencies]`; members write `dep = { workspace = true, features = [...] }`, adding only the features they need. Shared metadata (`edition`, `rust-version`, `license`) lives in `[workspace.package]`. Hand-copied versions in each member drift: two majors of the same hash or encoding crate get linked side by side.
- **Duplicates are a review item:** `cargo tree -d` (or `cargo deny check bans` with `multiple-versions = "warn"`) after a dependency change. A new duplicate that our own manifests cause gets fixed in the same change; one forced by a third party gets a one-line note.
- **Every member opts in to `[lints] workspace = true`;** `[workspace.lints]` is not inherited without it.
- Each crate enables only the dependency features it uses (`default-features = false`, then add), so a build pulls in only what is needed.

## Errors, panics, output

- **Library crates return a typed error** (an enum per crate, `thiserror` style) with stable variants. No `Result<_, String>` and no `Box<dyn Error>` in a public API; binaries may wrap errors loosely at the very top.
- **No `unwrap()` / `expect()` on a production path.** Propagate with `?`. `expect("<why this cannot fail>")` only for a true invariant. A poisoned lock is handled one way per crate (recover with `PoisonError::into_inner`, or map it to the crate's error), never `lock().unwrap()` scattered around. Enforce with clippy `unwrap_used` / `expect_used` plus `allow-unwrap-in-tests` / `allow-expect-in-tests` in `clippy.toml`.
- **No `println!` / `eprintln!` / `dbg!` in library code:** use the project's logger (`tracing` or `log`). Enforce with clippy `print_stdout`, `print_stderr`, `dbg_macro`. A child process whose stdout is a protocol is the exception, documented at the call.
- **`unsafe` stays in thin FFI/OS modules,** every block with a `// SAFETY:` comment (clippy `undocumented_unsafe_blocks`).

## Efficient by default

- **Borrow, don't clone.** Parameters take `&str`, `&[T]`, `&Path` (or `impl AsRef<..>`), not `&String` / `&Vec<T>` / owned values the function only reads. A `.clone()` added to quiet the borrow checker is a smell: restructure the borrow first. Share with `Arc` and write `Arc::clone(&x)` so a cheap clone reads differently from a deep one. `Cow` when a function usually returns its input unchanged.
- **Allocate once:** `Vec::with_capacity` / `String::with_capacity` when the size is known; iterate instead of `collect()`-then-loop; build strings with `write!` into one buffer, not `format!` in a loop; reuse buffers across iterations (`clear()`, `clone_from`).
- **Typed data at the boundary:** deserialize into structs (`#[derive(Deserialize)]`) where the data enters; walking `serde_json::Value` by string keys is for genuinely free-form payloads only.
- **Parse protocols you don't own tolerantly, decide security fail-closed.** For a CLI's JSON lines or a third-party API: typed structs with a `#[serde(other)]` catch-all variant and `#[serde(default)]` on optional fields, so a newer version's extra kinds and fields don't break the parse. A flag that grants or reports success counts only when explicit (`is_error: false`, never a missing field).
- **No silent numeric casts:** `as` truncates and wraps without a word. Use `From` / `TryFrom` (`u64::from(x)`, `usize::try_from(x)?`); keep `as` for proven-safe float or FFI conversions (clippy `cast_possible_truncation`, `cast_sign_loss`).
- **Never block the async runtime:** no `std::thread::sleep`, blocking file or process I/O, or heavy CPU work inside `async fn`. Use the runtime's sleep and fs, or `spawn_blocking`. A `std::sync::Mutex` is fine for short sections; never hold any guard across `.await` (clippy `await_holding_lock`).
- **Statics:** `std::sync::LazyLock` / `OnceLock`, not `lazy_static` / `once_cell`. Compile a regex or table once, never per call.
- **Shipped binaries** get a tuned `[profile.release]` (`lto = "thin"`, `codegen-units = 1`; `strip` / `opt-level` as the product needs), measured, not assumed. Optimize a hot path only with a benchmark (`criterion`) or profile showing it matters.

## Test fixtures with temp dirs

Fixtures that own a temp dir **and** something holding files in it (a SQLite store, a log, an engine) leak silently on Windows, which refuses to delete open files (and `let _ = remove_dir_all(..)` hides the failure). Check:
- **Fields drop in declaration order:** the guard that removes the folder is the **last** field, after every store.
- **`impl Drop for Fixture` runs before any field drops:** removing the folder there runs while the stores are still open. Use a small `RemoveOnDrop(PathBuf)` guard as the last field instead.
- **Background tasks keep stores open:** a job spawned with an `Arc` clone (a trim loop, a wake timer) never ends under a fake clock. The fixture's `Drop` closes what it created first (track `Weak` handles).
- **`Arc` cycles keep stores open:** a hook or closure that captures an `Arc` of the object holding it. Break it at the end of the test (`*hook = None`).
- Locals are fine: they drop in **reverse** order, so `let env = ...; let store = env.store();` closes the store first.

Then run the suite and count temp leftovers (testing guideline: tests leave no trace).

## Platforms: declared, then enforced

Each project states its target systems in its own instructions file (e.g. "Windows, Linux, macOS, Android; desktop-only UI exempt on Android"). When none is stated, ask before writing OS-specific code. For a multi-OS project:
- **Logic lives in platform-free crates:** no paths, shells, OS APIs or child processes in shared logic.
- **What differs per OS sits behind one trait or one `cfg` branch per target.** Each branch has a real implementation or returns a clear "unsupported on this system" error with a stable code. Never a Windows-only (or any single-OS) call in shared code, and never a silent no-op stub.
- **A compile check for every declared target runs in the gate** (`cargo check --target <triple>` per crate, e.g. Linux, macOS, Android). A new crate is added to that check in the same change; its list of exceptions (crates blocked by C dependencies) only shrinks.
- **Report honestly:** name the OS branches that compiled but could not be run on this machine.

Not every crate must run everywhere: an OS-specific crate (a Windows sandbox launcher, a Job-object helper) is fine when the project declares it, sits behind the port, and the other targets get the "unsupported" branch.
