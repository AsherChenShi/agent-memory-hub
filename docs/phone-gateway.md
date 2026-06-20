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
   ```

   A direct private Telegram message containing a URL is treated as a
   save-and-process capture.

## Feishu

Feishu can be connected through `serve-webhook`, but it requires a reachable
HTTPS callback URL and Feishu app event configuration. Keep Feishu app secrets
in macOS Keychain (or environment variables for local tests); do not commit bot
tokens, webhook secrets, chat IDs, or real user IDs.
