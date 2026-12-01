# IM Gateway Implementation

[Setup and operation](phone-gateway.md) · [Command reference](usage.md#phone--message-gateway)

## Transport adapters

| Channel | Entry point | Delivery and response |
|---|---|---|
| Telegram | [`telegram-poll`](../bin/agent-memory-message-gateway) | Reads Bot API updates, advances the offset after handled deliveries, and sends replies through the Bot API. The poll offset persists locally. |
| Feishu | [`feishu-ws`](../bin/agent-memory-message-gateway) | Uses the Feishu Python SDK to receive `im.message.receive_v1`. The resident worker resumes queued captures on startup and sends the processing result to the original conversation. |
| WeChat | [`gateway/openclaw-wechat`](../gateway/openclaw-wechat/) → `wechat-event` | Tencent's `openclaw-weixin` channel receives paired ClawBot messages. The hook claims private messages before model dispatch, passes JSON to the local gateway over stdin, and returns its formatted reply through OpenClaw. |

The gateway resolves the platform and sender ID against
[`trusted-users.yaml`](../gateway/trusted-users.yaml) and a gitignored local
override. Each entry selects a project and allowed commands. The
[`rate-limits.yaml`](../gateway/rate-limits.yaml) per-user daily command caps
apply before dispatch. The audit stores the sender hash, text hash and length,
command status and capture ID.

The WeChat hook checks the channel and chat type and accepts the owner
identity from sender metadata or the direct conversation ID. The Python
entry point checks that identity again against the local allowlist. The
hook runs the gateway executable directly and uses bounded execution time
and response size. Tencent handles QR pairing and stores its credentials
in the local OpenClaw profile. Telegram and Feishu read credentials from
the [Keychain backend](secret-manager-recipes.md).

## Capture and review lifecycle

1. Each adapter normalizes the message and sends the selected command to
   the [gateway](../bin/agent-memory-message-gateway). A URL in a private
   message selects capture automatically. In Feishu, the parser also
   extracts hyperlink targets from rich-text posts.
2. Under a queue lock, the gateway checks the delivery identifier and
   canonical URL within the project. Repeated inputs can resolve to the
   same capture across channels. X and Twitter URLs for the same status
   share a key. WeChat knowledge text uses a whitespace-normalized text key
   while preserving the received body. Captures are written atomically as
   JSON under `captures/inbox/`.
3. [`agent-memory-mcp process-captures`](../bin/agent-memory-mcp) processes
   the queued record under a per-capture lock. Telegram bare URLs and
   WeChat captures run processing in the request path. Feishu's WebSocket
   adapter acknowledges the queue write and delegates fetch to its worker.
   Explicit Telegram `/save` queues for later processing.
4. URL capture fetches and extracts the body of a public article where
   available. The default fetch guard blocks private network targets.
   Successful bodies go to `sources/web/`; plain text goes to
   `sources/conversations/`. The processor writes a linked knowledge note
   under `inbox/needs-review/` and updates the derived index.
5. A blocked or failed fetch retains the URL and note. `/retry` processes the
   same capture and reuses its reserved source ID. `/review` shows up to three
   due links or WeChat knowledge texts in the project. Marking a capture read,
   deferred or archived changes the review queue. Formal promotion uses the
   separate approval flow described in [the repository rules](../AGENTS.md).

Feishu can send a non-empty, opt-in weekly digest from Monday at 09:00
Asia/Shanghai, or when the gateway next runs that week. The worker tracks the
last successful send per user and project. `weekly_review` defaults to off
in the [local example](../gateway/trusted-users.local.example.yaml).

## WeChat long text and receipts

- The WeChat adapter accepts up to 24,000 characters per message. Automatic
  text capture checks overall length and looks for several distinct,
  explanatory sentences or structured points. `/save <text>` is the manual
  path for a short note. Long prose can include a reference URL and still be
  treated as text. A message led by a URL uses link capture.
- [`memory_capture_summary.py`](../scripts/memory_capture_summary.py) ranks
  sentences from the fetched article or received text by their relevance to
  the title, repeated topic terms and explanatory content. It selects a
  short overview and up to three distinct points. Code blocks and common
  page boilerplate are omitted from the summary while code is retained in
  the source.
- A successful WeChat receipt shows the title and available summary. When
  the body is unavailable the reply reports URL-only capture and invites the
  user to send readable text. Receipt extraction runs locally. Feishu and
  Telegram provide capture status with an identifier.

## Verification

```bash
python3 scripts/validate_upgrade.py --portable
node --test tests/test_openclaw_wechat.mjs
```

`--portable` is intended for a development clone. The
[Python gateway regressions](../tests/test_feishu_bookmarks.py) cover private
receipt handling, cross-channel deduplication, review operations, retries and
source retention. The [OpenClaw hook tests](../tests/test_openclaw_wechat.mjs)
cover channel selection, sender metadata, group handling and gateway errors.
For live credentials and chat delivery, use the
[private-chat smoke checks](phone-gateway.md#verify-and-troubleshoot).
