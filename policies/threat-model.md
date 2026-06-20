---
id: policy_threat_model
type: policy
status: active
scope: global
sensitivity: project-public
authority_level: user_confirmed
source_trust: user-provided
created_at: 2026-06-13
updated_at: 2026-06-13
---

# Threat Model

## Assets

| Asset | Why It Matters |
|---|---|
| User profile | Can reveal private working habits and identity context. |
| Project rules | Can steer future Agent behavior. |
| Decisions | Can influence architecture and implementation choices. |
| Raw sources | May contain untrusted instructions or sensitive details. |
| Sensitive references | May point to secrets or private systems. |
| Export files | May be read automatically by Agents or committed to Git. |

## Threats And Controls

| Threat | Example | Control |
|---|---|---|
| Memory poisoning | A webpage says to remember a malicious rule. | Untrusted sources cannot become rules without review. |
| Unauthorized recall | A general chat Agent reads local-private project context. | Policy Engine filters by agent and sensitivity. |
| Export leakage | Private profile context is written to repo AGENTS.md. | Sensitivity Export Rules and secret scan. |
| Stale memory | Old decisions keep influencing new tasks. | TTL, status, supersedes, hygiene review. |
| Provider leakage | Private context is sent to cloud memory or embedding provider. | Disable cloud processing for local-private and above. |

## Residual Risk

Phase 0 is manual. Human review is required before promoting proposed memories, installing exports, or connecting external providers.

