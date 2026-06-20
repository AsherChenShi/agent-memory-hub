#!/usr/bin/env bash
# Install local Git hooks for the agent-memory vault.
#
# Why install vs commit hooks into .git/hooks/ directly:
#   .git/hooks/ is NOT tracked by Git, so a fresh clone has no hooks. This
#   script copies our hooks from scripts/hooks/ into .git/hooks/ on demand.
#   Each user runs it once after cloning.
#
# Why not use pre-commit (the framework):
#   This vault deliberately avoids extra Python dependencies. A 30-line
#   bash hook is enough for the secret_scan use case.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOOKS_SRC="$ROOT/scripts/hooks"
HOOKS_DST="$ROOT/.git/hooks"

if [ ! -d "$HOOKS_DST" ]; then
  echo "error: $HOOKS_DST not found; run from inside a git checkout" >&2
  exit 1
fi

for hook in pre-commit; do
  src="$HOOKS_SRC/$hook"
  dst="$HOOKS_DST/$hook"
  if [ ! -f "$src" ]; then
    echo "error: $src missing" >&2
    exit 1
  fi
  if [ -f "$dst" ] && ! grep -q "agent-memory managed hook" "$dst" 2>/dev/null; then
    echo "warn: $dst exists and is not managed by us; backing up to $dst.bak"
    mv "$dst" "$dst.bak"
  fi
  install -m 0755 "$src" "$dst"
  echo "installed $hook"
done
