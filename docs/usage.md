# Usage / Command Reference

Deep command reference for the Memory Hub. For the high-level map see
[`/AGENTS.md`](../AGENTS.md) and the [implementation map](implementation-map.md).

## Workspace registration

V1.2 enables Clean Core by default. To bind a known workspace, run
`python3 scripts/memory_workspace.py register /work/example-project --project example-project --by operator`.
Check the mapping with `python3 scripts/memory_workspace.py preview /work/example-project`.
Use `serve /work/example-project` on the same script for a dedicated MCP process.

For automatic registration, set `AMH_AUTO_REGISTER=1` before the first registry is
created. For an existing `indexes/projects.local.json`, set its top-level
`auto_register` to `true` and list excluded absolute directories under
`ignored_roots`. Only pass trusted workspace paths. A qualifying Git root may
be registered on first search or context pack. Strict reads and web previews
leave the registry unchanged. Conflicting bindings are rejected. If a pack
reports `rules_incomplete`, stop and check the reason before retrying.

## Index & query (read-only Memory Hub)

- `memory.search`, `memory.get`, `memory.context_pack`, `memory.answer`
- SQLite FTS5 indexing with file hash / mtime refresh
- Policy filtering by agent, scope, status, sensitivity, and visibility
- Registered as `agent_memory` MCP server across Codex, Claude Code, Antigravity, Gemini CLI, WorkBuddy, and WorkBuddy AI

```bash
bin/agent-memory-mcp index
bin/agent-memory-mcp search "SQLite FTS5" --agent codex
bin/agent-memory-mcp get project_example_rules --agent codex
bin/agent-memory-mcp context-pack --task "Update AI Security architecture docs" \
  --cwd "/work/example-project" --agent codex
bin/agent-memory-mcp answer "SQLite FTS5" --agent codex
```

`context-pack --task-type` selects a budget template from
`policies/context-pack-templates.yaml` (e.g. `debug_production` weights pitfalls
highest); the type is inferred from the task when omitted.

## WorkBuddy and WorkBuddy AI

WorkBuddy 5.9.3 uses `~/.workbuddy`. WorkBuddy AI 5.7.6 uses `~/.workbuddy-ai`.
The Hub uses `WORKBUDDY_CONFIG_DIR` when set. Otherwise it uses every existing
default directory. If neither exists, it plans `~/.workbuddy`. When both apps
are installed in `/Applications`, it plans both directories for a fresh setup.
Use `--home` to point setup and checks at an isolated home.

```bash
bin/agent-memory-cli init --agents workbuddy --no-obsidian --dry-run
bin/agent-memory-cli startup workbuddy-sync --backup
bin/agent-memory-cli startup workbuddy-check
bin/agent-memory-cli doctor
```

`init --agents workbuddy --yes` installs the same bundle with backups.
`startup sync/check --agent workbuddy` includes the full bundle, as does
`--agent all`. The installed rule lives in `rules/agent-memory.md`; WorkBuddy
can still load your own `CODEBUDDY.md`. Sync installs the skill and the
`UserPromptSubmit` hook, merges the hook into `settings.json`, and updates the
Hub server entry in `mcp.json` and any existing `.mcp.json`. Backups retain
the first pre-sync version of an edited file. Doctor checks each active root
and verifies the stdio handshake and agent binding.

Reload the client after sync. The MCP server defaults to the shared
`workbuddy` identity and rejects requests for another agent. The hook runs
local recall with a seven-second timeout and injects a pack only when it adds
new source IDs. The cache contains a prompt hash and source IDs, with no raw
prompt text. Skips and failures emit zero bytes, as required by WorkBuddy AI 5.7.6.

### Harvest local agent episodes

`bin/agent-memory-cli episodes harvest --limit 8` processes up to eight changed files
per host across Antigravity, Codex, Claude Code, WorkBuddy and WorkBuddy AI. Omit
`--limit` to process the full backlog. The collector records local file offsets and
detects replacements. `episodes harvest-status` reports counts and project attribution.
Normalized events and cursors are owner-readable local runtime files. Imported text
preserves technical detail. Rows with detected credentials stay in the host log.
`system_prompt` events carry a SHA-256 content hash. MCP episode retrieval exposes
references for harvested events.

`bin/agent-memory-cli dream plan-local` writes review drafts from failed commands and
their successful retries or repeated user decisions. Every change cites episode events.
The command prints counts and run IDs. Use `dream show <run_id>` to review locally.
The native model receives only separately authorized evidence.

### Semantic graph and procedural exports

Proposals and approved cards receive `entities` and `relations` in frontmatter.
The extractor combines reviewed declarations with normalized concepts from project
metadata, tags, headings and text. Derived records carry `inferred: true`.
Revisions recompute these records from the reviewed Markdown. The derived SQLite
index holds the same metadata for legacy cards and source evidence. The backfill
leaves the Markdown files intact.

A relation has `to`, `relation_type`, optional `from` (the current card by default),
and evidence card IDs and references. A `#body-Ln` reference counts lines from the
start of the Markdown body, below frontmatter. Entity endpoints use canonical
names or declared IDs. Predicates include `belongs_to`, `part_of`, `depends_on`,
`mitigates`, `implements` and `replaces`. In the Web console, select **语义层 · 实体关系**
for the concept graph. Select a concept to open its evidence layer and choose a
card to inspect. Source-derived relations are inferences with source anchors.

Procedure cards can include `trigger`, ordered `steps`, `script_entry`, and
`verify_cmd`. `bin/agent-memory-cli hygiene skill-candidates` combines deduplicated
recall counts, verified feedback, and attributable execution outcomes. A
promotion candidate needs at least three recalls and two verified helpful
signals. Misleading feedback or an attributable unresolved failure goes to
revision review.

`bin/agent-memory-cli hygiene export-skill <id>` compiles an active procedure to
`exports/skills/<name>/SKILL.md`. Use `--out <directory>` for an explicit destination
or `--name <slug>` to choose the skill name. Exports are reviewable local files.
The exporter renders procedures and verification commands as text.

### Offline hybrid retrieval

Search and task-specific context sections use BM25 plus multilingual E5 cosine
neighbors, merged by reciprocal ranks with bounded, existing feedback and
staleness signals. Search and context packs accept `retrieval: "lexical"`
(`--retrieval lexical` on MCP CLI) to reproduce BM25. Lexical mode also covers
historical and delegated reads and serves as a fallback when the runtime is absent.
Vectors cover active, non-secret canonical Markdown. Normal access rules still
apply before vector ranking. Context simulations reuse existing vectors read-only.

Install the optional runtime from the vault root. Setup downloads only the Python
dependencies, tokenizer and published ONNX model. Inference runs locally over a
private subprocess channel.

```bash
uv venv --python 3.12 indexes/vectors/.venv
uv pip install --python indexes/vectors/.venv/bin/python 'onnxruntime==1.23.2' 'tokenizers==0.22.2' 'numpy==2.4.3'
assets=indexes/vectors/multilingual-e5-small
model_revision=761b726dd34fb83930e26aab4e9ac3899aa1fa78
model_url="https://huggingface.co/Xenova/multilingual-e5-small/resolve/$model_revision"
mkdir -p "$assets"
curl -fLSs "$model_url/onnx/model_quantized.onnx" -o "$assets/model.onnx"
curl -fLSs "$model_url/tokenizer.json" -o "$assets/tokenizer.json"
printf '%s  %s\n' f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193 "$assets/model.onnx" \
  0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39 "$assets/tokenizer.json" | shasum -a 256 -c
bin/agent-memory-cli index embeddings
bin/agent-memory-cli index status
bin/agent-memory-mcp search "大模型安全防护" --explain --no-record-log
```

`index embeddings` reports how many passages were computed. Subsequent runs reuse
vectors for unchanged passages. `index status` and the Web bootstrap report
local availability and current coverage. SQLite and the optional runtime assets
stay under ignored paths in `indexes/`. [Model card](https://huggingface.co/intfloat/multilingual-e5-small)

### Import a selected WorkBuddy session

```bash
bin/agent-memory-cli episodes normalize --file /path/to/session.jsonl --out /path/to/normalized.jsonl
bin/agent-memory-cli episodes import --file /path/to/session.jsonl --format workbuddy --project example-project
```

Omit `--out` to print normalized JSONL. Import defaults to `--format auto`, which
accepts Hub-normalized JSONL and recognizes raw WorkBuddy logs. Use
`--format normalized` to require the Hub format. The converter preserves text,
attachment metadata, and paired tool results, skips internal events and orphan
results, and writes timestamps in UTC. ISO timestamps without an offset are
interpreted as UTC. The session ID comes from the log or the filename and the
working directory comes from the log when present.

Import checks the size and scans content for secrets before writing immutable,
local-private evidence under `sources/conversations/<project>/`. Normalized
output files also contain transcript content, so keep them in a private location.
Imported episodes remain evidence under the existing review process.

## Phone / message gateway

`agent-memory-message-gateway` routes local, Telegram, Feishu and WeChat
messages. Each user entry enables commands through its `permissions` list.

| Command | Action |
|---|---|
| `/ask`, `/search`, `/context` | Query the Hub from Telegram or the local CLI. |
| `/save <url or text>` | Save a capture. A bare private-chat article URL also triggers processing. WeChat also processes qualifying long text and explicit text saves. |
| `/status <capture_id>`, `/retry <capture_id>` | Check a capture or retry its processing. |
| `/review`, `/review read\|later\|archive <capture_id>` | Review up to three due items or mark a capture read, deferred or archived. |
| `/report [today\|YYYY-MM-DD]` | Show daily capture counts and entries where the command is enabled. |
| `/write <topic>` | Return the writing workflow placeholder where enabled. |

The allowlist uses `gateway/trusted-users.yaml` and the gitignored
`gateway/trusted-users.local.yaml`. See `gateway/command-routes.yaml` for
routes and `gateway/rate-limits.yaml` for per-user daily command caps.
The gateway writes audit metadata to the gitignored `logs/gateway-audit.ndjson`.

```bash
bin/agent-memory-message-gateway local --sender-id local_test --text "/ask SQLite FTS5"
bin/agent-memory-message-gateway local --sender-id local_test --text "/save https://example.com note"
bin/agent-memory-message-gateway telegram-update --json /path/to/telegram-update.json
bin/agent-memory-message-gateway telegram-poll --loop
bin/agent-memory-message-gateway feishu-event --json /path/to/feishu-event.json
bin/agent-memory-message-gateway feishu-ws
bin/agent-memory-message-gateway wechat-event --json /path/to/private-wechat-event.json
bin/agent-memory-message-gateway serve-webhook --host 127.0.0.1 --port 8787
```

See the [three-channel setup guide](phone-gateway.md) for channel-specific
permissions, connection and troubleshooting, and the
[IM implementation](im-gateway-implementation.md) for message processing.

## Capture (links & text → reviewable source)

`memory.capture_link` fetches `http/https` HTML, extracts readable text,
converts to Markdown, and stores it as proposed source/evidence.
`memory.capture_text` stores user-provided text. `memory.process_captures`
processes queued files from `captures/inbox/`. Captured sources land in
`sources/web/` or `sources/conversations/`; review nodes in
`inbox/needs-review/`. `indexes/source-index.json` is a derived local index
(gitignored).

Captured content is never promoted to hard rules or project rules
automatically. Fetching blocks local/private network targets by default; use
`--allow-private-fetch` only for trusted local tests, or `--no-fetch` to store
just the URL and note.

```bash
bin/agent-memory-mcp capture-link "https://example.com/article" --note "Read later" --project example-project
bin/agent-memory-mcp capture-link "https://example.com/article" --note "Read later" --project example-project --no-fetch
bin/agent-memory-mcp capture-text "A useful note to review later" --project example-project
bin/agent-memory-mcp process-captures --limit 20
bin/agent-memory-mcp process-captures --capture-id cap_YYYYMMDDTHHMMSS_xxxxxxxx
```

### WeChat Official Account links

`mp.weixin.qq.com` links can arrive through any IM channel. Personal WeChat
ClawBot itself is a separate transport described in the
[WeChat setup](phone-gateway.md#personal-wechat-clawbot-via-openclaw).

`mp.weixin.qq.com` links can use the optional
[`wechat-article-to-markdown`](https://github.com/jackwener/wechat-article-to-markdown)
helper, installed outside this repo:

```bash
uv tool install wechat-article-to-markdown
# or
pipx install wechat-article-to-markdown
```

When available, `capture-link` uses its Camoufox-based fetcher before the plain
HTTP fallback. The Hub stores only the extracted Markdown — no browser cookies,
tokens, or helper debug HTML. If WeChat returns a verification page, the capture
is saved as URL-only evidence with `fetch_status: blocked`.

## Review proposals (dedup / conflict hint)

`proposals list` and `proposals approve` surface the active memories most
textually similar to a proposal (FTS bm25), so you can merge, supersede, or
reject a near-copy instead of promoting it. The hint is read-only and advisory —
it never blocks or changes the write. Use `--no-similar` to skip it.

```bash
agent-memory-cli proposals list                  # each item carries similar[]
agent-memory-cli proposals approve <id>           # human approve; stamps approved_by=user
agent-memory-cli proposals approve <id> --by codex:auto --expected-sha256 <hash>
agent-memory-cli proposals reject <id> --reason "duplicate of wiki/..."
```

The normalized `revision_sha256` comes from `propose-write` or `proposals list`.
`--expected-sha256` optionally pins the reviewed revision. Existing
`--if-revision` callers still pin the exact file bytes. Global, cross-project,
rule, tainted, and flagged proposals require human approval.
See [Security Architecture v2](security-architecture.md).

Pass the same `session_key` and project or `cwd` to `memory.get` and
`memory.propose_write`. For external reads, the server links the sources for two
hours. Explicit external `evidence_refs` or `captured_from` also produce a T2
candidate. Human approval promotes the distilled summary to T1 and retains its
lineage. A supplied `cwd` must resolve to the claimed project for auto-approval.

`--by` records the approver identity in `approved_by` (default `user`). An agent
that auto-approves under **Constrained Auto-Approve** (see `AGENTS.md`) MUST pass
`<agent>:auto` so the audit trail does not falsely read as a human approval.

## Hygiene (staleness)

`hygiene stale` lists active memories past the threshold resolved from
`policies/staleness-thresholds.yaml` (the same advisory signal `context_pack`
and `search` attach). It is read-only and **never** auto-changes status — for
each item, re-validate (bump `last_validated_at`), supersede, or deprecate it.

```bash
agent-memory-cli hygiene stale                    # active memories only
agent-memory-cli hygiene stale --status all --json
```

### Recall feedback

`context_pack` returns `recall_id` in its JSON metadata. Auto-recall also shows it
in the injected metadata line. Pass it to `memory.feedback` with the memory ID,
verdict and execution evidence. A ticket is valid for 24 hours and binds the
agent, project and eligible returned items. Supply the pack's project explicitly
when voting on a global item from a project pack. Pass the same session key
across recall and get when you have one.

Legacy votes remain rate-limited and deduplicated by session or UTC day. Set
`strict_recall: true`, use `--strict-recall`, or configure
`AGENT_MEMORY_STRICT_RECALL=1` to require a ticket. Invalid supplied tickets
always fail. Negative feedback on T0 rules raises `review_required` without
changing ranking or automatic rule inclusion.

```sh
agent-memory-cli hygiene feedback MEMORY_ID --misleading
agent-memory-mcp feedback MEMORY_ID helpful --evidence "Verified in the test run" \
  --project PROJECT --recall-id RECALL_ID
agent-memory-cli hygiene metrics --json
agent-memory-cli hygiene auto-feedback --project PROJECT --json
agent-memory-cli hygiene auto-feedback --project PROJECT --apply --if-preview PREVIEW_REVISION
```

Episode attribution requires an eligible earlier recall, an explicit memory ID, and a paired tool result with a recorded exit code. Preview lists attribution evidence, and apply adds the deduplicated votes. The Obsidian Health & Maintenance tab shows automatic evidence, provides human override buttons, and lists factual memories with at least ten exposures and no positive feedback or deep reads.

## Session checkpoint / resume

Persist scope + open threads at session end and recall them at the next start.
Checkpoints are local operational state under `reports/sessions/` (gitignored —
never committed, never promoted to `wiki/`).

```bash
agent-memory-cli session resume                   # show the latest checkpoint
agent-memory-cli session checkpoint \
  --scope "what this session covered" \
  --thread "an unfinished thread" --next "a concrete next step" --note "..."
```

## Publish and acknowledge a task handoff

Post a project note using `memory.task_post`. Link the original episode event
IDs from the active, approved project decision under `wiki/decisions/`.
The local operator publishes one task note and one decision to a registered
recipient:

```bash
agent-memory-cli workboard handoff-publish TASK_ID \
  --entry ENTRY_ID --decision DECISION_ID --recipient gemini
agent-memory-cli workboard handoff-status TASK_ID
```

The publish response contains a short-lived bearer grant. Deliver it privately
to the intended recipient. Possession of the grant authorizes access to one
delivery for the named recipient. The grant does not authenticate a Google
account, enable ordinary workboard writes, or grant access to other memory.
The server stores only its hash. Republishing a task invalidates its old grant.
The Gemini app can receive explicitly published public items through this
interface. Project-public items require a recipient already authorized for
project scope and this sensitivity. Private and confidential items are excluded.

The recipient calls `memory.handoff_read` with `task_id`, `recipient`, and
`grant`. The response includes a SHA-256 delivery version over the actual
payload, including the note, decision and original evidence, and the exact
evidence hash map. After reviewing it, call `memory.handoff_ack` with the same
grant and both returned fields, `delivery_version` and `evidence_hashes`. The
Hub requires a successful read first, rejects mismatches or changed sources,
and records an idempotent, timestamped receipt. The underlying Git commit can
stay the same when an uncommitted source change invalidates a delivery.
`handoff-status` shows publication, delivery, and receipt timestamps and never
returns the grant. For a local terminal workflow, `workboard handoff-read` and
`workboard handoff-ack` accept the same JSON request on stdin.

Existing MCP reads keep human-readable text first. `memory.context_pack` also
returns a JSON block with `memory_version` and `content_sha256`;
`memory.episodes_get` includes event provenance and `content_hash` in its
second block when the original text is available.

## Startup & client wiring

Managed startup rules (`docs/startup/*.md` → `exports/<agent>/...`) and local
client wiring for Codex, Gemini CLI, and Antigravity:

```bash
agent-memory-cli startup check --agent all        # check Codex, Gemini CLI, and Antigravity startup sections
agent-memory-cli startup sync --agent gemini      # sync managed section in ~/.gemini/GEMINI.md
agent-memory-cli startup gemini-mcp-sync          # merge mcpServers.agent_memory into ~/.gemini/settings.json
agent-memory-cli startup plugin-sync              # sync ~/.gemini/config/plugins/agent-memory/ (MCP + rules + skill)
agent-memory-cli startup plugin-check             # verify the Antigravity global plugin bundle
```

## Doctor

`scripts/doctor.sh` checks the toolchain, repo layout, index freshness, and the
pre-commit hook, then prints ready-to-paste MCP registration snippets for Codex,
Claude Code, Gemini CLI, and Antigravity. Read-only; safe to run anytime.

```bash
scripts/doctor.sh
```
