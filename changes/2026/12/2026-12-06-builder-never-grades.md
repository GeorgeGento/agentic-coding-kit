---
packages: [core]
type: feat
---

# The builder never grades its own work; corrections become checks

- `core/guidelines/workflow.md`, "Finishing a batch": when the Lead built a change itself, a fresh `reviewer` with no
  build context checks the diff against the spec before the commit message. Skipped only for docs-only edits or a
  change of a few lines, and the report says so.
- `core/guidelines/workflow.md`: "Conventions need checks" now also covers user corrections: rule plus automated check
  where one can exist, otherwise the rule goes in the file read at that moment.
- `core/roles/lead.md`: the finish-step pointer names the fresh review.

## Changes to existing behaviour

- One extra reviewer agent per Lead-built batch (token cost), and a commit message only after its findings are fixed.
- A user correction now leads to a proposed check, not only a memory entry or prose rule.
