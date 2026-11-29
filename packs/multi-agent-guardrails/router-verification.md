---
id: "starter-multi-agent-guardrails-router-verification"
title: "Verify worker results independently"
type: "decision"
scope: "global"
sensitivity: "project-public"
status: "active"
authority_level: "accepted_decision"
source_trust: "trusted_source"
---

# Verify worker results independently

Treat Worker success claims as reports the Router needs to verify. Inspect the exit code and the actual Git diff, then run the relevant tests independently against the resulting workspace.

Compare changed paths and verification output with the task scope. Report any checks that failed or could not run before calling the work complete.
