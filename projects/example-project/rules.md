---
id: project_example_rules
type: project_rule
status: active
scope: project
project: example-project
sensitivity: project-public
authority_level: project_doc
source_trust: user-provided
created_at: 2026-01-01
updated_at: 2026-01-01
---

# Project Rules

> Hard rules for this project. These should come from repo docs or explicit user
> confirmation — agent-inferred rules must start as proposals.

- <e.g. run `make test` before every commit>
- <e.g. never store secrets in the repo>
- Do not store secrets in memory; use a Keychain reference.
