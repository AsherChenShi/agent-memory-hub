# Usage / Command Reference

Deep command reference for the Memory Hub. For the high-level map see
[`/AGENTS.md`](../AGENTS.md); for phase status see the implementation plan under
`docs/`.

## Index & query (read-only Memory Hub)

- `memory.search`, `memory.get`, `memory.context_pack`, `memory.answer`
- SQLite FTS5 indexing with file hash / mtime refresh
- Policy filtering by agent, scope, status, sensitivity, and visibility
- Registered as `agent_memory` MCP server across Codex, Claude Code, Antigravity, and Gemini CLI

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

## Phone / message gateway

`agent-memory-message-gateway` normalizes local, Telegram, and Feishu messages
into one command model. Query commands (`/ask`, `/search`, `/context`) hit the
read-only Hub; `/save` writes a pending capture into `captures/inbox/`;
`/status` reports queued captures; `/retry <capture_id>` re-queues a
blocked/failed capture and processes it again; `/report [today|YYYY-MM-DD]`
returns a deterministic daily capture summary; `/write` queues a placeholder.
Access is limited by `gateway/trusted-users.yaml`; routing is documented in
`gateway/command-routes.yaml`; per-user/command/day caps come from
`gateway/rate-limits.yaml`. Redacted audit only is written to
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

Resident service install (launchd) and the Feishu long-connection setup are in
[`phone-gateway.md`](phone-gateway.md).

Connection setup (Telegram / Feishu) is in [`phone-gateway.md`](phone-gateway.md).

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
Claude Code, Gemini CLI, and Antigravity. Read-only; safe to run anytime.

```bash
scripts/doctor.sh
```
