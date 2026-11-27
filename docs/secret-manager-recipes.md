# Secret Manager Recipes (operational companion)

> **Policy source of truth is the design doc §12.1.** This file is just the
> hands-on command reference. If anything here disagrees with §12.1, §12.1
> wins. Naming, fail-closed rules, and the SecretRef registry are defined
> there; this doc only shows how to run the commands.

This vault stores **no** secret values in files. Secrets live in an external
secret backend; the repo only holds `secrets/refs.yaml` (reference pointers:
`provider`, `service`, `account`, rotation cadence, migration policy) and
`secrets/devices.yaml` (public device metadata).

**Supported `SecretBackend` providers (`scripts/secret_backend.py`):**

| Provider | Platform | Underlying tool | Notes |
|---|---|---|---|
| `macos-keychain` | macOS | `security(1)` | Default on macOS (`auto` resolves here on Darwin) |
| `linux-libsecret` | Linux | `secret-tool(1)` (GNOME Keyring / KWallet) | Default on Linux (`auto` resolves here on Linux) |
| `1password-cli` | macOS / Linux / Windows | `op read` (`op://vault/service/account`) | Cross-device sync; optional `op_ref` / `op_vault` in `refs.yaml` |
| `isolated-env` | Linux / Windows / CI | Namespaced `AGENT_MEMORY_SECRET_*` | Explicit opt-in only (requires `AGENT_MEMORY_ALLOW_ENV_SECRETS=1`); never a silent fallback |

Override the provider for your machine or CI runner without editing `refs.yaml`:

```bash
# Choose one of: macos-keychain | linux-libsecret | 1password-cli | isolated-env
export AGENT_MEMORY_SECRET_BACKEND="linux-libsecret"
bin/agent-memory-cli secrets check
```

## Canonical Keychain naming

Every SecretRef in `secrets/refs.yaml` maps to one Keychain item addressed
by `service` + `account` (NOT `account=$USER`). Match these exactly or the
consumer process won't find the item:

| SecretRef id | service | account |
|---|---|---|
| `telegram_bot_token` | `agent-memory.telegram` | `bot-token` |
| `feishu_app_secret` | `agent-memory.feishu` | `app-secret` |
| `feishu_verification_token` | `agent-memory.feishu` | `verification-token` |
| `feishu_encrypt_key` | `agent-memory.feishu` | `encrypt-key` |
| `restic_password` | `agent-memory.backup` | `restic-password` |
| `age_migration_identity` | `agent-memory.migration` | `age-identity` |

---

## Recipe 1 — macOS Keychain (v0.1 default)

macOS Keychain is built in. Items are encrypted by the user account and
require unlock to read.

> Prefer `agent-memory-cli secrets set <id>` once it exists — it writes the
> correct service/account from `refs.yaml` and never echoes the value. The
> raw `security` commands below are the underlying primitives / fallback.

### Store a secret (raw primitive)

```bash
# Value read from STDIN so it never lands in shell history.
# Example for telegram_bot_token (service/account from the table above):
security add-generic-password \
  -s "agent-memory.telegram" \
  -a "bot-token" \
  -w   # prompts; paste token, enter, Ctrl-D
```

### Verify / health check

```bash
security find-generic-password -s "agent-memory.telegram" -a "bot-token" -w >/dev/null \
  && echo "present" || echo "MISSING"
```

### How consumers read it

Per §12.1, consumer processes (gateway, backup) read Keychain **directly**
at use time and **fail closed** if the item is missing — they do NOT fall
back to environment variables or files. There is no `~/.zshrc` env-injection
step in the target design; injecting into env was the pre-Keychain stopgap
and is being retired.

### Rotate

```bash
# Preferred:
agent-memory-cli secrets rotate telegram_bot_token

# Raw equivalent:
security delete-generic-password -s "agent-memory.telegram" -a "bot-token"
security add-generic-password    -s "agent-memory.telegram" -a "bot-token" -w
```

`rotate` then signals each consumer listed in the SecretRef (see §12.1
rotation flow). With the raw commands you must restart consumers yourself.

---

## Recipes 2 & 3 — v0.2 optional backends

> The two recipes below (1Password, `pass`) are **not v0.1 choices**. v0.1
> standardizes on macOS Keychain (Recipe 1). These remain documented because
> 1Password / `pass` give cross-device sync that Keychain lacks — relevant
> when the v0.2 multi-device migration story lands (§12.1). They still use
> shell-env injection, which the Keychain target design retires; treat them
> as alternative backends behind the same `agent-memory-cli secrets`
> interface, not as the recommended path today.

## Recipe 2 — 1Password CLI (`op`) — v0.2 optional

Best for: you already use 1Password and want secrets to sync across
devices.

### Prereq

```bash
brew install --cask 1password 1password-cli
# Then in 1Password app: Settings → Developer → Connect with CLI (turn on).
```

### Store the secret in 1Password

In the 1Password app, create a new "Secure Note" or "API Credential":

- Title: `Agent Memory / TELEGRAM_BOT_TOKEN`
- Field: `value` (Concealed) = your token
- Vault: `Private` (or a dedicated `Agent Memory` vault)

### Inject into shell at login

```bash
# ~/.zshrc
# Lazy load — only runs when you actually need the secret, not every shell.
agent_memory_with_secrets() {
  eval "$(op signin --account my.1password.com 2>/dev/null)"
  export TELEGRAM_BOT_TOKEN="$(op read 'op://Private/Agent Memory \/ TELEGRAM_BOT_TOKEN/value')"
  "$@"
}
```

Then start the gateway with:

```bash
agent_memory_with_secrets bin/agent-memory-message-gateway telegram-poll
```

Trade-offs:
- 1Password CLI requires biometric/master-password unlock per session.
- The `op://` URL format is stable; you can grep for `op://` in the repo
  to find every place a secret is referenced.

---

## Recipe 3 — `pass` (GPG-encrypted file store)

Best for: full-Unix workflow, want secrets in version control encrypted.

### Prereq

```bash
brew install pass gnupg
# Generate a GPG key if you don't have one:
gpg --full-generate-key
pass init <your-gpg-id>
```

### Store the secret

```bash
pass insert agent-memory/TELEGRAM_BOT_TOKEN
# (paste token, enter, retype, enter)
```

### Inject into shell at login

```bash
# ~/.zshrc
export TELEGRAM_BOT_TOKEN="$(pass agent-memory/TELEGRAM_BOT_TOKEN 2>/dev/null)"
```

Or lazy form (no unlock on every shell):

```bash
agent_memory_with_pass() {
  TELEGRAM_BOT_TOKEN="$(pass agent-memory/TELEGRAM_BOT_TOKEN)" "$@"
}
```

Trade-offs:
- GPG key must be backed up separately or you lose all secrets.
- `pass`'s git-friendly storage is great if you want to sync to a private
  repo, but the repo becomes a second sensitive asset to protect.

---

## What NOT to do

- ❌ Put the token in `~/.zshrc` as plaintext: `export TELEGRAM_BOT_TOKEN="123:abc..."`.
  Anyone reading your dotfiles backup, a shoulder-surfer, or a curious
  application gets the value.
- ❌ Put the token in any file inside `~/agent-memory/`. Even a
  `.env.local` would be one missed `.gitignore` away from being committed.
  The pre-commit hook and `secret_scan` will block obvious leaks, but
  defense in depth means not relying on a single layer.
- ❌ Pass the token on the command line: `agent-memory-message-gateway --token sk-...`.
  It will show up in `ps`, shell history, and possibly the audit log.
- ❌ Email the token to yourself "just to back it up". Email is unencrypted
  at rest in most providers.

---

## Reference: env vars the system currently reads

| Variable | Read at | Purpose | Secret? | Target backend |
|---|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | gateway, **only** when `AGENT_MEMORY_ALLOW_ENV_SECRETS=1` | Telegram getUpdates / sendMessage | **Yes** | macOS Keychain (`agent-memory.telegram`/`bot-token`); env is a dev/CI escape hatch only |
| `AGENT_MEMORY_WECHAT_ARTICLE_CMD` | `bin/agent-memory-mcp:324` | Path to wechat helper | No (path) | Stays env — not a secret |
| `AGENT_MEMORY_ALLOW_PRIVATE_FETCH` | `bin/agent-memory-mcp:733,1490` | Allow private-IP fetch | No (flag) | Stays env — not a secret |

> Normal operation reads the Telegram token directly from macOS Keychain via
> `secret_backend` and fails closed if it is missing. The `TELEGRAM_BOT_TOKEN`
> env var is consulted **only** as a dev/CI escape hatch when
> `AGENT_MEMORY_ALLOW_ENV_SECRETS=1` is set. Non-secret config flags
> legitimately stay in env.

When a new secret is added, register it in `secrets/refs.yaml` (Keychain),
NOT as a plain env var. When a new non-secret flag is added, document it
here and in the place it's read.

---

## Rotation runbook (for any secret)

```text
1. Generate new value at the issuing service (Telegram BotFather, OpenAI
   dashboard, Feishu console, etc).
2. Store new value:  agent-memory-cli secrets rotate <secret_id>
   (raw fallback: security delete/add-generic-password, see Recipe 1)
3. Verify:  agent-memory-cli secrets check
   (until the CLI exists: security find-generic-password ... and a
   successful telegram-poll cycle.)
4. Revoke the old value at the issuing service.
5. Restart consumers — `rotate` does this automatically from the SecretRef
   `consumers` field (§12.1). Raw fallback:
     pkill -HUP -f agent-memory-message-gateway
6. Grep audit log for any use of the old value's last 4 chars during the
   rotation window (paranoid mode).
```

This runbook mirrors §12.1's rotation flow. §12.1 is authoritative on policy;
this is the copy-paste version.
