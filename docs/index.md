# docs/ — Documentation Index

Start at [`/AGENTS.md`](../AGENTS.md) (the map). This folder holds
developer/reference docs and is the in-repo home for the directory layout.

## Documents

| Doc | Purpose | Status |
|---|---|---|
| `index.md` | this index + directory layout | — |
| `implementation-map.md` | as-built: plan→file map, divergences, change log | verified |
| `local-memory-upgrade.md` | local Dreaming implementation, CLI and acceptance | implemented |
| [`live-benchmark-report.md`](live-benchmark-report.md) | reproducible A/B benchmark for recall and memory governance | verified |
| [`public-dataset-benchmark.md`](public-dataset-benchmark.md) | public retrieval and conflict benchmarks (`LongMemEval`, `LoCoMo`, `MultiHop-RAG`, `NoLiMa-32K`, `RAMDocs`, `FRAMES`) | verified |
| [`den-architecture-and-retrieval.md`](den-architecture-and-retrieval.md) | DEN evidence network, Schema v17, NumPy BLAS cache, offline Reranker/NLI, MCP/CLI and exports | implemented |
| [`den-benchmark-exploration-report.md`](den-benchmark-exploration-report.md) | full exploration & A/B benchmark report (`dd48f4a` → P0 → P1 `bge-m3` ablation) | verified |
| [`memory-review-followup-acceptance.md`](memory-review-followup-acceptance.md) | holdout recall and bounded Dreaming follow-up search | verified |
| `usage.md` | full command reference (index/query, WorkBuddy setup and episode import, gateway, capture) | verified |
| [`phone-gateway.md`](phone-gateway.md) | Telegram, Feishu and personal WeChat ClawBot setup, commands and troubleshooting | verified |
| [`im-gateway-implementation.md`](im-gateway-implementation.md) | Transport adapters, capture lifecycle, local state and verification | implemented |
| [`security-architecture.md`](security-architecture.md) | v2 trust tiers, provenance, prompt isolation, and recall feedback | Phase 1 & Phase 2 implemented |
| `security-hardening.md` | secret scanning, fail-closed, staleness, rate limits | verified |
| `secret-manager-recipes.md` | SecretRef backends and setup | verified |

## The three zones

The vault keeps curated memory, capture staging, and expiring workboard notes
in separate zones. Candidates enter Zone A through the review gate.

```text
~/agent-memory/
  AGENTS.md                  map / operating rules (start here; auto-loaded by Codex & Antigravity)
  CLAUDE.md                  one-line pointer -> AGENTS.md (Claude Code auto-load)
  GEMINI.md                  one-line pointer -> AGENTS.md (Gemini CLI auto-load)
  README.md                  front door

  ── Zone A · Memory (curated, small, high-authority) ───────────────
  profile/                   user profile, preferences, communication style
  agents/registry.md         the one Agent Registry (descriptive)
  projects/<name>/           per-project rules / decisions / pitfalls / context
  wiki/                      nodes/ decisions/ pitfalls/ preferences/ runbooks/
                             (subdirs = TYPE_TARGET_DIR in bin/agent-memory-cli)

  ── Zone B · Capture / PKM (raw, large, generative) ────────────────
  captures/inbox/            raw saved links/text queue   (NOTE: != inbox/ below)
  sources/                   conversations/ docs/ papers/ web/   raw material
  reports/                   sprouts/ …    generated outputs (e.g. daily insight)
  writing/                   drafts/ …     writing seeds / outlines / drafts

  inbox/                     proposals/ needs-review/ rejected/ (review gate into Zone A)

  ── Zone W · Workboard (expiring, outside the durable index) ────────
  reports/workboard/         task notes and recipient-bound handoffs

  ── Machinery (code-coupled — DO NOT move; binaries hard-code paths) ─
  bin/                       agent-memory-mcp / -cli / -message-gateway
  scripts/                   phase*_check.rb (test boundaries), secret_scan.py, hooks/
  policies/                  agent-permissions.yaml (the only enforced permission source),
                             sensitivity-policy, export-rules, threat-model, staleness, context-pack-templates
  indexes/                   memory.sqlite (FTS5, semantics, vectors), vectors/ (offline model assets)
  exports/                   codex|claude|antigravity|gemini|workbuddy|hermes|openclaw/  generated, read-only
  secrets/                   refs.yaml / devices.yaml  (references only — no secret values)
  gateway/                   command-routes / trusted-users / rate-limits
  evals/                     recall-tests.yaml / security-tests.yaml
  logs/                      audit (gitignored)
  docs/                      this folder
```

## Two "inbox"es — do not confuse

| Path | Zone | Meaning |
|---|---|---|
| `captures/inbox/` | B | raw saved links/text waiting to be processed into sources |
| `inbox/` (`proposals/`, `needs-review/`, `rejected/`) | B review gate | pending proposals, extracted candidates, and rejected items |

## "AGENTS.md" — three distinct things

| Name | Meaning |
|---|---|
| `/AGENTS.md` | how to work **on this repo** (the map) |
| `agents/registry.md` | registry of **which agents exist** + their policy |
| `exports/<agent>/AGENTS.md` | **generated** startup context for that agent in **other** projects (build artifact) |

## Bottleneck triggers — upgrade a component only when you hit these

Default to the lightest tool. Add weight only when a real bottleneck appears.

| Currently | Trigger to upgrade | Then add |
|---|---|---|
| SQLite FTS5 + local vectors | recall misses confirmed on project tasks | tune hybrid retrieval against those cases |
| external secret backend | encrypted offline device migration is needed | age migration bundle |
| one vault + Git | a real near-miss data loss | Restic disaster drill |
