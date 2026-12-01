# Usage / Command Reference

Deep command reference for the Memory Hub. For the high-level map see
[`/AGENTS.md`](../AGENTS.md); for phase status see the implementation plan under
`docs/`.

## Index & query (read-only Memory Hub)

- `memory.search`, `memory.get`, `memory.context_pack`, `memory.answer`
- SQLite FTS5 indexing with file hash / mtime refresh
- Policy filtering by agent, scope, status, sensitivity, and visibility
- Registered as `agent_memory` across Codex, Claude Code, Antigravity, Gemini CLI,
  WorkBuddy, and WorkBuddy AI

```bash
bin/agent-memory-mcp index
bin/agent-memory-mcp search "SQLite FTS5" --agent codex
bin/agent-memory-mcp get project_example_rules --agent codex
bin/agent-memory-mcp context-pack --task "Update Example Project architecture docs" \
  --cwd "/work/example-project" --agent codex
bin/agent-memory-mcp answer "SQLite FTS5" --agent codex
```

`context-pack --task-type` selects a budget template from
`policies/context-pack-templates.yaml` (e.g. `debug_production` weights pitfalls
highest); the type is inferred from the task when omitted.

## WorkBuddy and WorkBuddy AI

The default configuration directories are `~/.workbuddy` for WorkBuddy and
`~/.workbuddy-ai` for WorkBuddy AI.
The Hub uses `WORKBUDDY_CONFIG_DIR` when set. Otherwise it uses every existing
default directory. For a fresh setup it uses both directories if both apps
are installed in `/Applications`, and `~/.workbuddy` by default. To isolate
setup and checks, unset `WORKBUDDY_CONFIG_DIR` and pass `--home`.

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
`workbuddy` identity via `AGENT_MEMORY_DEFAULT_AGENT=workbuddy`. The
`AGENT_MEMORY_BOUND_AGENT=workbuddy` setting rejects calls for another agent.
The hook runs local recall with a seven-second timeout and injects a pack only
when it adds new source IDs. The cache contains a prompt hash and source IDs.
Skips and failures emit zero bytes.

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

See the [startup rules](startup/workbuddy.md) and [workflow skill](startup/workbuddy-skill.md).

## Phone / message gateway

`agent-memory-message-gateway` normalizes local, Telegram, Feishu, and WeChat ClawBot messages
into one command model. Query commands (`/ask`, `/search`, `/context`) hit the
read-only Hub; `/save` writes a pending capture into `captures/inbox/`;
`/status` reports queued captures; `/retry <capture_id>` re-queues a
blocked/failed capture and processes it again; `/report [today|YYYY-MM-DD]`
returns a deterministic daily capture summary; `/write` queues a placeholder.
The public allowlist is `gateway/trusted-users.yaml`. Set your own sender IDs
in the gitignored `gateway/trusted-users.local.yaml`. See
`gateway/command-routes.yaml` for routing and `gateway/rate-limits.yaml` for
per-user daily command caps. Redacted gateway audit records go to
`logs/gateway-audit.ndjson` (gitignored).

```bash
bin/agent-memory-message-gateway local --sender-id local_test --text "/ask SQLite FTS5"
bin/agent-memory-message-gateway local --sender-id local_test --text "/save https://example.com note"
bin/agent-memory-message-gateway telegram-update --json /path/to/telegram-update.json
bin/agent-memory-message-gateway telegram-poll --loop
bin/agent-memory-message-gateway feishu-event --json /path/to/feishu-event.json
bin/agent-memory-message-gateway feishu-ws
bin/agent-memory-message-gateway serve-webhook --host 127.0.0.1 --port 8787
```

See the [Telegram, Feishu and WeChat ClawBot setup](phone-gateway.md) and the
[gateway implementation guide](im-gateway-implementation.md).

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
agent-memory-cli proposals approve <id> --by codex:auto   # agent self-approve (Constrained Auto-Approve)
agent-memory-cli proposals reject <id> --reason "duplicate of wiki/..."
```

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
client wiring for Codex, Claude Code, Gemini CLI, Antigravity, and WorkBuddy:

```bash
agent-memory-cli startup check --agent all        # check all supported clients
agent-memory-cli startup sync --agent gemini      # sync managed section in ~/.gemini/GEMINI.md
agent-memory-cli startup gemini-mcp-sync          # merge mcpServers.agent_memory into ~/.gemini/settings.json
agent-memory-cli startup plugin-sync              # sync ~/.gemini/config/plugins/agent-memory/ (MCP + rules + skill)
agent-memory-cli startup plugin-check             # verify the Antigravity global plugin bundle
agent-memory-cli startup workbuddy-sync --backup   # sync WorkBuddy and WorkBuddy AI roots
agent-memory-cli startup workbuddy-check           # check the installed WorkBuddy bundles
```

## Cross-platform secrets (`SecretBackend`)

`secrets/refs.yaml` stores pointer metadata only (never plaintext values).
Override the active provider on macOS, Linux, Windows, or CI via
`AGENT_MEMORY_SECRET_BACKEND` (`macos-keychain`, `linux-libsecret`,
`1password-cli`, or explicit `isolated-env` with `AGENT_MEMORY_ALLOW_ENV_SECRETS=1`):

```bash
agent-memory-cli secrets check
agent-memory-cli secrets set telegram_bot_token
agent-memory-cli secrets rotate telegram_bot_token
```

## Doctor

`scripts/doctor.sh` checks the toolchain, repo layout, index freshness, and the
pre-commit hook, then prints ready-to-paste MCP registration snippets for Codex,
Claude Code, Gemini CLI, Antigravity, and WorkBuddy. The check is read-only.

```bash
scripts/doctor.sh
```
