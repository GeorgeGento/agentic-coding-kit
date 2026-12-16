---
packages: [core]
type: feat
---

# Old Cargo build output is pruned automatically

- New `core/bin/cargo_prune.py` (stdlib, every OS, any Cargo project): deletes incremental caches untouched for
  `--incremental-days` (7) and compiled crates (their `deps` files, `.fingerprint` and `build` folders, grouped by
  hash) untouched for `--artifact-days` (30), then the oldest until each target folder is under `--max-gb` (80, 0 = no
  cap). `--dry-run` shows what would go. A profile whose `.cargo-lock` is held by a running build is skipped.
- `heavy.py` starts `cargo_prune.py --auto` in the background before a cargo command; it runs at most once a day and
  logs to `~/.agent-workflows/heavy/cargo-prune.log`.
- Settings `cargo_prune`, `cargo_prune_targets`, `cargo_prune_incremental_days`, `cargo_prune_artifact_days`,
  `cargo_prune_max_gb` (seed file, README); `rust.md` points to it instead of an occasional `cargo clean`.

## Changes to existing behaviour

- A `cargo` command run through the heavy queue may start a background prune (at most once a day) that deletes old
  incremental caches and compiled crates from the target folder; the next build recompiles what was removed. Check
  `~/.agent-workflows/heavy/cargo-prune.log` after the first runs, and set `cargo_prune = false` to turn it off.
