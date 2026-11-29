---
packages: [core, adapters/claude-code]
type: feat
---

# modern-web-guidance skill (pinned, offline) and native-dialog modal rules

- `/setup` catalog: `modern-web-guidance` (default) and `chrome-extensions` (opt-in) from
  GoogleChrome/modern-web-guidance, pinned to v1.0.0 (`4dd9683`, 2026-11-10).
- `install_skills.py`: catalog entries can pin a commit (`ref`, fetched by sha) and ship an overlay
  (`overlays/<name>.md` replaces the upstream `SKILL.md`, kept as `UPSTREAM-SKILL.md`).
- `overlays/modern-web-guidance.md`: reads the bundled `guides/` instead of running `npx …@latest`, no forced
  "MANDATORY" trigger or answer section, Angular adaptation notes.
- `core/guidelines/ux-ui-seo.md`: modal rules now use native `<dialog>` + `showModal()`, `closedby="any"` with
  fallback, `overscroll-behavior` scroll containment, `popover` for non-blocking overlays.
- `core/guidelines/angular-frontend.md`: new "Web platform features" section (Baseline Widely available default,
  `[attr.*]` bindings, `viewChild()` for `showModal()`, global `@starting-style`).
- `tests/test_install_skills.py`: overlay, pinned fetch, catalog and offline checks (no network).

## Changes to existing behaviour

- Modal guidance flipped: `fixed inset-0` + z-index, `stopPropagation` on the panel and `overflow: hidden` body
  lock are now wrong. Existing app modals are not touched; they get flagged on the next review of that code.
- Sparse-checkout paths for single-file agents are passed with forward slashes on Windows.
- Bump the pin by hand: v1.0.2 is past the 14-day cooldown on 2026-12-07.
