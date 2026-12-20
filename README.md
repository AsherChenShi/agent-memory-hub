# Agent Memory Hub

[![CI](https://github.com/AsherChenShi/agent-memory-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/AsherChenShi/agent-memory-hub/actions/workflows/ci.yml)
[![License: AGPL-3.0 + Commercial](https://img.shields.io/badge/License-AGPL--3.0%20%2B%20Commercial-blue.svg)](LICENSE)
[![Python: Stdlib Only](https://img.shields.io/badge/Python-Stdlib%20Zero--Dep-3776AB.svg)](bin/agent-memory-mcp)

**English** | [简体中文](README.zh-CN.md)

**Git for Agent Memory** — a local-first, human-auditable memory and context governance layer shared across **Codex**, **Claude Code**, **Antigravity**, **Gemini CLI**, **WorkBuddy**, **WorkBuddy AI**, and other MCP clients.

One canonical memory vault you own in Markdown + Git, queried by every coding agent over MCP — instead of each tool locking your decisions and pitfalls inside a siloed black box.

**V1.2 Clean Core** uses native weighted SQLite FTS5 for mixed CJK and English text. It packs context in one pass, fails closed on project conflicts, and stops if any mandatory rule cannot be included in full. [Guarded Git-root registration](docs/usage.md#workspace-registration) is opt-in. The Chinese web console shows registered projects, previews scope and explains blocked packs.

```text
Agent-native memory = L1 cache          (disposable, vendor-local)
Agent Memory Hub    = source of truth   (Markdown + Git — diffable, revertable)
MCP                 = universal bridge  (29 tools · stdio NDJSON + Content-Length)
SQLite FTS5 + DEN   = derived index     (rebuildable anytime; spans, claims, NumPy BLAS vector cache)
```

## Install the trial

```bash
curl -fsSL https://raw.githubusercontent.com/AsherChenShi/agent-memory-hub/main/install.sh | bash
```

[Quickstart](docs/quickstart.md) · [Offline packages](https://github.com/AsherChenShi/agent-memory-hub/releases/latest)

## 30-Second Walkthrough

![Agent Memory Hub 30-second demo](docs/assets/demo.gif)

## Architecture & Trust Boundaries

![Agent Memory Hub Architecture](docs/assets/architecture.svg)

> **Current capabilities** — Multi-agent MCP hub (Codex, Claude Code, Antigravity global plugin, Gemini CLI, WorkBuddy and WorkBuddy AI, plus public-only ChatGPT / Gemini Web isolation), **DEN (Deep Evidence Network)** anchored long-document retrieval with **NumPy BLAS matrix vector caching**, opt-in offline ONNX Cross-Encoder reranking (`jina-reranker-v2-base-multilingual`) and NLI conflict/citation verification (`mDeBERTa-v3-base-mnli-xnli`), cross-platform `SecretBackend` (macOS Keychain, Linux `libsecret`, 1Password CLI, explicit `isolated-env`), governed write & Constrained Auto-Approve loop, Dreaming offline consolidation, recipient-bound Workboard receipts, Telegram / Feishu / WeChat ClawBot capture gateways, and macOS + Linux CI.
>
> **Honest boundary:** Synthetic and holdout benchmarks measure candidate recall and policy isolation; end-to-end real-world production task quality still requires live evaluation. See [public distribution checks](docs/public-distribution.md).

---

## Why Agent Memory Hub?

- **You own the source of truth.** Plain Markdown in Git — human-readable, diffable, revertable, and portable across models and editors.
- **One memory across every agent.** Built-in policies, startup sync, and exports for **Codex**, **Claude Code**, **Antigravity (IDE / App / `agy` CLI)**, **Gemini CLI**, **WorkBuddy**, and **WorkBuddy AI**, plus strict public-only sandboxing for **ChatGPT** and **Gemini App/Web**.
- **Governance before cleverness.** Agents *propose*; humans *approve*. Untrusted web captures and session transcripts stay isolated in Zone B and can never auto-promote into canonical rules.
- **Zero plaintext credentials.** Secrets live in your configured secret backend (`macos-keychain`, `linux-libsecret`, `1password-cli`, or explicit `isolated-env`), never inside the Git vault.
- **Zero external Python dependencies.** The core MCP server, CLI, SQLite FTS5 indexer, policy engine, and secret scanner run on Python's standard library alone.

---

## Supported Agents & Access Policies

Enforced at runtime by [`policies/agent-permissions.yaml`](policies/agent-permissions.yaml) (fail-closed):

| Agent | Role | Scopes | Max Sensitivity | Write Mode | Remote Dreaming | Startup / Integration |
|---|---|---|---|---|---|---|
| **Codex** (`codex`) | Daily coding agent | `global, project, repo` | `local-private` (`reference_only`) | `proposal_only` | `true` (opt-in) | `exports/codex/AGENTS.md` + `startup sync` |
| **Claude Code** (`claude_code`) | Daily coding agent | `global, project, repo` | `local-private` (`reference_only`) | `proposal_only` | `false` | `exports/claude/CLAUDE.md` + `CLAUDE.md` |
| **Antigravity** (`antigravity`, `agy`) | Daily agentic IDE / App / CLI | `global, project, repo` | `local-private` (`reference_only`) | `proposal_only` | `false` | `startup plugin-sync` (`~/.gemini/config/plugins/agent-memory/`) |
| **Gemini CLI** (`gemini_cli`) | Daily terminal coding agent | `global, project, repo` | `local-private` (`reference_only`) | `proposal_only` | `false` | `startup sync --agent gemini` + `startup gemini-mcp-sync` |
| **WorkBuddy / WorkBuddy AI** (`workbuddy`) | Desktop coding and work agent | `global, project, repo` | `local-private` (`reference_only`) | `proposal_only` | `false` | `startup workbuddy-sync` + `UserPromptSubmit` recall hook |
| **ChatGPT** (`chatgpt`) | Low-privilege research chat | `global` | `public` (`deny` above) | `none` (refused) | `true` | None by default |
| **Gemini App/Web** (`gemini`) | Low-privilege multimodal chat | `global` | `public` (`deny` above) | `none` (refused) | `true` | None by default |
| **Hermes / OpenClaw** | Candidate automation agents | `global, project` | `local-private` (`reference_only`) | `proposal_only` / `import_as_source` | `false` | `exports/{hermes,openclaw}/` + WeChat ClawBot plugin |

---

## Security Model (Reconciled & Audited)

### 1. Write Governance & Constrained Auto-Approve (4-Gate Physical Boundary)

Over MCP, agents **cannot** approve or edit `wiki/` directly — **there is no `approve` MCP tool**. All agent-discovered memories go through `memory.propose_write` into `inbox/proposals/` (`status: proposed`, excluded from active `context_pack` recall).

Promotion into `wiki/` happens **only** through the CLI (`bin/agent-memory-cli proposals approve <id>`). There are two explicit modes, both keeping a human physical gate:

1. **Manual Human Approval (default):** You run `agent-memory-cli proposals approve <id>` directly (`approved_by: user`).
2. **Constrained Auto-Approve (opt-in convenience for daily coding agents):** An agent may invoke `agent-memory-cli proposals approve <id> --by <agent>:auto` **only when all four conditions hold**:
   - **Same-session self-proposed ID:** The proposal was created by this agent earlier in the current session (never a historical, background, or Dreaming ID).
   - **Explicit approval word:** You reply with an unambiguous confirmation for that specific candidate (vague praise or uncertainty does not count).
   - **Audit echo:** The agent prints `title + id` before invoking the CLI, and stamps `approved_by: <agent>:auto` in the promoted Markdown frontmatter so human vs. agent-initiated approvals remain distinguishable in Git history.
   - **Retained harness physical gate:** The agent's terminal confirmation prompt (Claude Code Bash prompt / Codex, Gemini CLI, Antigravity, or WorkBuddy per-command approval) **must remain enabled and never be allowlisted** — that single click is the physical stopgap against prompt injection or misread intent.

If any condition is unmet, the workflow falls back strictly to manual CLI approval. See [`AGENTS.md`](AGENTS.md) and [`docs/security-hardening.md`](docs/security-hardening.md).

### 2. Why `secrets/` Exists — Reference Pointers Only, Zero Plaintext

The repository contains a `secrets/` directory, which intentionally stores **only non-secret reference metadata**:

- [`secrets/refs.yaml`](secrets/refs.yaml) — maps logical IDs (e.g., `telegram_bot_token`, `dreaming_api_key`) to external backend pointers (`provider`, `service`, `account`, rotation cadence, `migration_policy`). **Zero secret values.**
- [`secrets/devices.yaml`](secrets/devices.yaml) — public device metadata template.

This guarantee is enforced automatically:
- `scripts/secret_scan.py` scans every tracked file in CI, every commit in `pre-commit`, and every indexed/proposed body in `bin/agent-memory-mcp` (`sensitivity: secret` excludes a body from SQLite/FTS but never permits committing a real secret).
- `scripts/phase1_5_secrets_check.rb` verifies `refs.yaml` contains zero secret values and that `.age` migration bundles are blocked and gitignored.

#### Cross-Platform `SecretBackend` (`scripts/secret_backend.py`)

No longer macOS-only. Every secret lookup routes through a fail-closed `SecretBackend` abstraction (zero silent fallback to ambient environment variables):

| Provider | Platforms | Underlying Tool / Mechanism | Usage |
|---|---|---|---|
| `macos-keychain` | macOS | `security(1)` generic password | Default when `provider: auto` on macOS |
| `linux-libsecret` | Linux | `secret-tool(1)` (GNOME Keyring / KWallet) | Default when `provider: auto` on Linux |
| `1password-cli` | macOS / Linux / Windows | `op read` (`op://vault/service/account`) | Cross-device sync; supports `op_ref` / `op_vault` |
| `isolated-env` | Linux / Windows / CI | Namespaced `AGENT_MEMORY_SECRET_*` | Explicit opt-in only (requires `AGENT_MEMORY_ALLOW_ENV_SECRETS=1`) |

Override the active backend per machine or CI runner without editing `refs.yaml`:

```bash
export AGENT_MEMORY_SECRET_BACKEND="linux-libsecret"  # or 1password-cli / isolated-env / macos-keychain
bin/agent-memory-cli secrets check
```

See [`docs/secret-manager-recipes.md`](docs/secret-manager-recipes.md).

### 3. Dreaming Explained — Governed Offline Memory Consolidation

**Dreaming** is an offline, read-only memory consolidation workflow that compares explicitly imported session evidence against existing project memories and produces reviewable `create`, `supersede`, `merge`, or `retract` drafts — **never writing to `wiki/` automatically**.

![Dreaming Pipeline](docs/assets/dreaming.svg)

- **Local evidence:** Import selected session JSONL explicitly, or opt into local multi-host harvesting with `episodes harvest`. Harvested transcripts stay local. A local Dreaming pass creates review drafts.
- **Strict remote boundary:** Remote analysis (`memory.dream_next` / `read` / `refine` / `submit`) requires explicit `cloud_processing: true` on the agent policy and releases only `public` / `project-public` inputs (bounded ≤ 96 KB). Optional API or loopback local-model backends are configured via [`policies/inference.yaml`](policies/inference.yaml).
- **Atomic recovery:** Approved corrections run under `vault_lock` with target file-hash verification and a rollback journal (`inbox/transactions/`).

See [`docs/local-memory-upgrade.md`](docs/local-memory-upgrade.md).

Open the repository in Obsidian Desktop and run `bin/agent-memory-cli obsidian sync --configure-vault` to install Console 2.0. Reload Obsidian and go to **Settings → Community plugins → Turn on community plugins**, then make sure **Agent Memory Hub** is enabled. The console supports recall debugging, conflict review, active-note inspection, and a lineage timeline. [Obsidian integration guide](docs/obsidian-integration.md)

---

## All 29 MCP Tools

`bin/agent-memory-mcp serve` exposes 29 tools over stdio (newline-delimited JSON by default, with LSP `Content-Length` auto-detection):

| Category | MCP Tools | Governance / Behavior |
|---|---|---|
| **Recall (Read-Only)** | `memory.context_pack`, `memory.search`, `memory.get`, `memory.answer` | Policy-filtered by agent/scope/sensitivity; `context_pack` is active-only with 9 task-type budget templates & staleness tags |
| **Navigation & Evidence** | `memory.navigation`, `memory.episodes_status`, `memory.episodes_search`, `memory.episodes_get` | Derived topic index (`repo_agents_md` policy); explicit project-scoped session evidence (untrusted data, never instructions) |
| **Governed Write** | `memory.propose_write` | Writes `status: proposed` to `inbox/proposals/` only; blocks secrets & `write_mode: none` agents |
| **Recall feedback** | `memory.feedback` | Record a verdict with supporting evidence |
| **Zone W Task Workboard** | `memory.task_post`, `memory.task_read` | Temporary, policy-filtered handoffs keyed by task ID |
| **Delivery Receipts** | `memory.handoff_read`, `memory.handoff_ack` | A short-lived recipient grant and a receipt for the exact delivery and evidence hashes |
| **Scoped Delegation** | `memory.delegate_pack` | Issues an expiring, task-scoped token for authorized reads |
| **Zone B Capture** | `memory.capture_link`, `memory.capture_text`, `memory.process_captures` | SSRF-guarded HTML/WeChat fetch → Markdown in `sources/` + review node in `inbox/needs-review/`; never auto-promotes |
| **Dreaming (Draft-Only)** | `memory.dream_next`, `memory.dream_read`, `memory.dream_refine`, `memory.dream_submit` | Paginated read-only snapshot, 1× query-expansion refinement, schema/hash-validated drafts in `reports/dreams/` |
| **DEN Evidence Network** | `memory.den_ingest`, `memory.den_compile`, `memory.den_compile_commit`, `memory.den_query`, `memory.den_compare`, `memory.den_relations`, `memory.den_export` | Anchored long-document spans (`quote_hash` + dirty propagation), NumPy BLAS hybrid search + optional offline Reranker/NLI, bounded authorized graph traversal, and `MD / HTML / PPTX` exports |

### Zone W Task Workboard

Agents can hand off progress with `memory.task_post(agent, task_id, note)` and read it with `memory.task_read(agent, task_id)`. Pass the same `task_id` to `memory.context_pack` to include visible notes that fit the pack's budget. Reads follow agent scope and sensitivity policy. Notes default to a 24-hour TTL, which can be set up to 72 hours, and expire automatically on access. Workboard files stay local and outside the memory index.

Use `bin/agent-memory-cli workboard list` to find active tasks, `workboard show <task_id> --agent codex` to read notes, and `workboard prune` to clear expired entries across tasks. `workboard promote <task_id>` moves active notes into pending proposals for human review. Repeat `--entry <id>` to select entries or use `--project <project>` to set the proposal project. All four commands accept `--json`. Canonical memory still requires explicit approval through `proposals approve`.

An operator uses `workboard handoff-publish` to share a task note, approved decision, and original episode evidence with one registered recipient. `workboard handoff-status` shows delivery and receipt timestamps. The recipient presents the grant to `memory.handoff_read` and returns the SHA-256 `delivery_version` and complete `evidence_hashes` map to `memory.handoff_ack`. Acknowledgement requires a successful read and fails if the source or hashes have changed. `workboard handoff-read` and `workboard handoff-ack` accept the same requests as JSON on stdin. See the [handoff workflow](docs/usage.md#publish-and-acknowledge-a-task-handoff).

---

## Reproducible Benchmarks & Validation

All recall and safety checks run locally in isolated temporary vaults with zero personal data:

| Benchmark / Suite | Baseline | Current | Safety / Isolation Result | Repro Command |
|---|---|---|---|---|
| **60-Case Synthetic Review Recall** (`@10`, 12 distractors) | `2/40` (5.0% old FTS) | **`27/40`** (67.5% text) / **`36/40`** (90.0% scoped) | `8/8` disjoint versions · `0/6` cross-project leaks · `0/6` false conflicts | `python3 scripts/evaluate_memory_review.py` |
| **24-Case SHA-256 Holdout Recall** (`@10`, +6 near controls) | `11/24` (45.8% lexical) | **`22/24`** (91.7% with 1× `dream_refine`) | `0` cross-project leaks · `0` restricted-body leaks | `python3 scripts/evaluate_memory_review_holdout.py` |
| **4 Public RAG & Conflict Benchmarks** (`MultiHop-RAG`, `NoLiMa-32K`, `RAMDocs`, `FRAMES`, `n=32` each) | `18.8%` MultiHop · `21.9%` NoLiMa · `0%` RAMDocs conflicts · `59.4%` FRAMES | **`71.9%`** MultiHop (`178 ms`) · **`68.8%`** NoLiMa (`@1 37.5%`) · **`57.5%`** RAMDocs P (`9.7%` misinfo) · **`96.9%`** FRAMES (`99.2%` recall, `123 ms`) | Isolated temp vaults · zero LLM API keys · strict authorization & homonym guards | `python3 scripts/evaluate_lumimax_benchmarks.py --den-only --limit 32 --seed 42` |
| **End-to-End & Security Matrix** | — | **7 Ruby suites + 436+ Python tests + Node tests** | Dual secret scan, SSRF guard, fail-closed policy, rollback recovery | `python3 scripts/validate_upgrade.py --portable` |

Full acceptance reports: [`docs/memory-review-acceptance.md`](docs/memory-review-acceptance.md), [`docs/memory-review-followup-acceptance.md`](docs/memory-review-followup-acceptance.md), [`docs/den-architecture-and-retrieval.md`](docs/den-architecture-and-retrieval.md), and [`docs/den-benchmark-exploration-report.md`](docs/den-benchmark-exploration-report.md).

The [20-scenario A/B benchmark](docs/live-benchmark-report.md) covers guardrail recall, cross-agent access, Zone B isolation and superseded memories.

The [public dataset benchmark](docs/public-dataset-benchmark.md) covers `LongMemEval-Cleaned Oracle`, `LoCoMo`, `MultiHop-RAG`, `NoLiMa-32K`, `RAMDocs`, and `FRAMES`.

---

## Quickstart

```bash
# 1. Preview setup, then refresh the index, install the hook, and wire the clients
bin/agent-memory-cli init
bin/agent-memory-cli init --yes

# 2. Check the vault and client wiring with Python
bin/agent-memory-cli doctor

# 3. Recall a task-scoped context pack (works with codex, claude_code, antigravity, gemini_cli, workbuddy)
bin/agent-memory-mcp context-pack --task "debug fixture timeout" \
  --cwd "/work/example-project" --agent antigravity

# 4. Propose a durable learning (agent) → review & approve (human)
bin/agent-memory-mcp propose-write --title "Use loopback hostname in HTTP fixtures" \
  --type pitfall --body "Avoid reverse DNS lookups in local test servers." \
  --project example-project --agent gemini_cli
bin/agent-memory-cli proposals list
bin/agent-memory-cli proposals approve <proposal_id>
```

`init` detects Codex, Claude Code, Gemini CLI, Antigravity, WorkBuddy, and WorkBuddy AI. If it finds no clients, it selects all five setup profiles. Use `--agents codex,claude` to select specific clients. Existing client files are backed up once when they change. Obsidian setup is automatic when its vault settings or app are present. Use `--with-obsidian` or `--no-obsidian` to override detection. Run `doctor --portable --json` in CI to check the vault without local client or hook checks.

### WorkBuddy and WorkBuddy AI

Setup discovers `~/.workbuddy` and `~/.workbuddy-ai`. Set `WORKBUDDY_CONFIG_DIR` to use a different directory. Sync installs the managed rule, workflow skill, stdio MCP entry with `AGENT_MEMORY_BOUND_AGENT=workbuddy`, and `UserPromptSubmit` hook. The hook recalls task context and emits zero bytes on skips or failures.

```bash
bin/agent-memory-cli startup workbuddy-sync --backup
bin/agent-memory-cli startup workbuddy-check
bin/agent-memory-cli episodes normalize --file /path/to/session.jsonl
bin/agent-memory-cli episodes import --file /path/to/session.jsonl --format workbuddy --project example-project
```

`episodes import --format auto` also recognizes raw WorkBuddy logs. See the [WorkBuddy setup and import guide](docs/usage.md#workbuddy-and-workbuddy-ai).

### Capture from chat

Use Telegram, Feishu WebSocket, or personal WeChat ClawBot through OpenClaw to save links to the local review queue. WeChat can also retain long-form text and return a local extractive summary. See the [setup guide](docs/phone-gateway.md) and [implementation guide](docs/im-gateway-implementation.md).

### Starter guardrail packs

`multi-agent-guardrails` covers safe delegation, tool use, and review. `cross-platform-coding-pitfalls` covers desktop, database, and runtime pitfalls. Each pack includes six memories. Installing a pack copies its templates from `packs/` into `wiki/packs/<id>/`, refreshes recall, and shows a `pack:<id>` badge in the Obsidian console.

```bash
bin/agent-memory-cli packs list --json
bin/agent-memory-cli packs install multi-agent-guardrails
bin/agent-memory-cli packs install all
bin/agent-memory-cli packs remove multi-agent-guardrails
bin/agent-memory-cli init --yes --with-packs all
```

Use a comma-separated list of IDs with `init --with-packs` to select packs. Use `--force` on install only to replace a changed bundled note, or on remove to delete a pack directory with modified or additional files. Reinstalling unchanged notes leaves their files intact.

---

## Repository Layout

```text
AGENTS.md / CLAUDE.md / GEMINI.md   operating contracts for agents working on this repo
bin/                                agent-memory-mcp · agent-memory-cli · agent-memory-message-gateway
policies/                           fail-closed Policy Engine (permissions, sensitivity, export, budgets, staleness, inference)
agents/registry.md                  descriptive agent roster
profile/ · projects/ · wiki/        Zone A — curated canonical memory (edit the templates)
captures/ · sources/ · reports/     Zone B — raw captures, session evidence & Dreaming drafts
reports/workboard/                  Zone W — expiring task notes, deliveries, and receipts
inbox/                              proposals/ · needs-review/ · rejected/ · transactions/ (review gate)
exports/                            codex/ · claude/ · antigravity/ · gemini/ · workbuddy/ · hermes/ · openclaw/ (derived)
gateway/                            Telegram, Feishu WS & WeChat ClawBot (OpenClaw plugin) routing/rate limits
secrets/                            refs.yaml & devices.yaml (backend pointers only — zero secret values)
scripts/ · tests/ · evals/          7 phase suites, 276 regressions, public-boundary & review benchmarks
docs/                               usage, security-hardening, secret-manager-recipes, phone-gateway, upgrade reports
```

---

## Validate

```bash
python3 scripts/validate_upgrade.py --portable   # 7 phase suites + Python regressions + secret scan
python3 scripts/check_public_release.py          # public-distribution privacy boundary
node --test tests/test_openclaw_wechat.mjs tests/test_obsidian_plugin.cjs       # WeChat capture and Obsidian plugin tests
# Prefix LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 if your locale defaults to ASCII
```

## License

Agent Memory Hub is available under [AGPL-3.0-only](LICENSE). Separate
[commercial licensing](LICENSE-COMMERCIAL.md) is available. Contributions use
the [Contributor License Agreement](CONTRIBUTING.md#contributor-license-agreement-cla).
