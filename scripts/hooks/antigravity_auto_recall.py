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
    state = _load_state(state_file) if state_file else {}

    task_hash = hashlib.sha256(task.encode("utf-8")).hexdigest()
    if state_file and (state.get("last_task_sha256") == task_hash or state.get("last_task") == task):
        print("{}")
        return

    workspace_paths = payload.get("workspacePaths") or []
    cwd = payload.get("cwd") or (workspace_paths[0] if workspace_paths else "")

    try:
        config = json.loads((PLUGIN_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        entry = config["mcpServers"]["agent_memory"]
        entry_args = entry.get("args") or []
        launcher = entry_args[:entry_args.index("serve")] if "serve" in entry_args else []
        cmd = [
            entry["command"], *launcher, "context-pack", f"--task={task}", "--agent", "antigravity",
            "--budget-tokens", str(BUDGET_TOKENS), "--mode", "auto_recall",
        ]
        if cwd:
            cmd.append(f"--cwd={cwd}")
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=8, check=False)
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
    source_ids = {sid for sid in sources if isinstance(sid, str) and sid}
    state.pop("last_task", None)
    if not content or not source_ids:
        if state_file:
            state["last_task_sha256"] = task_hash
            _save_state(state_file, state)
        print("{}")
        return

    seen_ids = set(state.get("seen_source_ids") or [])
    if not source_ids - seen_ids:
        if state_file:
            state["last_task_sha256"] = task_hash
            _save_state(state_file, state)
        print("{}")
        return

    if state_file:
        state["last_task_sha256"] = task_hash
        state["seen_source_ids"] = sorted(seen_ids.union(source_ids))
        _save_state(state_file, state)

    msg = (
        "<agent-memory-auto-recall>\n"
        + content.strip()
        + "\n</agent-memory-auto-recall>"
    )
    print(json.dumps({
        "injectSteps": [
            {"systemMessage": {"systemMessage": msg}}
        ]
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
