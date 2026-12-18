---
name: db-query
description: >
  Query, inspect or script against a project's database without ever reading its secrets: reuse the
  project's own config loader and connection code, print the target before running, read-only by default,
  masked output. Use when asked to check or count data, look at rows, debug what is stored, run a query,
  or write a one-off data script or migration against a real (dev, staging or production) database.
---

# Database query

Outcome: a small script that connects **the way the app itself connects**, says which database it is
about to touch, runs one bounded query, and prints masked rows. You never see a credential.

## Non-negotiables

- **Never open `.env*` or config files to get credentials, URIs or database names.** Import the project's
  own config loader and connection code; they read the secrets inside the process.
- **Print the target before every run, dry runs included:** host and database name, and the environment
  name if the project has one. Never the user, password or full connection string.
- **Read-only unless the user asked for a write.** Bounded: a `LIMIT` / `.limit()` on every read.
- **A write needs a dry run first** (print what would change and how many rows), then the user's go.
  Anything named or configured as production is off-limits unless the user names it.
- **Output goes through the redactor:** print rows as JSON and pipe them through
  `python ~/.agent-workflows/bin/redact.py rows`. It masks by column name (email, phone, password, token,
  address, ...) and then by pattern. If it fails, it prints nothing: fix the output, don't bypass it.
- **Script in the project root, deleted when done** (it shows up in `git status` until then).
- No loader to reuse, or the connection needs a secret you can't get without reading a secret file:
  stop and ask the user.

Unsure how to do any step, or working on a small model: read [references/steps.md](references/steps.md)
first. It has where to look for the loader per stack and script skeletons.

## Report

The target line the script printed, the query, the row count, and the masked result (or a summary of it).
Say that the script was deleted.
