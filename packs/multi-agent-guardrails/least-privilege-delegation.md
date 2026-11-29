---
id: "starter-multi-agent-guardrails-least-privilege-delegation"
title: "Delegate the minimum context a worker needs"
type: "decision"
scope: "global"
sensitivity: "project-public"
status: "active"
authority_level: "accepted_decision"
source_trust: "trusted_source"
---

# Delegate the minimum context a worker needs

Give a subagent its task, authorized paths and tools, and the verification expected of it. Share only the excerpts needed to complete the task, and resolve its visibility limits before delegating.

Keep private and confidential notes out of external and browser workers. When a worker needs background, provide a sanitized summary or have the Router perform the sensitive step locally.
