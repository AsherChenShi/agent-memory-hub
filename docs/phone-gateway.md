# IM Gateway Setup

Connect Telegram, Feishu or personal WeChat to the same local capture store.
See the [command reference](usage.md#phone--message-gateway) and
[implementation guide](im-gateway-implementation.md) for details.

| Channel | Run on the Mac | Private-chat input | Response |
|---|---|---|---|
| Telegram | `telegram-poll --loop` | URLs, `/save`, queries and capture commands | Capture status or query result |
| Feishu | `feishu-ws` | Plain links and rich-text hyperlinks | Queued confirmation followed by a fetch result |
| Personal WeChat | Dedicated OpenClaw gateway with the capture hook | URLs, knowledge-rich long text or `/save <text>` | Title, short summary and up to three key points |

### Shared configuration

From the repo root, create the local allowlist if it does not already exist.

```bash
test -f gateway/trusted-users.local.yaml || \
  cp gateway/trusted-users.local.example.yaml gateway/trusted-users.local.yaml
```

Edit the entry for each channel using its real sender ID. Match
`default_project` across entries that should share a collection. Feishu and
WeChat examples include `review`; add that permission to the Telegram entry
if it should participate in review. Ordinary Telegram usage works with its
existing project and permissions. The local allowlist, Keychain values, and
OpenClaw pairing state stay on the Mac.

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
4. Before starting the poll loop, use the [Telegram Bot API
   `getUpdates`](https://core.telegram.org/bots/api#getupdates) to look up
   `message.from.id` from your `/start` message. This local example prints
   only the numeric sender IDs.

   ```bash
   python3 - <<'PY'
   import json
   import subprocess
   import urllib.request

   token = subprocess.check_output(
       ["security", "find-generic-password", "-s", "agent-memory.telegram",
        "-a", "bot-token", "-w"], text=True
   ).strip()
   endpoint = f"https://api.telegram.org/bot{token}/getUpdates"
   with urllib.request.urlopen(endpoint, timeout=15) as response:
       for update in json.load(response)["result"]:
           sender = update.get("message", {}).get("from")
           if sender:
               print(sender["id"])
   PY
   ```

5. Set `sender_id` on the `telegram` entry in your local allowlist.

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

   A bare URL in private chat is saved and processed immediately. An explicit
   Telegram `/save` queues the capture for processing. `/retry` re-queues a capture whose fetch was
   blocked or failed (e.g. a WeChat verification page) and processes it again.
   `/report [today|YYYY-MM-DD]` returns a deterministic summary of that day's
   captures (counts by status/fetch plus the entries) — no LLM involved.

## Run Telegram as a resident service (launchd)

Install a LaunchAgent to start Telegram at login and restart it on failure.

```bash
mkdir -p ~/Library/LaunchAgents
cp scripts/launchd/com.agent-memory.telegram-gateway.plist.example \
  ~/Library/LaunchAgents/com.agent-memory.telegram-gateway.plist
open -e ~/Library/LaunchAgents/com.agent-memory.telegram-gateway.plist
```

Replace `/path/to/agent-memory-hub` in `ProgramArguments` and
`WorkingDirectory` with your checkout path. If you add file logging, set
`StandardOutPath` and `StandardErrorPath` to writable local paths. Validate
and load the plist.

```bash
plutil -lint ~/Library/LaunchAgents/com.agent-memory.telegram-gateway.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.agent-memory.telegram-gateway.plist
```

Manage it with:

```bash
launchctl kickstart -k gui/$(id -u)/com.agent-memory.telegram-gateway   # restart now
launchctl bootout   gui/$(id -u)/com.agent-memory.telegram-gateway     # stop + unload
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

1. Create a custom app in the [Feishu Open Platform](https://open.feishu.cn)
   and enable the bot capability. For a private capture bot, grant
   `im:message.p2p_msg:readonly` and `im:message:send_as_bot`, and limit the
   app's availability to yourself. [Bot permissions and event setup](https://open.feishu.cn/document/uAjLw4CM/ukzMukzMukzM/feishu-cards/quick-start)
2. Install the Feishu SDK using the Python interpreter that will run the gateway:

   ```bash
   python3 -m venv ~/.venvs/agent-memory-feishu
   ~/.venvs/agent-memory-feishu/bin/python -m pip install lark-oapi
   ```

3. Store credentials in Keychain (never in the repo):

   ```bash
   bin/agent-memory-cli secrets set feishu_app_id
   bin/agent-memory-cli secrets set feishu_app_secret
   ```

4. Add your Feishu `open_id` to `gateway/trusted-users.local.yaml`
   (platform: `feishu`, see the example file). The `open_id` must be for this
   app. Use the same `default_project` as Telegram for a shared collection.
   Give the capture bot `save`, `status`, `retry`, and `review` permissions.
5. Start the connection, then select **长连接** in the Feishu console and
   subscribe to `im.message.receive_v1`. Keep the process connected while
   saving the event subscription. Publish the app version to apply the
   permissions and event. [Feishu Python event setup](https://open.feishu.cn/document/server-side-sdk/python--sdk/handle-events)

   ```bash
   ~/.venvs/agent-memory-feishu/bin/python bin/agent-memory-message-gateway feishu-ws
   ```

Send one public link in a private conversation, optionally followed by a
short note. The gateway acknowledges the saved item, then fetches its body
in the background and replies with the result. If fetching is blocked, use
`/retry <capture_id>` to try the same item again. Plain text and Feishu rich
text hyperlinks are supported. For unsupported cards or merged messages,
copy the original article URL and send it separately.

Repeated deliveries and repeated URLs share one capture within a project.
The capture includes the first submitted note. Review shows the article link,
the user's note, and a local summary when the extracted body is available.
Qualifying WeChat text captures may also appear in this list for a shared
project.

| Command | Result |
| --- | --- |
| `/review` | Show up to three oldest unread captures due for review |
| `/review read <capture_id>` | Mark a capture read |
| `/review later <capture_id>` | Bring the capture back after seven days |
| `/review archive <capture_id>` | Archive the capture in the review list |

Set `weekly_review: true` on your own Feishu allowlist entry for one weekly
digest, starting Monday at 09:00 China time or when the gateway next runs that
week. Empty digests are skipped. To keep the gateway available after login,
use a separate LaunchAgent based on the Telegram example with its own label and optional log paths. Set `ProgramArguments` to the absolute paths of the venv
Python and gateway script, followed by `feishu-ws`.

## Personal WeChat (ClawBot via OpenClaw)

Use a dedicated OpenClaw profile with Tencent's official WeChat channel.
The channel holds the WeChat pairing and delivers private messages to the
repository's hook before model dispatch. This path pairs directly with
WeChat ClawBot. [Tencent WeChat channel setup](https://github.com/Tencent/openclaw-weixin#quick-start)

1. Install OpenClaw and use the same profile for the channel, capture hook and
   gateway. From the Agent Memory repo root, install the channel and link
   the hook. Use a loopback gateway and choose a free port.

   ```bash
   openclaw --profile agent-memory-wechat plugins install @tencent-weixin/openclaw-weixin
   openclaw --profile agent-memory-wechat config set plugins.entries.openclaw-weixin.enabled true
   openclaw --profile agent-memory-wechat plugins install --link "$PWD/gateway/openclaw-wechat" --accept-capabilities
   openclaw --profile agent-memory-wechat config set plugins.entries.agent-memory-wechat-capture.config.gatewayPath "$PWD/bin/agent-memory-message-gateway"
   openclaw --profile agent-memory-wechat plugins enable agent-memory-wechat-capture
   openclaw --profile agent-memory-wechat config set gateway.mode local
   ```

   Confirm OpenClaw's local-source prompt for this repository's capture
   hook. The commands use direct plugin installation to select the profile
   explicitly. Tencent also provides
   `npx -y @tencent-weixin/openclaw-weixin-cli@latest install` for the
   installer flow. Choose a Tencent package version supported by your
   OpenClaw runtime. [OpenClaw plugin CLI](https://docs.openclaw.ai/cli/plugins)
2. Start login and scan the QR code from WeChat. Add the sender ID ending
   in `@im.wechat` to the `wechat` entry in the local allowlist. Use the
   corresponding OpenClaw channel metadata for this ID.

   ```bash
   openclaw --profile agent-memory-wechat channels login --channel openclaw-weixin
   ```
3. Run the gateway in that profile.

   ```bash
   openclaw --profile agent-memory-wechat gateway --bind loopback --port 18857
   ```
4. Paste an article URL into the ClawBot private chat to fetch and summarize
   the article. Forward an explanatory long message to keep its original text
   and create a knowledge note for review. Use `/save <text>` to explicitly
   collect shorter notes. The local gateway accepts up to 24,000 characters per
   message. If a native article share does not arrive with a readable URL, use
   the article's **复制链接** action.
5. The reply shows the title, a short extractive summary, and up to three
   points supported by the received text or fetched article. Extraction runs
   locally. When article fetch fails, the reply says that the URL was saved and
   the body is pending. Use `/review` to find captures and their IDs, or
   `/status <id>` and `/retry <id>` to check or retry a particular capture.

The capture hook passes validated channel metadata and the message to the
gateway over stdin. The gateway enforces the private sender allowlist and
shares the existing local capture and review pipeline. Run the JavaScript
hook tests with `node --test tests/test_openclaw_wechat.mjs`.

## Verify and troubleshoot

1. Send a public URL in the bot's private chat, then verify the reply and the
   resulting local source. Telegram and Feishu include a capture ID in the
   result. In WeChat, send `/review` for IDs of captures due for review.
2. In WeChat, send a knowledge-rich paragraph without a URL. Verify the
   title and points in the reply and the proposed note in
   `inbox/needs-review/`. Use `/save <text>` for a short note.
3. To test shared deduplication, send the same URL to two channels configured
   for the same project. The second input should refer to the existing capture.

| Symptom | Check |
|---|---|
| No reply | Check that the corresponding Mac process is running, the private chat uses the expected bot, and the sender ID matches the allowlist. |
| Telegram stops receiving | Check the polling log, network access and Keychain. Run a single polling process for the bot. |
| Feishu does not receive events | Check the active WebSocket, event subscription, published app version and bot availability. |
| WeChat cannot collect an article card | Use **复制链接** or send the readable body as text. |
| The URL is saved and the body is pending | Check the capture with `/status <capture_id>`, then use `/retry <capture_id>` or send the readable body to WeChat. |

The Mac must be awake and connected for each running gateway to receive
messages. GitHub contains the gateway code, setup templates and docs.
