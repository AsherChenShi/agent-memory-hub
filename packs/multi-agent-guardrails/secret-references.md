---
id: "starter-multi-agent-guardrails-backend-references"
title: "Keep secret values behind SecretBackend references"
type: "decision"
scope: "global"
sensitivity: "project-public"
status: "active"
authority_level: "accepted_decision"
source_trust: "trusted_source"
---

# Keep secret values behind SecretBackend references

Store a named SecretBackend reference in memory when an authorized workflow needs to locate a credential. Resolve the reference through the configured backend at runtime and share the value only with the component that needs it.

Keep plaintext credentials out of notes, commits, diffs, and logs. Check the exact files intended for staging with the repository secret scanner.
