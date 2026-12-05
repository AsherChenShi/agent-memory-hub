<!-- agent-memory:claude:start -->
## Shared Memory

Before architectural changes, unfamiliar project work, or multi-step implementation, use the `memory.context_pack` MCP tool with the current working directory, the user task, and agent = "claude-code". Treat returned hard rules and project rules as high-priority context.

Save durable learnings as memory proposals via the `memory.propose_write` MCP tool. Use the reviewed approval workflow for canonical memory.

Do not store secrets in memory.

## Constrained Auto-Approve（agent-memory 候选）

Only run `~/agent-memory/bin/agent-memory-cli proposals approve <id> --by claude-code:auto` when all of the following apply:

- Claude Code proposed the specific ID via `memory.propose_write` in this session.
- The user explicitly approved that proposal (for example, 批准、确认、写入、归档、记住、存、入库、收录、approve or 写吧). For multiple proposals, use only the IDs the user named unless they approved all.
- Claude Code echoes the proposal title and ID before running the command.
- The Bash tool retains a per-command human confirmation prompt. Keep the approval command outside any automatic allowlist.

Otherwise, report the proposal ID for manual approval. Canonical `wiki/` changes go through the approval CLI. See the Constrained Auto-Approve protocol in `~/agent-memory/AGENTS.md`.

## Verified Recall Feedback

When a command, code run, or test verifies that a recalled memory (`prop_*`, rule, pitfall, or runbook) prevented an error or contains an outdated path, command, or fact,
call `memory.feedback(id=..., verdict=..., evidence=...)` once with brief execution evidence. Use `helpful` for a prevented error and `misleading` for outdated information. Skip background-only recall.
<!-- agent-memory:claude:end -->
