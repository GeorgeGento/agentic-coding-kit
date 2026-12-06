# Rust

Read before writing or editing Rust code. Language-agnostic rules stay in [`coding-standards.md`](../coding-standards.md); packaging rules (features, workspaces) live in [`library-design.md`](../library-design.md).

- **One shared `CARGO_TARGET_DIR` per machine, outside every repo** (e.g. `<local app data>/cargo-target/shared`, set as a user env var so every tool picks it up). Every dependency compiles once. Parallel worktree agents use a second one (`.../cargo-target/worktrees`), because the OS locks the running dev app's executable and a worktree build into the same folder fails to link. **Never create a target folder per task, agent, or spike** (they each compile the whole dependency tree, 1.5–5 GB, and pile up), and never brief an agent to. Builds wait on Cargo's folder lock; that's expected. Cargo never removes old output itself: the heavy queue prunes it at most once a day before a cargo command (`cargo_prune.py`: incremental caches untouched 7 days, compiled crates untouched 30 days, then oldest first above 80 GB; settings `cargo_prune_*`). Run `cargo_prune.py --dry-run` to see what would go; never `cargo clean` a folder another agent may be building in.
- Apps and binaries commit `Cargo.lock`. A crate shipped as source inside another package (e.g. an npm package) doesn't: the consumer resolves its own lock.
- Keep the dev profile slim (reduced `debug` info) when build size or time hurts.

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
