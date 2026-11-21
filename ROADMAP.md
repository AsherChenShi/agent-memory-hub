# Roadmap

Honest status. v0.1 is a working MVP of the recall + governed-write loop. The
remaining items below are **designed but not built** — pull requests welcome.

## Built: evidence and Dreaming upgrade

- Fourteen MCP tools including project evidence search/read, navigation, and
  native task next/read/submit.
- Explicit immutable session evidence with source IDs, hashes and privacy filters.
- Incremental Dreaming, reviewed correction/retraction/merge, and recovery.
- Default native Codex task inference; optional API/local transports.
- Managed startup sections, independent public-data checks and regression tests.
- Scheduling is opt-in; raw histories are not automatically harvested. Generated
  plans remain drafts until user review and CLI approval.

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
- **CI** — GitHub Actions runs the full `phase0–phase3` suite + a tracked-file
  secret scan on every push/PR (`.github/workflows/ci.yml`, macOS).
- **Security evals** — `evals/security-tests.yaml` specs (injection, write
  governance, secret leak, SSRF, gateway trust, fail-closed), each mapped to the
  `phase*_check.rb` that enforces it.
- **Dedup / conflict hint** — `proposals list`/`approve` surface the active
  memories most similar to a proposal (FTS bm25) so a human can merge/supersede
  a near-copy. Read-only; never blocks the write.
- **Staleness hygiene** — `agent-memory-cli hygiene stale` lists active memories
  past their `staleness-thresholds.yaml` threshold (advisory; never auto-changes
  status).
- **Session checkpoint** — `agent-memory-cli session checkpoint|resume` persists
  scope + open threads at session end and replays them at the next start
  (gitignored local state under `reports/sessions/`).
- **Doctor** — `scripts/doctor.sh` checks the toolchain/layout/index and prints
  MCP registration snippets.

## Not built yet (bottleneck-triggered)
- **Automatic classification / organization** — the dedup hint flags likely
  duplicates at review time, but there is still no auto-categorize or
  entity-level conflict resolution; type + promotion stay human-decided.
- **Hybrid / vector retrieval** — FTS5 only; `indexes/vectors/` is a placeholder.
- **Daily insight / theme synthesis** — capture-to-article generation.
- **Agent adapters** beyond Codex/Claude (Hermes, OpenClaw exports are scaffolds).
- **Reliability**: audit-log archival, MCP error-code fallback, emergency switch,
  disaster-recovery drills.
- **Multi-device migration** (age-encrypted bundles).

Design principle: add a heavier component only when a real bottleneck appears,
not upfront.
