---
packages: [core]
type: feat
---

# Feature map per app

- `core/guidelines/ui-testing-platforms.md`, new "Feature map": each app keeps a user-view map of its screens and main
  flows (how to reach each, login or seed data needed, entry test id), linked from the root README. Agents driving the
  app start from it; it is updated in the same change that adds, moves or removes a screen or flow, and its rows go
  into `e2e` and UI-check briefs.

## Changes to existing behaviour

- In an app with no feature map, agents may propose creating one before driving the UI.
- Changes that add, move or remove a screen also update the map.
