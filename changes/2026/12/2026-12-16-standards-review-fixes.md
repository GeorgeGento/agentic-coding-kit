---
packages: [core, deploy]
type: fix
---

# Deploy hardening, harness-neutral core, repo passes its own docs gate

- `deploy.py`:
  - `.deploy-backups/` keeps only the newest `deploy_backup_keep` deploy runs (settings.toml, default 5) and the
    oldest run, which holds what was there before the first deploy. `--dry-run` lists the same runs the real deploy
    removes. Two backed-up entries with the same name in one run no longer overwrite each other: the second is
    named `<name>~2.bak-<stamp>`.
  - Numeric `settings.toml` values (`max_parallel`, `auto_compact_window` 100000-1000000, `deploy_backup_keep`,
    `heavy_log_keep`, `min_free_disk_gb`, `cargo_prune_*`) are validated; a bad one stops the deploy with the file,
    key and value.
  - Warnings are counted (`Done with N warning(s)`); an unreadable `settings.toml`, a skipped queue hook or a
    skipped sandbox root lists the skipped steps and exits 2.
  - `--target` whose implied home is the filesystem root is rejected with a clear message (was an IndexError or a
    deploy into the root). README documents what `--target` does to the home folder and the Python-path caveat.
  - Malformed role frontmatter names the file and the line; Python < 3.11 gets a clear message instead of an
    import error. Removed `load_profile` (only tests used it).
- `core/` no longer names a tool: Claude Code spawn/worktree/hook/token-report lines moved to
  `adapters/<tool>/harness-notes.md`, rendered into each tool's instructions as **This harness**;
  `tests/test_core_neutral.py` keeps it that way. Always-loaded budget raised 26,000 -> 26,500 bytes for these lines.
- Docs: opening blocks for `core/guidelines/languages/README.md` and `core/memory-seed/README.md`, the latter linked
  from the root README; `docs_check.py .` added to the test command (CLAUDE.md, README); README layout rows for
  `changes/`, `docs/plans/`, `CLAUDE.md`, `LICENSE`, setup overlays and harness notes; `.output/` and `.team/` ignored;
  missing section added to the cargo-prune fragment.

## Changes to existing behaviour

- Old deploy backups are deleted: only the newest 5 runs and the oldest run stay. Raise `deploy_backup_keep` first if
  you rely on the ones in between.
- A deploy whose settings.json or config.toml could not be updated, or whose `settings.toml` is not valid TOML (profile
  defaults are used), now exits 2 instead of 0; scripts that run deploy will see it fail until the file is fixed.
- `tests/test_cargo_prune.py` no longer depends on today's date (it began failing on 2026-12-16: folder timestamps
  came from the real clock).
- A `settings.toml` value that used to be silently accepted or crash (`max_parallel = -1`, `"abc"`, an out-of-range
  `auto_compact_window`) now stops the deploy before anything is written.
- Rendered instructions gain a short **This harness** section; `hierarchy.md`, `lead.md` and the memory README use
  generic wording. Re-deploy every tool you use.
