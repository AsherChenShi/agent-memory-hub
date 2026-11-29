---
id: "starter-multi-agent-guardrails-read-only-preflight"
title: "Inspect state before destructive or system-level changes"
type: "decision"
scope: "global"
sensitivity: "project-public"
status: "active"
authority_level: "accepted_decision"
source_trust: "trusted_source"
---

# Inspect state before destructive or system-level changes

Run read-only checks such as status, diff, and a supported dry run before deleting files, updating system settings, or running a destructive migration. Verify the target, the affected paths, and the intended changes.

Use the preview to identify user edits and irreversible effects. Obtain any required approval against the verified scope before applying the change.
