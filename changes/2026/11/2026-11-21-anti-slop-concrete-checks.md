---
packages: [core]
type: feat
---

# Concrete anti-slop checks

- `core/guidelines/ux-ui-seo.md` anti-slop checklist: motion item adds looping pulse/shimmer/float, `transition-all`, `hover:scale`, and more than one entrance on load. Filler-copy item adds exclamation marks, hype words, `[X]`/`123,456` placeholders, and changes without a comparison. New items: unsupplied claims/stats (remove or confirm), the 4px spacing step and group gaps, heavy type (weights above 600, tracked uppercase, no `tabular-nums`), nested radius (inner = outer − padding), and cleanup passes that add trends or change content.
- "Before handing over" adds the template test: if another product's name fits the screen, the direction is too weak.
- Ideas borrowed (paraphrased) from the `unslop` skill (heydamir/unslop, CC BY 4.0). The skill itself is not installed. Its taste-level numbers (sidebar widths, card radii, a single easing) were left out; `motion-3d.md` keeps 2–3 named easings.

## Changes to existing behaviour

The `ui-ux` reviewer and UI work now flag more items. Each one stays overridable by the project's design brief ("a finding unless the brief asks for it"). Watch for false positives on brands that deliberately use bold weights or uppercase labels; the brief should say so.
