# Roadmap

Honest status. v0.1 is a working MVP of the recall + governed-write loop. The
items below are **designed but not built** — pull requests welcome.

## Built (v0.1)
- Markdown/Git canonical store + SQLite FTS5 index (rebuildable).
- MCP server: `search`, `get`, `context_pack` (task-type budgets, active-only),
  `answer`, `capture_link`, `capture_text`, `process_captures`, `propose_write`.
- Governed write loop: `propose_write` → `inbox/proposals/` → human `proposals
  approve`/`reject` (no `approve` tool over MCP).
- Fail-closed Policy Engine; secret scanner (pre-commit + indexer); macOS
  Keychain secret backend.
- Durable Learning Checkpoint workflow (recall at start, archive on confirmation).
- Message gateway (Telegram / Feishu) for lightweight capture.

## Not built yet (bottleneck-triggered)
- **Automatic classification / organization** — today an agent proposes a `type`
  and a human approves; no auto-categorize, dedup, or entity-level conflict
  detection.
- **Hybrid / vector retrieval** — FTS5 only; `indexes/vectors/` is a placeholder.
- **Daily insight / theme synthesis** — capture-to-article generation.
- **Agent adapters** beyond Codex/Claude (Hermes, OpenClaw exports are scaffolds).
- **Reliability**: audit-log archival, MCP error-code fallback, emergency switch,
  disaster-recovery drills.
- **Multi-device migration** (age-encrypted bundles).
- **Session context checkpoint** — persist scope decisions + open threads at
  session end and recall them at the next session start.

Design principle: add a heavier component only when a real bottleneck appears,
not upfront.
