# Agent Memory Hub

[![CI](https://github.com/AsherChenShi/agent-memory-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/AsherChenShi/agent-memory-hub/actions/workflows/ci.yml)

A **local-first, human-auditable memory system for personal AI agents** (Codex,
Claude Code, and any MCP client). One canonical memory you own, queried by every
agent through MCP — instead of each tool keeping its own siloed, opaque memory.

```
Agent-native memory = L1 cache
Agent Memory Hub     = source of truth   (Markdown + Git)
MCP                  = cross-agent access interface
SQLite FTS5          = derived search index (rebuildable)
```

> **Status: v0.1 MVP.** The recall + governed-write loop works end to end, with
> CI, a dedup/conflict hint at review, staleness hygiene, and session
> checkpoints. Heavier designed capabilities (full auto-classification,
> hybrid/vector retrieval, daily insight, multi-device migration, …) are on the
> [ROADMAP](ROADMAP.md), not built yet. This repo is honest about that line.

## Why

- **You own it.** Plain Markdown in Git — readable, diffable, revertable, portable.
- **Every agent shares one memory.** MCP exposes search/recall/propose to any client.
- **Writes are governed.** Agents *propose*; a human *approves*. Untrusted content
  can never auto-promote to a rule.
- **Secrets never live in the vault** — only a macOS Keychain reference.

## Core loop

1. **Recall** at task start: `memory.context_pack` (task-scoped, policy-filtered,
   active-only), plus `memory.search` / `memory.get` / `memory.answer`.
2. **Archive** at task end (the *Durable Learning Checkpoint*): the agent surfaces
   1–3 candidate learnings; only after explicit user confirmation it calls
   `memory.propose_write` → `inbox/proposals/` (status `proposed`, never canonical).
3. **Approve** (human): `agent-memory-cli proposals approve <id>` promotes it into
   `wiki/` (status `active`, now recalled); `reject <id> --reason "…"` archives it.

See [`AGENTS.md`](AGENTS.md) for the full operating contract agents follow.

## Quickstart

```bash
# 1. index the vault
bin/agent-memory-mcp index

# 2. recall
bin/agent-memory-mcp context-pack --task "refactor the auth module" --agent codex
bin/agent-memory-mcp search "sqlite fts5" --agent codex

# 3. propose a durable learning (agent), then review it (you)
bin/agent-memory-mcp propose-write --title "Prefer X over Y" --type pitfall \
  --body "..." --project example-project --task "what I was doing"
bin/agent-memory-cli proposals list
bin/agent-memory-cli proposals approve <id>      # or: reject <id> --reason "..."
```

Register the MCP server with your agent (stdio): command
`<repo>/bin/agent-memory-mcp`, args `["serve"]`. For Codex use
`~/.codex/config.toml`; for Claude Code use `~/.claude.json` `mcpServers`.
(MCP stdio is **newline-delimited JSON** — this server speaks that, with
LSP/Content-Length framing auto-detected for compatibility.)

## Layout

```
AGENTS.md / CLAUDE.md   operating map for agents working in this repo
bin/                    agent-memory-mcp (MCP server) / -cli / -message-gateway
policies/               sensitivity, agent-permissions, export-rules, threat-model, …
agents/registry.md      which agents exist + their policy
profile/  projects/  wiki/      Zone A — curated durable memory (edit the templates)
captures/ sources/ reports/ writing/   Zone B — raw capture / generated drafts
inbox/                  proposals → approve/reject review gate
exports/                generated startup context per agent (build artifacts)
scripts/                phase*_check.rb tests, secret_scan, hooks
docs/                   usage, security-hardening, phone-gateway, secret-manager
```

## Security model (short)

- `policies/` is a fail-closed Policy Engine: per-agent scope/sensitivity, write
  mode, export rules. Missing sensitivity defaults to `confidential`.
- `secret_scan` runs in a pre-commit hook **and** the indexer; a `sensitivity:
  secret` label keeps a body out of the index but does **not** permit a real
  secret value in the repo.
- Agents over MCP can only *propose* — there is no `approve` tool. Promotion is a
  human CLI action. See [`docs/security-hardening.md`](docs/security-hardening.md).

## Validate

```bash
ruby scripts/phase0_check.rb     # repo structure, policies, secret hygiene
ruby scripts/phase3_check.rb     # the propose → approve → recall write loop
# prefix LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 if your locale defaults to ASCII
```

## License

MIT — see [LICENSE](LICENSE). Contributions welcome; this is an early framework.
