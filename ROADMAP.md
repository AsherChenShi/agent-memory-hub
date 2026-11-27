# Roadmap

Honest status. v0.2.0 is a working cross-platform multi-agent Memory Hub with
governed writes, offline Dreaming consolidation, and reproducible review
benchmarks. The deferred items below remain bottleneck-triggered — pull requests
welcome.

## Built (v0.1 – v0.2.0)
- **Canonical store & derived index** — Markdown/Git source of truth + rebuildable SQLite FTS5 index.
- **15 MCP tools** — `search`, `get`, `context_pack` (9 task-type budgets, active-only), `answer`, `navigation`, `episodes_search`, `episodes_get`, `capture_link`, `capture_text`, `process_captures`, `propose_write`, `dream_next`, `dream_read`, `dream_refine`, `dream_submit`.
- **Multi-agent support & wiring** — Codex, Claude Code, **Antigravity** (native global plugin bundle via `startup plugin-sync`), **Gemini CLI** (`startup sync --agent gemini` + `startup gemini-mcp-sync`), plus public-only isolation for ChatGPT and **Gemini App/Web** (`write_mode: none` enforced at runtime).
- **Governed write loop & Constrained Auto-Approve** — `propose_write` → `inbox/proposals/` → CLI `proposals approve`/`reject` (no `approve` tool over MCP; opt-in 4-gate physical terminal confirmation with `<agent>:auto` audit stamp).
- **Cross-platform `SecretBackend`** — fail-closed abstraction supporting `macos-keychain`, `linux-libsecret`, `1password-cli`, and explicit `isolated-env` (zero plaintext values in `secrets/refs.yaml`).
- **Offline Dreaming & scoped review recall** — explicit normalized JSONL session import, bounded read-only snapshots, `create/supersede/merge/retract` review drafts with rollback journals, 60-case synthetic + 24-case SHA-256 holdout benchmarks.
- **IM & bookmark capture gateways** — Telegram, Feishu WebSocket (including `/review` and weekly digest), and Personal WeChat via OpenClaw ClawBot hook (`gateway/openclaw-wechat/`).
- **CI & security evals** — GitHub Actions running on **macOS + Linux**, 7 phase suites, 108+ Python regressions, Node hook tests, 16 security specs, public-boundary gate, and tracked-file secret scan.

## Not built yet (bottleneck-triggered)
- **Real-world production task A/B benchmark** — measuring end-to-end token savings and repeat-pitfall reduction on live developer sessions (synthetic/holdout benchmarks are built; live task eval is next).
- **Hybrid / vector retrieval** — FTS5 + lexical/topic/query-expansion recall today; optional local embedding index (`indexes/vectors/`) remains deferred until semantic misses outweigh complexity.
- **Team PR approval workflow & multi-user RBAC** — mapping `propose_write` to GitHub/GitLab Pull Requests for shared team vaults.
- **Multi-device encrypted secret migration** (`age` bundles via `secrets device|export|import`).
- **Automated disaster-recovery drills & audit-log archival**.

Design principle: add a heavier component only when a real bottleneck appears,
not upfront.
