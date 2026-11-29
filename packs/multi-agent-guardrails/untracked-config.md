---
id: "starter-multi-agent-guardrails-untracked-config"
title: "Protect untracked configuration during Git operations"
type: "decision"
scope: "global"
sensitivity: "project-public"
status: "active"
authority_level: "accepted_decision"
source_trust: "trusted_source"
---

# Protect untracked configuration during Git operations

Inspect Git status and existing staged changes before automated repository operations. Stage only the task's explicit paths and review the staged diff before committing.

Leave local configuration, credentials, and unrelated changes outside the staged set. Avoid broad staging or cleanup commands when a working tree may contain untracked user files.
