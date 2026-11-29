# Plan: bring in modern-web-guidance

Status: done 2026-11-29. Router row dropped (the always-loaded budget had 25 bytes left); `angular-frontend.md` points to the skill instead. The overlay keeps one `npx` mention (the "never run it" cross-link note).

Source: https://github.com/GoogleChrome/modern-web-guidance (Apache-2.0, Chrome/Edge/Firefox/MDN teams).

Goal: agents get the upstream web-platform guides for frontend work, offline and pinned, and our own rules stop contradicting them.

## Decisions

- Install the skill through the setup catalog, **pinned** to v1.0.0 (`4dd968349e54ca45a05dd5c818fb035c9054b022`, 2026-11-10). v1.0.1/v1.0.2 are under the 14-day cooldown. Bump the pin later by hand.
- Replace the upstream `SKILL.md` with our offline version (no `npx`, no "MANDATORY", no forced "### Modern Web Guidance" answer section). Upstream file kept beside it as `UPSTREAM-SKILL.md`. Guides stay untouched; their `npx … retrieve "<id>"` cross-links are resolved by the skill text as "read `guides/*/<id>.md`".
- `chrome-extensions` skill: catalog entry, opt-in (not default), same pin, upstream file as is (it has no npx calls; verify during build).
- Not taken: `legacy-scan` (needs the npm CLI), plugin/marketplace manifests.

## Tasks

1. `adapters/claude-code/skills/setup/install_skills.py`
   - Catalog: `modern-web-guidance` (default=True, group "Web platform") and `chrome-extensions` (default=False), both with `ref=<sha>`.
   - `ref` support: when set, `git init` + `fetch --depth 1 --filter=blob:none origin <ref>` + sparse checkout of `path` at that commit, instead of cloning the default branch.
   - `overlay` support: after copying, if `overlays/<name>/` exists next to the script, rename upstream `SKILL.md` to `UPSTREAM-SKILL.md` and copy overlay files in.
   - `--list` shows the pin.
2. `adapters/claude-code/skills/setup/overlays/modern-web-guidance/SKILL.md`: offline skill. Trigger: building or changing UI, CSS, forms, accessibility, client-side performance/security in a web app (not backend, tooling, tests). Flow: grep/glob `guides/` by filename and `## Overview`, read the topic guide and the matching discipline guide, apply, honour the Baseline/fallback rules. Angular adaptation notes (from upstream "Guidelines", Angular-only).
3. `core/guidelines/ux-ui-seo.md` "Modals / dialogs": rewrite to native `<dialog>` + `showModal()` (top layer, Esc, focus return built in), `popover` for non-blocking overlays, light dismiss via `closedby="any"` with the guide's fallback, scroll containment via `overscroll-behavior: contain` on `dialog:modal` and `::backdrop`. Drop `fixed inset-0`/z-index, `stopPropagation`, body `overflow: hidden` lock. Keep "one shared modal component". Exact wording taken from the dialog guides at the pinned commit.
4. `core/guidelines/angular-frontend.md`: short "Web platform" section: default browser policy = Baseline Widely available, newer features need the guide's fallback (project CLAUDE.md may override); new HTML attributes via `[attr.popover]`/`[attr.commandfor]`; `showModal()` through `viewChild`; global rules (`:root`, `@starting-style` on top-layer elements) in global styles, not component-scoped; point to the `modern-web-guidance` skill.
5. Router row in `core/rules.md` (frontend → skill), if the router table lives there; else in the deployed render source.
6. Tests (`tests/test_install_skills.py`, stdlib, no network): overlay applied + upstream kept; `ref` path builds the fetch-by-sha git commands (git calls stubbed); catalog entries with `ref` have a 40-char sha.
7. Change fragment `changes/2026/11/2026-11-29-modern-web-guidance.md`.

## Done when

- `python -m unittest discover tests` passes.
- `python adapters/claude-code/skills/setup/install_skills.py --only modern-web-guidance,chrome-extensions --target <temp dir>` installs both at the pinned commit; overlay `SKILL.md` present, `UPSTREAM-SKILL.md` + `UPSTREAM-LICENSE` present, `guides/` complete.
- `grep -r "npx" <temp dir>/modern-web-guidance/SKILL.md` finds nothing.
- `python deploy.py --tool claude-code --dry-run` shows the updated guideline files.
- Temp dir removed afterwards.
