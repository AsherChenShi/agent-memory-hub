#!/usr/bin/env python3
"""Emit WorkBuddy UserPromptSubmit context only when a pack adds new sources."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

MCP_BIN = "__AGENT_MEMORY_MCP__"
EVENT = "UserPromptSubmit"
NO_FOLLOW = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def private_mode(metadata, mode):
    return os.name == "nt" or metadata.st_uid == os.getuid() and stat.S_IMODE(metadata.st_mode) == mode


def sha256(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def state_path(session_id):
    directory = Path(tempfile.gettempdir()) / "agent-memory-workbuddy-recall"
    directory.mkdir(mode=0o700, exist_ok=True)
    metadata = directory.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or not private_mode(metadata, 0o700):
        raise OSError("unsafe recall state directory")
    return directory / f"recall_{sha256(session_id)[:24]}.json"


def load_state(path):
    if path is None:
        return {}
    if os.name == "nt" and path.resolve() != path:
        raise OSError("unsafe recall state file")
    try:
        fd = os.open(path, os.O_RDONLY | NO_FOLLOW)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, encoding="utf-8") as handle:
        metadata = os.fstat(handle.fileno())
        if not stat.S_ISREG(metadata.st_mode) or not private_mode(metadata, 0o600):
            raise OSError("unsafe recall state file")
        return json.load(handle)


def save_state(path, delivery):
    fd, name = tempfile.mkstemp(prefix=".recall-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(delivery, handle)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def recall(payload):
    if payload.get("is_internal_continuation") or payload.get("hook_event_name", EVENT) != EVENT:
        return ""
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not (task := prompt.replace("\r\n", "\n").strip()):
        return ""
    session_id = payload.get("session_id")
    path = state_path(session_id) if isinstance(session_id, str) and session_id.strip() else None
    lock = None
    if path:
        lock_path = path.with_suffix(".lock")
        if os.name == "nt" and lock_path.resolve() != lock_path:
            raise OSError("unsafe recall lock")
        fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | NO_FOLLOW, 0o600)
        lock = os.fdopen(fd, "wb")
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("unsafe recall lock")
        if os.name == "nt":
            sys.path.insert(0, str(Path(MCP_BIN).resolve().parents[1] / "scripts"))
            import memory_runtime_lock as fcntl
        else:
            import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    previous = load_state(path)
    if not isinstance(previous.get("seen"), dict) or payload.get("context_reset"):
        previous = {}

    command = [sys.executable, "-X", "utf8", MCP_BIN, "context-pack", f"--task={task}", "--agent", "workbuddy",
               "--budget-tokens", "6000", "--no-record-log", "--mode", "auto_recall"]
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd:
        command.append(f"--cwd={cwd}")
    result = subprocess.run(command, env=dict(os.environ, AMH_DELIVERY=json.dumps(previous)), capture_output=True, text=True, encoding="utf-8", timeout=7, check=True)
    pack = json.loads(result.stdout)
    if pack.get("mode") != "auto_recall":
        return ""
    content = pack.get("content") or ""
    sources = pack.get("source_ids") or []
    if not isinstance(content, str) or not isinstance(sources, list):
        return ""
    if pack.get("rules_incomplete"):
        content = "Required memory rules incomplete. Reload the context before proceeding."
    elif not (sources or pack.get("reset_required")) or not content.strip():
        return ""
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": EVENT,
        "additionalContext": "<agent-memory-auto-recall>\n" + content.strip() + "\n</agent-memory-auto-recall>",
    }}), flush=True)
    if path and pack.get("delivery") and not pack.get("rules_incomplete"):
        save_state(path, pack["delivery"])


def main():
    try:
        recall(json.load(sys.stdin))
    except Exception:
        # WorkBuddy AI 5.7.6 injects even {} as prompt context. Every failure
        # and no-op must leave stdout entirely empty and exit successfully.
        return


if __name__ == "__main__":
    main()
