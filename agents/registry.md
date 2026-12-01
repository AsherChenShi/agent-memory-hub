---
id: agents_registry
type: source
status: active
scope: global
sensitivity: project-public
authority_level: user_confirmed
source_trust: user-provided
created_at: 2026-06-13
updated_at: 2026-11-27
---

# Agent Registry

This is the **descriptive** registry of the agents that use this Memory Hub:
who they are, what they are best for, and how they touch memory. It is for
humans and for retrieval.

**Enforcement lives elsewhere.** The machine-readable, runtime-enforced
permissions are in `policies/agent-permissions.yaml`. If this file and that
policy ever disagree, the policy wins. Do not re-encode permission fields here.

Generated per-agent startup context (an export/build artifact, not a source of
truth) lives under `exports/<agent>/`.

## Roster

| Agent | In use? | Role | Startup context export |
|---|---|---|---|
| Codex | yes, daily | Repo edits, tests, code review, local automation | `exports/codex/AGENTS.md` |
| Claude Code | yes, daily | Long-context design, architecture review, refactor plans | `exports/claude/CLAUDE.md` |
| Antigravity | yes, daily | Agentic IDE / App / `agy` CLI engineering, multi-step & browser workflows | `exports/antigravity/AGENTS.md` |
| WorkBuddy | yes | Desktop and CLI workflows in WorkBuddy and WorkBuddy AI | `exports/workbuddy/AGENTS.md` |
| Gemini CLI | yes, daily | Terminal coding, fast repo exploration, CLI-driven edits & reviews | `exports/gemini/GEMINI.md` |
| Hermes | candidate | Always-on assistant / messaging entry point | `exports/hermes/HERMES.md` |
| OpenClaw | candidate | Local automation, memory-wiki experiments | `exports/openclaw/MEMORY.md` |
| ChatGPT | candidate | General research / consultation | none by default |
| Gemini | candidate | General research / multimodal consultation (App / Web) | none by default |

## In use

### Codex
- Best for: repo edits, tests, code review, local automation.
- Memory rules: call `memory.context_pack` before non-trivial repo changes;
  treat returned hard rules / project rules as high-priority context; record
  durable learnings with `memory.propose_write`; never store secrets.

### Claude Code
- Best for: long-context design exploration, architecture review, codebase
  analysis, refactoring plans.
- Memory rules: call `memory.context_pack` before architectural or unfamiliar
  work; treat memory as context, not as a hard security boundary; save durable
  learnings as proposals, not direct writes.

### Antigravity
- Best for: full-stack engineering in the Antigravity IDE / App / `agy` CLI,
  multi-step implementation, interactive verification, and browser workflows.
- Memory rules: call `memory.context_pack` (`agent = "antigravity"`) before
  non-trivial tasks; treat returned hard rules / project rules as high-priority
  context; propose durable learnings with `memory.propose_write`; keep remote
  Dreaming disabled (`cloud_processing: false`).

### Gemini CLI
- Best for: terminal-first codebase exploration, CLI-driven refactoring, test
  triage, and quick reviews.
- Memory rules: call `memory.context_pack` (`agent = "gemini_cli"`) before
  non-trivial tasks; propose durable learnings with `memory.propose_write`
  (never direct `wiki/` edits); keep remote Dreaming disabled
  (`cloud_processing: false`).

### WorkBuddy

- WorkBuddy (`~/.workbuddy`) and WorkBuddy AI (`~/.workbuddy-ai`) use the `workbuddy` identity on the local MCP server.
- The bundle installs an always-on rule, the `agent-memory` skill, and a `UserPromptSubmit` hook for task recall. The episode normalizer imports explicitly selected session JSONL as evidence.
- Proposals follow the same human approval process as other coding agents. Remote Dreaming stays disabled.

## Candidates (not yet in daily use — one line until they are)

- **Hermes** — built-in memory stays a compact cache; durable cross-agent
  memory belongs in this vault.
- **OpenClaw** — its memory files import as sources/proposals only; no automatic
  promotion to canonical memory without review.
- **ChatGPT** — never exposed to local-private or confidential memory unless I
  hand it a task-specific sanitized context pack (`write_mode: none`).
- **Gemini** (App / Web) — general chat / multimodal research surface; public-only
  read boundary with `write_mode: none`, matching ChatGPT.

## Adding an agent

Add a roster row; add a section only if it becomes daily-use; and — only if it
needs enforced access — add an entry in `policies/agent-permissions.yaml`. Do
not register agents you do not actually use.
