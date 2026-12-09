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


def save_state(path, task_hash, source_ids):
    fd, name = tempfile.mkstemp(prefix=".recall-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"last_task_sha256": task_hash, "seen_source_ids": sorted(source_ids)}, handle)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def new_context(path, task_hash, content, source_ids):
    if path is None:
        return content if source_ids else ""
    # Serialize the state update so overlapping invocations do not re-emit a
    # source or overwrite each other's additions. Never wait on a stuck hook.
    lock = path.with_suffix(".lock")
    if os.name == "nt":
        if lock.resolve() != lock:
            raise OSError("unsafe recall lock")
        sys.path.insert(0, str(Path(MCP_BIN).resolve().parents[1] / "scripts"))
        import memory_runtime_lock as file_lock
    else:
        import fcntl as file_lock
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT | NO_FOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError("unsafe recall lock")
        file_lock.flock(handle, file_lock.LOCK_EX | file_lock.LOCK_NB)
        previous = load_state(path)
        if previous.get("last_task_sha256") == task_hash:
            return ""
        seen = set(previous.get("seen_source_ids", []))
        unseen = source_ids - seen if content else set()
        save_state(path, task_hash, seen | unseen)
        return content if unseen else ""


def recall(payload):
    if payload.get("is_internal_continuation") or payload.get("hook_event_name", EVENT) != EVENT:
        return ""
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not (task := prompt.replace("\r\n", "\n").strip()):
        return ""
    session_id = payload.get("session_id")
    path = state_path(session_id) if isinstance(session_id, str) and session_id.strip() else None
    task_hash = sha256(task)
    if load_state(path).get("last_task_sha256") == task_hash:
        return ""

    command = [sys.executable, "-X", "utf8", MCP_BIN, "context-pack", f"--task={task}", "--agent", "workbuddy",
               "--budget-tokens", "2500", "--no-record-log", "--mode", "auto_recall"]
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd:
        command.append(f"--cwd={cwd}")
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=7, check=True)
    pack = json.loads(result.stdout)
    if pack.get("mode") != "auto_recall":
        return ""
    if pack.get("mode") != "auto_recall":
        return ""
    content = pack.get("content") or ""
    sources = pack.get("source_ids") or []
    if not isinstance(content, str) or not isinstance(sources, list):
        return ""
    source_ids = {source for source in sources if isinstance(source, str) and source}
    return new_context(path, task_hash, content.strip(), source_ids)


def main():
    try:
        content = recall(json.load(sys.stdin.buffer))
        if content:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": EVENT,
                "additionalContext": "<agent-memory-auto-recall>\n" + content + "\n</agent-memory-auto-recall>",
            }}))
    except Exception:
        # WorkBuddy AI 5.7.6 injects even {} as prompt context. Every failure
        # and no-op must leave stdout entirely empty and exit successfully.
        return


if __name__ == "__main__":
    main()
