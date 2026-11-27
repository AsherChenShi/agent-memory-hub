# Phone / Message Gateway Setup

How to connect a phone to the Memory Hub for lightweight capture and query.
Command reference is in [`usage.md`](usage.md).

## Telegram (simplest — no public internet exposure)

For personal local use, Telegram polling is the simplest path because it does
not require exposing your Mac to the public internet.

1. On your phone, open Telegram and create a bot with `@BotFather`.
2. Store the bot credential in macOS Keychain (not env, not a file):

   ```bash
   bin/agent-memory-cli secrets set telegram_bot_token   # hidden prompt
   bin/agent-memory-cli secrets check                    # verify it's readable
   ```

   The gateway reads the token from Keychain at use time and fails closed if it
   is missing. See `secrets/refs.yaml` and [`secret-manager-recipes.md`](secret-manager-recipes.md).

3. Send `/start` to your new bot from your phone.
4. On your Mac, get your Telegram numeric user ID (read the token from Keychain
   for the one-off call):

   ```bash
   TOKEN=$(security find-generic-password -s agent-memory.telegram -a bot-token -w)
   curl "https://api.telegram.org/bot$TOKEN/getUpdates"
   ```

   Find `message.from.id` in the response.

5. Create a local trusted-user override (gitignored):

   ```bash
   cp gateway/trusted-users.local.example.yaml gateway/trusted-users.local.yaml
   ```

   Replace `sender_id` with your real `message.from.id`.

6. Start the gateway:

   ```bash
   bin/agent-memory-message-gateway telegram-poll --loop
   ```

7. On your phone, send commands to the bot:

   ```text
   /ask SQLite FTS5 怎么用在个人记忆检索里？
   /search agent memory
   /context 继续实现手机入口优化
   https://example.com/article 这篇之后整理进记忆
   /save https://example.com/article 这篇之后整理进记忆
   /status cap_YYYYMMDDTHHMMSS_xxxxxxxx
   /retry cap_YYYYMMDDTHHMMSS_xxxxxxxx
   /report today
   ```

   A direct private Telegram message containing a URL is treated as a
   save-and-process capture. `/retry` re-queues a capture whose fetch was
   blocked or failed (e.g. a WeChat verification page) and processes it again.
   `/report [today|YYYY-MM-DD]` returns a deterministic summary of that day's
   captures (counts by status/fetch plus the entries) — no LLM involved.

## Run as a resident service (launchd)

A gateway that only runs while a terminal is open is not a low-friction entry.
Optionally customize the example before installing it. Replace every
`/path/to/agent-memory-hub` with your checkout and configure your Keychain
references and trusted sender IDs locally. Nothing starts on clone:

```bash
mkdir -p ~/Library/LaunchAgents
cp scripts/launchd/com.agent-memory.telegram-gateway.plist.example ~/Library/LaunchAgents/com.agent-memory.telegram-gateway.plist
# Edit the copied plist paths before running the next command.
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.agent-memory.telegram-gateway.plist
```

Manage it with:

```bash
launchctl kickstart -k gui/$(id -u)/com.agent-memory.telegram-gateway   # restart now
launchctl bootout   gui/$(id -u)/com.agent-memory.telegram-gateway     # stop + unload
# Configure StandardErrorPath in your local plist if file logging is desired.
```

Operational notes:

- **Keychain**: the agent runs in your user session, so the login Keychain is
  normally unlocked. If it is locked, the gateway exits fail-closed
  (`SECRET_BACKEND_LOCKED`) and launchd retries at most once per 60 s
  (`ThrottleInterval`) — no hot loop, no silent env fallback.
- **Network blips** don't kill the loop: transient poll errors are logged to
  `logs/telegram-gateway.err.log` and retried. A message that fails to process
  never blocks the Telegram offset (no poison-message loop).
- **WeChat helper**: the plist puts `~/.local/bin` on `PATH` so
  `wechat-article-to-markdown` is found for `mp.weixin.qq.com` links.
- `scripts/doctor.sh` checks that the process is running and the agent is loaded.

## Feishu (WebSocket long connection — no public exposure)

Feishu is connected through the open-platform **long-connection** mode
(`feishu-ws`), which receives events over an outbound WebSocket — no public
HTTPS callback, same posture as Telegram polling. (The older `serve-webhook`
path still exists for webhook-style deployments.)

1. Create a custom app at <https://open.feishu.cn>; enable the bot capability
   and subscribe to the `im.message.receive_v1` event with **长连接** (long
   connection) as the delivery mode. Grant `im:message` scopes.
2. Install the SDK the gateway loads lazily (only needed for `feishu-ws`):

   ```bash
   python3 -m pip install --user lark-oapi
   ```

3. Store credentials in Keychain (never in the repo):

   ```bash
   bin/agent-memory-cli secrets set feishu_app_id
   bin/agent-memory-cli secrets set feishu_app_secret
   ```

4. Add your Feishu `open_id` to `gateway/trusted-users.local.yaml`
   (platform: `feishu`). Untrusted senders are ignored silently.
5. Start the resident connection:

   ```bash
   bin/agent-memory-message-gateway feishu-ws
   ```

Events flow through the same `normalize_feishu → handle_command` path as
`feishu-event`, so trusted users, per-command permissions, and rate limits
apply unchanged. To run it under launchd, clone the Telegram plist and swap
the `ProgramArguments` for `feishu-ws`.

Repeated deliveries and repeated URLs share one capture within a project.
Use `/review`, `/review read <capture_id>`, `/review later <capture_id>`, and
`/review archive <capture_id>` to work through saved links, or set
`weekly_review: true` on your allowlist entry for a weekly digest.

## Personal WeChat (ClawBot via OpenClaw)

Use a dedicated OpenClaw profile with Tencent's
[official WeChat channel](https://github.com/Tencent/openclaw-weixin). Load
`gateway/openclaw-wechat` as an OpenClaw plugin, enable
`agent-memory-wechat-capture`, and point `gatewayPath` to your local checkout's
`bin/agent-memory-message-gateway`. Add the paired sender ID to
`gateway/trusted-users.local.yaml` (see the example template). Run the hook
tests with `node --test tests/test_openclaw_wechat.mjs`.
