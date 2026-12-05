---
packages: [core]
type: feat
---

# rust: platforms are declared per project, then enforced

- `core/guidelines/languages/rust.md`, new section "Platforms: declared, then enforced": each project states its target
  systems; for a multi-OS project shared logic stays platform-free, OS differences sit behind one trait or `cfg` branch
  per target (real implementation or a stable "unsupported" error, never a silent stub), a per-target `cargo check` runs
  in the gate, and reports name the branches that could not be run.

## Changes to existing behaviour

- Before writing OS-specific Rust in a project that declares no targets, the agent now asks first.
