---
packages: [core]
type: feat
---

# Conventions need checks, verified-only commit messages, same-commit handover, manual checklists

Four rules that lived only in personal memory are now general rules; memory keeps the history behind them.

- `core/guidelines/workflow.md`: "Conventions need checks" (an agreed convention = a one-line project rule plus an
  automated gate check, in the same change) and a new "Finishing a batch" section: commit messages only for verified
  work (self-verifiable vs needs-the-user split), and the handover updated and marked committed before the commit
  messages.
- `core/guidelines/testing.md`: manual checks go in a dated checklist file (checkbox, id, step, `Expect:`, `Result:`)
  in the folder the user's memory names.
- `core/roles/lead.md`: the finish step points to "Finishing a batch"; the duplicate "Never run the commit yourself"
  line at the end of the report step is gone (step 5 and the always-on git rule already say it), to stay within the
  always-loaded budget.

## Changes to existing behaviour

- No commit message for changes that need the user's own test until they report a pass.
- The handover/status file is updated before commit messages, not after.
- Agents with no checklist folder in memory ask where to put manual checklists.
