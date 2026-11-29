---
name: modern-web-guidance
description: |
  Offline guides for modern web-platform patterns (Chrome/Edge/Firefox/MDN), with browser support and fallbacks. Use before building or changing web UI, CSS layout/animation, forms, accessibility, or client-side performance/security: dialogs/popovers, menus, tooltips, tables, carousels, dark mode, anchor positioning, container queries, view transitions, scroll-driven effects, autofill, validation, custom selects, scrollbars, Core Web Vitals (LCP, INP, CLS), image/script priority, passkeys, HTML sanitization, Trusted Types, web components, dates/timezones, built-in AI, PWA install.
  Not for backend, infra, build tooling, test setup, or renames.
---

# Modern Web Guidance (offline)

Upstream: GoogleChrome/modern-web-guidance, pinned by the setup catalog. This file replaces the upstream `SKILL.md` (kept beside it as `UPSTREAM-SKILL.md`): it reads the bundled guides directly and never runs `npx`.

## Find the guide

Guides live in `guides/<discipline>/<id>.md` under this skill's base directory. Disciplines: `accessibility`, `built-in-ai`, `css`, `forms`, `html`, `js`, `performance`, `privacy`, `pwa`, `security`, `ui-atoms`, `ui-behaviors`, `ui-components`, `user-experience`, `visual-design`, `wasm`, `webmcp`.

1. **Search by file name first** (glob `guides/**/*<word>*.md`) for the UI primitive or platform feature: `dialog`, `popover`, `table`, `select`, `tooltip`, `carousel`, `dark-mode`, `passkey`. Translate intent into the primitive ("confirm before delete" → `dialog`, "close on outside click" → `light-dismiss`).
2. **No hit:** grep the guides' text for the feature or API name (`showModal`, `anchor-name`, `scroll-timeline`, `fetchpriority`).
3. **Read** the matching topic guide, plus the discipline guide when the task touches it (`html.md`, `css.md`, `css-layout.md`, `js.md`, `forms.md`, `accessibility.md`, `performance.md`, `security.md`, `color.md`). Big guides (`accessibility.md`, `security.md`, `js.md`): read the sections that apply, not the whole file.
4. **Cross-links:** a guide line `npx -y modern-web-guidance@latest retrieve "<id>"` means "read `guides/*/<id>.md`". Never run it.
5. **Nothing matches:** go ahead without the skill. Don't stretch an unrelated guide to fit.

## Apply

- Use the guide's modern pattern and its `MANDATORY` / `DO NOT` rules; don't add features the task didn't ask for.
- **Browser support:** features that are Baseline Widely available need no fallback. Anything newer needs the guide's fallback, unless the project's `CLAUDE.md`/`AGENTS.md` sets its own browser policy (for a `Baseline YYYY` target, a feature fits when its "Baseline since" year is `<= YYYY`). When a project has no policy and targets a restricted runtime (Electron, Tauri, one browser), suggest adding one.
- Before finishing, check the code against the guide's rules and fallbacks.
- When a guide changed what you built, say so in one line of the report (guide id + the rule it applied). No extra section.

## Angular

The guides are vanilla HTML/CSS/JS. Keep the modern feature when adapting:

- New HTML attributes the compiler doesn't know: bind with `[attr.popover]`, `[attr.commandfor]`, `[attr.closedby]`, `[attr.interestfor]` (or plain static attributes in the template).
- Imperative calls (`showModal()`, `close()`, `showPopover()`, `moveBefore()`): through `viewChild<ElementRef<HTMLDialogElement>>()`, not `document.querySelector`.
- Per-instance ids and `anchor-name`s: generate them per component instance; never hard-code one id in a reusable component.
- `:root` rules and `@starting-style` blocks that must be global: put them in the global stylesheet, not in emulated component styles.
- SSR: guard `window`/`HTMLElement` access (`afterNextRender`, `isPlatformBrowser`); load polyfills with a dynamic `import()` on the client only.

## Not covered offline

The upstream `legacy-scan` command needs the npm CLI and is not available here. For a broad modernization audit, read the discipline guides and review the code against them.
