"""Zone W task handoffs, stored separately from the durable memory index."""
from __future__ import annotations

from contextlib import nullcontext

import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys

from memory_episodes import private_write, vault_lock
from secret_scan import scan_text as secret_scan_text

DIRECTORY = Path("reports/workboard")
TASK_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
ENTRY_ID_PATTERN = r"wb_\d{8}T\d{6}_[0-9a-f]{16}"
MAX_NOTE_BYTES = 4000
MAX_ACTIVE_ENTRIES = 200
DEFAULT_TTL_HOURS = 24
MAX_TTL_HOURS = 72
REFERENCE_SUMMARY = "Reference available; full content requires explicit authorization."


def is_workboard_path(root, path):
    root = Path(root).resolve()
    path = root / path
    directory = root / DIRECTORY
    if Path(os.path.abspath(path)).is_relative_to(directory):
        return True
    try:
        return path.resolve().is_relative_to(directory)
    except (OSError, RuntimeError, ValueError):
        return False


def _storage_path(root, filename=""):
    path = Path(root).resolve() / DIRECTORY / filename
    if path.resolve() != path:
        raise ValueError("workboard storage cannot use symbolic links")
    return path


def _task_path(root, task_id):
    if not isinstance(task_id, str) or not re.fullmatch(TASK_ID_PATTERN, task_id):
        raise ValueError("invalid task_id; use 1–64 letters, digits, dots, underscores or hyphens, starting with a letter or digit")
    return _storage_path(root, f"{task_id}.json")


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _save(path, entries):
    if entries:
        private_write(path, json.dumps(entries, ensure_ascii=False, indent=2) + "\n")
    else:
        path.unlink(missing_ok=True)


def _active_entries(path, now, *, prune=True):
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], 0
    active = [entry for entry in entries if dt.datetime.fromisoformat(entry["expires_at"]) > now]
    expired = len(entries) - len(active)
    if prune and (expired or not active):
        _save(path, active)
    return active, expired


def _agent_policy(mcp, agent):
    if not isinstance(agent, str) or not agent or agent != agent.strip():
        raise ValueError("agent is required and must not have surrounding whitespace")
    policy = mcp.agent_policy(agent, allow_fallback=False)
    if not policy:
        raise PermissionError("unregistered workboard agent")
    return policy


def _check_write(mcp, agent, sensitivity):
    policy = _agent_policy(mcp, agent)
    if policy.get("write_mode") == "none":
        raise PermissionError("agent policy forbids workboard writes")
    cap = policy.get("max_sensitivity", "project-public")
    if sensitivity is None:
        sensitivity = min("project-public", cap, key=mcp.sensitivity_rank)
    if not isinstance(sensitivity, str) or sensitivity not in mcp.SENSITIVITY_ORDER:
        raise ValueError("unknown workboard sensitivity")
    if sensitivity == "secret" or mcp.sensitivity_rank(sensitivity) > mcp.sensitivity_rank(cap):
        raise PermissionError("workboard sensitivity exceeds the author's permission")
    return sensitivity


def _check_content(*values):
    for value in values:
        if any(finding["rule"].startswith("prefix:") or finding["rule"] == "assignment"
               for finding in secret_scan_text(value, source="workboard")):
            raise ValueError("refused: workboard content contains a likely secret value")


def post(root, mcp, agent, task_id, note, sensitivity=None, ttl_hours=DEFAULT_TTL_HOURS,
         project=None, *, now=None):
    sensitivity = _check_write(mcp, agent, sensitivity)
    if not isinstance(note, str) or not note.strip() or len(note.encode("utf-8")) > MAX_NOTE_BYTES:
        raise ValueError(f"note must be non-empty and at most {MAX_NOTE_BYTES} UTF-8 bytes")
    if project is not None and not isinstance(project, str):
        raise ValueError("project must be a string")
    if (isinstance(ttl_hours, bool) or not isinstance(ttl_hours, (int, float)) or ttl_hours <= 0
            or isinstance(ttl_hours, float) and not math.isfinite(ttl_hours)):
        raise ValueError("ttl_hours must be a positive finite number")
    ttl = max(dt.timedelta.resolution, dt.timedelta(hours=min(ttl_hours, MAX_TTL_HOURS)))
    path = _task_path(root, task_id)
    _check_content(task_id, project or "", note)
    with vault_lock(root):
        now = now if now is not None else _now()
        entries, _ = _active_entries(path, now)
        if len(entries) >= MAX_ACTIVE_ENTRIES:
            raise ValueError(f"task already has {MAX_ACTIVE_ENTRIES} active workboard entries")
        entry = {
            "entry_id": f"wb_{now:%Y%m%dT%H%M%S}_{secrets.token_hex(8)}",
            "task_id": task_id,
            "author_agent": agent,
            "project": project or None,
            "sensitivity": sensitivity,
            "note": note,
            "created_at": now.isoformat(),
            "expires_at": (now + ttl).isoformat(),
        }
        _save(path, entries + [entry])
    return entry


def read(root, mcp, agent, task_id, *, now=None, prune=True, project=None):
    _agent_policy(mcp, agent)
    path = _task_path(root, task_id)
    with vault_lock(root) if prune else nullcontext():
        entries, _ = _active_entries(path, now if now is not None else _now(), prune=prune)
    if project is not None:
        scoped = [entry for entry in entries if not entry.get("project") or entry["project"] == project]
        if entries and not scoped:
            raise PermissionError("task outside project scope")
        entries = scoped
    visible = []
    denied_count = 0
    for entry in entries:
        access = mcp.authorize({
            "scope": "project" if entry["project"] else "global",
            "project": entry["project"],
            "status": "active",
            "sensitivity": entry["sensitivity"],
            "agent_visibility": None,
        }, agent)
        if access == "allow":
            visible.append(dict(entry, access=access))
        elif access == "reference":
            visible.append({
                "entry_id": entry["entry_id"],
                "task_id": task_id,
                "sensitivity": entry["sensitivity"],
                "access": access,
                "summary": REFERENCE_SUMMARY,
            })
        else:
            denied_count += 1
    return {"task_id": task_id, "agent": agent, "entries": visible, "denied_count": denied_count}


def update(root, mcp, agent, task_id, entry_id, note, *, expected_updated_at):
    """Edit an active entry as its author without extending its TTL."""
    if not isinstance(entry_id, str) or not re.fullmatch(ENTRY_ID_PATTERN, entry_id):
        raise ValueError("invalid workboard entry_id")
    if not isinstance(note, str) or not note.strip() or len(note.encode("utf-8")) > MAX_NOTE_BYTES:
        raise ValueError(f"note must be non-empty and at most {MAX_NOTE_BYTES} UTF-8 bytes")
    _check_content(note)
    path = _task_path(root, task_id)
    with vault_lock(root):
        now = _now()
        entries, _ = _active_entries(path, now, prune=False)
        for entry in entries:
            if entry["entry_id"] != entry_id:
                continue
            if entry["author_agent"] != agent:
                raise PermissionError("only the entry's author can edit it")
            _check_write(mcp, agent, entry["sensitivity"])
            if entry.get("updated_at", entry["created_at"]) != expected_updated_at:
                raise ValueError("workboard entry changed since it was opened")
            entry.update(note=note, updated_at=now.isoformat())
            _save(path, entries)
            return entry
    raise LookupError("active workboard entry not found")


def scan(root, *, now=None, prune=True):
    """List task counts, optionally pruning expired entries."""
    tasks = []
    expired_count = 0
    with vault_lock(root):
        now = now if now is not None else _now()
        for path in sorted(_storage_path(root).glob("*.json")):
            if not re.fullmatch(TASK_ID_PATTERN, path.stem):
                continue
            entries, expired = _active_entries(_task_path(root, path.stem), now, prune=prune)
            expired_count += expired
            if entries:
                tasks.append({"task_id": path.stem, "active_count": len(entries)})
    return {"tasks": tasks, "expired_count": expired_count}


def promote(root, mcp, task_id, entry_ids=None, project=None, *, now=None):
    """Move selected notes to the proposal inbox under the same vault lock."""
    path = _task_path(root, task_id)
    if project is not None:
        _check_content(project)
    with vault_lock(root):
        entries, _ = _active_entries(path, now if now is not None else _now())
        selected_ids = set(entry_ids or ())
        if selected_ids - {entry["entry_id"] for entry in entries}:
            raise ValueError("one or more selected workboard entries are missing or expired")
        selected = [entry for entry in entries if not selected_ids or entry["entry_id"] in selected_ids]
        promoted = []
        for entry in selected:
            entry_id = entry["entry_id"]
            ref = f"workboard:{task_id}:{entry_id}"
            result = mcp.propose_write({
                "title": "Workboard handoff",
                "type": "knowledge_node",
                "body": entry["note"],
                "agent": entry["author_agent"],
                "project": project if project is not None else entry["project"],
                "sensitivity": entry["sensitivity"],
                "task": f"Workboard task {task_id}",
                "evidence_refs": [ref],
                "tags": ["workboard"],
            }, workboard_entry_id=entry_id)
            entries.remove(entry)
            _save(path, entries)
            promoted.append({"entry_id": entry_id, "proposal_id": result["proposal_id"]})
    return {"task_id": task_id, "promoted": promoted}


def add_parser(groups):
    import memory_handoff

    workboard = groups.add_parser("workboard", help="Manage expiring Zone W task handoffs")
    actions = workboard.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="List task IDs with unexpired entries")
    show = actions.add_parser("show", help="Read a task as a particular agent")
    show.add_argument("task_id")
    show.add_argument("--agent", default="codex")
    prune = actions.add_parser("prune", help="Remove expired task entries")
    promotion = actions.add_parser("promote", help="Move entries to pending proposals for human review")
    promotion.add_argument("task_id")
    promotion.add_argument("--entry", action="append", help="Select an entry ID (repeatable)")
    promotion.add_argument("--project", help="Override the proposal project")
    for command in (listing, show, prune, promotion):
        command.add_argument("--json", action="store_true", help="Emit JSON")
    memory_handoff.add_parser(actions)


def dispatch(args, root, load_mcp):
    if args.action.startswith("handoff-"):
        import memory_handoff
        return memory_handoff.dispatch(args, root, load_mcp())
    try:
        if args.action == "show":
            result = read(root, load_mcp(), args.agent, args.task_id)
        elif args.action == "promote":
            result = promote(root, load_mcp(), args.task_id, args.entry, args.project)
        else:
            result = scan(root)
    except (OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"workboard: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.action == "list":
        for task in result["tasks"]:
            print(f"{task['task_id']}  ({task['active_count']} active)")
    elif args.action == "show":
        for entry in result["entries"]:
            print(f"{entry['entry_id']}  {entry.get('author_agent', entry['access'])}")
            print(entry["note"] if entry["access"] == "allow" else entry["summary"])
        print(f"{len(result['entries'])} visible, {result['denied_count']} denied")
    elif args.action == "prune":
        print(f"Pruned {result['expired_count']} expired entries")
    else:
        for item in result["promoted"]:
            print(f"{item['entry_id']} -> {item['proposal_id']}")
        print(f"{len(result['promoted'])} entries sent for review")
    return 0
