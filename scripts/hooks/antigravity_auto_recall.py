#!/usr/bin/env python3
"""Antigravity PreInvocation hook: auto-inject agent-memory context pack with per-conversation dedup."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
BUDGET_TOKENS = 2500


def _state_path(conversation_id: str) -> Path:
    base = os.environ.get("PLUGIN_DATA") or os.path.join(
        tempfile.gettempdir(), "agent-memory-antigravity-recall"
    )
    digest = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()[:24]
    return Path(base) / f"recall_{digest}.json"


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".recall-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state, handle)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
    except Exception:
        pass


def main() -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception:
        print("{}")
        return

    if not isinstance(payload, dict):
        print("{}")
        return
    invocation_num = payload.get("invocationNum")
    if isinstance(invocation_num, int) and invocation_num > 1:
        print("{}")
        return

    task = payload.get("lastUserInput")
    if not isinstance(task, str) or not (task := task.strip()):
        print("{}")
        return

    conversation_id = (payload.get("conversationId") or "").strip()
    state_file = _state_path(conversation_id) if conversation_id else None
    try:
        config = json.loads((PLUGIN_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        entry = config["mcpServers"]["agent_memory"]
        entry_args = entry.get("args") or []
        launcher = entry_args[:entry_args.index("serve")] if "serve" in entry_args else []
    except (KeyError, OSError, TypeError, ValueError):
        print("{}")
        return
    if state_file:
        try:
            state_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock = os.fdopen(os.open(state_file.with_suffix(".lock"), os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600), "w")
            if os.name == "nt":
                sys.path.insert(0, str(Path(launcher[-1] if launcher else entry["command"]).resolve().parents[1] / "scripts"))
                import memory_runtime_lock as fcntl
            else:
                import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("{}")
            return
    state = _load_state(state_file) if state_file else {}
    # Old seen_source_ids have no version. Refresh once on migration.
    if not isinstance(state.get("seen"), dict):
        state = {}
    if payload.get("contextReset"):
        state = {}
    workspace_paths = payload.get("workspacePaths") or []
    cwd = (workspace_paths[0] if workspace_paths else "") or payload.get("cwd") or ""

    try:
        cmd = [
            entry["command"], *launcher, "context-pack", f"--task={task}", "--agent", "antigravity",
            "--budget-tokens", str(BUDGET_TOKENS), "--mode", "auto_recall",
        ]
        if cwd:
            cmd.append(f"--cwd={cwd}")
        proc = subprocess.run(cmd, env=dict(os.environ, AMH_DELIVERY=json.dumps(state)), capture_output=True, text=True, encoding="utf-8", timeout=8, check=False)
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError):
        print("{}")
        return

    if proc.returncode != 0 or not proc.stdout.strip():
        print("{}")
        return

    try:
        pack = json.loads(proc.stdout)
        if not isinstance(pack, dict) or pack.get("mode") != "auto_recall":
            print("{}")
            return
    except ValueError:
        print("{}")
        return

    content = pack.get("content")
    sources = pack.get("source_ids")
    if not isinstance(content, str) or not isinstance(sources, list):
        print("{}")
        return
    if pack.get("rules_incomplete"):
        content = "Required memory rules incomplete. Reload the context before proceeding."
    elif not content or not (sources or pack.get("reset_required")):
        print("{}")
        return
    msg = (
        "<agent-memory-auto-recall>\n"
        + content.strip()
        + "\n</agent-memory-auto-recall>"
    )
    print(json.dumps({
        "injectSteps": [
            {"systemMessage": {"systemMessage": msg}}
        ]
    }, ensure_ascii=False), flush=True)
    if state_file and pack.get("delivery") and not pack.get("rules_incomplete"):
        _save_state(state_file, pack["delivery"])


if __name__ == "__main__":
    main()
