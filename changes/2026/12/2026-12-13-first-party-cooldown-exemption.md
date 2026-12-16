---
packages: [core]
type: feat
---

# First-party packages exempt from the release cooldown

- `core/guidelines/dependencies-supply-chain.md`: the user's own packages, published from their own repos and CI (e.g. their own npm scope), may be installed inside the 14-day cooldown. Install them without `--before` (it would hide the fresh first-party version). Then check every third-party version the lockfile diff adds or changes against the cutoff, and pin or override any version that is too new.

## Changes to existing behaviour

- Agents no longer report "wait until" for a fresh first-party release. Third-party dependencies still follow the cooldown.
