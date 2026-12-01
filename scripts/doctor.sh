#!/usr/bin/env bash
# agent-memory doctor — check the local environment and print the MCP
# registration snippets. Read-only and safe to run anytime; exits non-zero
# only if a hard requirement (python3, sqlite3, the engine binary) is missing.

set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MCP="$ROOT/bin/agent-memory-mcp"
DB="$ROOT/indexes/memory.sqlite"

ok=0; warn=0; fail=0
pass()    { printf '  \033[32mok\033[0m    %s\n' "$1"; ok=$((ok + 1)); }
warning() { printf '  \033[33mwarn\033[0m  %s\n' "$1"; warn=$((warn + 1)); }
bad()     { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; fail=$((fail + 1)); }

echo "agent-memory doctor"
echo "repo: $ROOT"
echo
echo "Toolchain"
if command -v python3 >/dev/null 2>&1; then pass "python3 — $(python3 --version 2>&1)"; else bad "python3 not found (required to run the MCP server)"; fi
if python3 -c 'import sqlite3' >/dev/null 2>&1; then pass "python sqlite3 module"; else bad "python sqlite3 module missing (required for the index)"; fi
if command -v ruby >/dev/null 2>&1; then pass "ruby — $(ruby --version 2>&1 | cut -d' ' -f1-2)"; else warning "ruby not found (only needed for scripts/phase*_check.rb)"; fi
if command -v git >/dev/null 2>&1; then pass "git — $(git --version 2>&1 | cut -d' ' -f3)"; else warning "git not found (the vault is a git repo by design)"; fi

echo
echo "Repository layout"
for d in bin policies wiki profile projects inbox/proposals indexes; do
  if [ -d "$ROOT/$d" ]; then pass "$d/"; else bad "$d/ missing"; fi
done
if [ -x "$MCP" ]; then pass "bin/agent-memory-mcp is executable"; else bad "bin/agent-memory-mcp missing or not executable (chmod +x bin/*)"; fi

echo
echo "Index"
if [ -f "$DB" ]; then pass "indexes/memory.sqlite present"; else warning "not built yet — run: bin/agent-memory-mcp index"; fi

echo
echo "Pre-commit secret-scan hook"
if [ -f "$ROOT/.git/hooks/pre-commit" ]; then pass "installed"; else warning "not installed — run: scripts/install-hooks.sh"; fi

echo
echo "Message gateway (Telegram resident service)"
if pgrep -f "agent-memory-message-gateway telegram-poll" >/dev/null 2>&1; then
  pass "gateway process running"
else
  warning "gateway not running — install: cp scripts/launchd/com.agent-memory.telegram-gateway.plist ~/Library/LaunchAgents/ && launchctl bootstrap gui/\$(id -u) ~/Library/LaunchAgents/com.agent-memory.telegram-gateway.plist"
fi
if launchctl print "gui/$(id -u)/com.agent-memory.telegram-gateway" >/dev/null 2>&1; then
  pass "launchd agent loaded (com.agent-memory.telegram-gateway)"
else
  warning "launchd agent not loaded (manual runs only survive the terminal session)"
fi
if command -v wechat-article-to-markdown >/dev/null 2>&1 || [ -x "$HOME/.local/bin/wechat-article-to-markdown" ]; then
  pass "wechat-article-to-markdown helper available"
else
  warning "wechat-article-to-markdown missing — mp.weixin.qq.com captures fall back to plain HTTP (usually blocked)"
fi

echo
echo "Register the MCP server with your agent (stdio: newline-delimited JSON)"
echo
echo "  Codex — ~/.codex/config.toml:"
echo "    [mcp_servers.agent_memory]"
echo "    command = \"$MCP\""
echo "    args = [\"serve\"]"
echo
echo "  Claude Code — ~/.claude.json (under \"mcpServers\"):"
echo "    \"agent_memory\": {"
echo "      \"command\": \"$MCP\","
echo "      \"args\": [\"serve\"]"
echo "    }"
echo
echo "  Gemini CLI — ~/.gemini/settings.json (under \"mcpServers\"; or run: bin/agent-memory-cli startup gemini-mcp-sync):"
echo "    \"agent_memory\": {"
echo "      \"command\": \"$MCP\","
echo "      \"args\": [\"serve\"]"
echo "    }"
echo "    Startup rules: bin/agent-memory-cli startup sync --agent gemini"
echo
echo "  Antigravity — ~/.gemini/config/plugins/agent-memory/mcp_config.json (or run: bin/agent-memory-cli startup plugin-sync):"
echo "    \"agent_memory\": {"
echo "      \"command\": \"$MCP\","
echo "      \"args\": [\"serve\"]"
echo "    }"
echo "    Plugin bundle (MCP + rules + skill): bin/agent-memory-cli startup plugin-sync"
echo
echo "  WorkBuddy / WorkBuddy AI — ~/.workbuddy/mcp.json and ~/.workbuddy-ai/mcp.json:"
echo "    \"agent_memory\": {"
echo "      \"type\": \"stdio\","
echo "      \"command\": \"$MCP\","
echo "      \"args\": [\"serve\"],"
echo "      \"env\": { \"AGENT_MEMORY_DEFAULT_AGENT\": \"workbuddy\", \"AGENT_MEMORY_BOUND_AGENT\": \"workbuddy\" }"
echo "    }"
echo "    Bundle (honors WORKBUDDY_CONFIG_DIR): bin/agent-memory-cli startup workbuddy-sync --backup"

echo
printf 'Summary: %d ok, %d warn, %d fail\n' "$ok" "$warn" "$fail"
[ "$fail" -gt 0 ] && exit 1
exit 0
