"""Recipient-bound delivery and receipts for one workboard task."""

from __future__ import annotations

import datetime as dt
import hmac
import json
from pathlib import Path
import re
import secrets
import sys

import memory_conflicts
import memory_delegation
import memory_workboard
from memory_episodes import digest, get_event, identifier, local_path, private_write, vault_lock


MAX_EVIDENCE = 16
MAX_DELIVERY_BYTES = 96_000
GRANT_PATTERN = r"[A-Za-z0-9_-]{43}"


def _path(root, task_id):
    memory_workboard._task_path(root, task_id)
    return local_path(root, memory_workboard.DIRECTORY / "handoffs" / f"{task_id}.json")


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _save(path, record):
    private_write(path, _json(record) + "\n")


def _load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def _cap(mcp, recipient):
    policy = memory_workboard._agent_policy(mcp, recipient)
    return ("project-public" if "project" in policy.get("allowed_scopes", ())
            and mcp.sensitivity_rank(policy.get("max_sensitivity", "public")) >= mcp.sensitivity_rank("project-public")
            else "public")


def _require_shareable(mcp, item, recipient, cap):
    if item.get("sensitivity") not in ("public", cap):
        raise PermissionError("delivery exceeds the recipient's sensitivity limit")
    visibility = item.get("agent_visibility") or {}
    if visibility.get(recipient) is False:
        raise PermissionError("delivery is explicitly hidden from the recipient")


def _decision(root, mcp, record, cap):
    item = mcp.get_memory({"agent": record["sender"], "id_or_path": record["decision_id"]}).get("item", {})
    path = Path(item.get("path", ""))
    if (item.get("access") != "allow" or item.get("status") != "active" or item.get("type") != "decision"
            or item.get("layer") != "personal" or path.parts[:2] != ("wiki", "decisions")):
        raise ValueError("delivery requires an active personal decision")
    raw = local_path(root, path).read_bytes()
    metadata, body = mcp.split_frontmatter(raw.decode("utf-8"))
    if (metadata.get("status") != "active" or metadata.get("id") != record["decision_id"]
            or metadata.get("project") != record["project"]
            or not memory_conflicts.valid_on(metadata, dt.date.today().isoformat())):
        raise ValueError("decision is no longer active for this project")
    _require_shareable(mcp, metadata, record["recipient"], cap)
    refs = metadata.get("evidence_refs")
    if (not isinstance(refs, list) or not 1 <= len(refs) <= MAX_EVIDENCE
            or not all(isinstance(ref, str) and ref.count(":") == 1 for ref in refs)
            or len(set(refs)) != len(refs)):
        raise ValueError("decision requires unique original episode evidence references")
    return {
        "id": record["decision_id"], "title": metadata.get("title") or item["title"],
        "body": body, "source_sha256": digest(raw), "evidence_refs": refs,
    }


def _payload(root, mcp, record):
    cap = _cap(mcp, record["recipient"])
    entries = memory_workboard.read(root, mcp, record["sender"], record["task_id"], prune=False)["entries"]
    entry = next((entry for entry in entries if entry["entry_id"] == record["entry_id"]), {})
    if (entry.get("access") != "allow" or entry.get("author_agent") != record["sender"]
            or entry.get("project") != record["project"]):
        raise ValueError("handoff requires a live task note by the publishing agent")
    _require_shareable(mcp, entry, record["recipient"], cap)
    decision = _decision(root, mcp, record, cap)
    evidence = {}
    for ref in decision["evidence_refs"]:
        event = get_event(root, mcp, record["project"], ref, record["sender"])
        _require_shareable(mcp, event, record["recipient"], cap)
        if event["access"] != "allow" or digest(event["content"]) != event["content_hash"]:
            raise ValueError("evidence content hash mismatch")
        evidence[ref] = {key: event[key] for key in ("content", "content_hash", "kind", "timestamp")}
    payload = {
        "task_id": record["task_id"], "project": record["project"],
        "recipient": record["recipient"], "entry_id": entry["entry_id"], "note": entry["note"],
        "decision": decision, "evidence": evidence,
    }
    if len(_json(payload).encode("utf-8")) > MAX_DELIVERY_BYTES:
        raise ValueError("handoff delivery exceeds the byte limit")
    return payload


def publish(root, mcp, task_id, *, entry_id, decision_id, recipient, sender, ttl_minutes):
    mcp.require_agent_access(write=True)
    sender = mcp.canonical_agent_id(sender)
    recipient = mcp.canonical_agent_id(recipient)
    memory_workboard._check_write(mcp, sender, None)
    identifier(decision_id)
    if type(ttl_minutes) is not int or not 1 <= ttl_minutes <= 240:
        raise ValueError("handoff lifetime must be between 1 and 240 minutes")
    path = _path(root, task_id)
    with vault_lock(root):
        entries = memory_workboard.read(root, mcp, sender, task_id, prune=False)["entries"]
        entry = next((entry for entry in entries if entry["entry_id"] == entry_id), {})
        if not entry.get("project"):
            raise ValueError("select a live project task note")
        now = _now()
        expires = min(now + dt.timedelta(minutes=ttl_minutes), dt.datetime.fromisoformat(entry["expires_at"]))
        grant = secrets.token_urlsafe(32)
        record = {
            "task_id": task_id, "entry_id": entry_id, "decision_id": decision_id,
            "project": entry["project"], "sender": sender, "recipient": recipient,
            "published_at": now.isoformat(), "expires_at": expires.isoformat(),
            "grant_sha256": digest(grant),
        }
        payload = _payload(root, mcp, record)
        record["delivery_version"] = digest(_json(payload))
        record["evidence_hashes"] = {ref: event["content_hash"] for ref, event in payload["evidence"].items()}
        _save(path, record)
    return {**_status(record), "grant": grant}


def _status(record):
    return {key: value for key, value in record.items() if key != "grant_sha256"}


def status(root, mcp, task_id):
    mcp.require_agent_access()
    record = _load(_path(root, task_id))
    if record is None:
        raise ValueError("handoff not found")
    return _status(record)


def _bound(root, mcp, task_id, recipient, grant, *, project=None, write=False):
    mcp.require_agent_access(write=write)
    if memory_delegation.active.get():
        raise PermissionError("handoff access requires a recipient grant")
    path = _path(root, task_id)
    record = _load(path)
    if (record is None or (project is not None and record["project"] != project)
            or record["recipient"] != recipient or not isinstance(grant, str)
            or not re.fullmatch(GRANT_PATTERN, grant)
            or not hmac.compare_digest(record["grant_sha256"], digest(grant))
            or _now() >= dt.datetime.fromisoformat(record["expires_at"])):
        raise PermissionError("invalid or expired handoff grant")
    return path, record


def _current(root, mcp, record):
    payload = _payload(root, mcp, record)
    if digest(_json(payload)) != record["delivery_version"]:
        raise ValueError("handoff source changed; publish a new delivery")
    return payload


def read(root, mcp, task_id, recipient, grant, project=None):
    with vault_lock(root):
        path, record = _bound(root, mcp, task_id, recipient, grant, project=project)
        payload = _current(root, mcp, record)
        if "delivered_at" not in record:
            mcp.require_agent_access(write=True)
            record["delivered_at"] = _now().isoformat()
            _save(path, record)
    return {"delivery_version": record["delivery_version"], "payload": payload,
            "evidence_hashes": record["evidence_hashes"], "expires_at": record["expires_at"]}


def ack(root, mcp, task_id, recipient, grant, delivery_version, evidence_hashes, project=None):
    with vault_lock(root):
        path, record = _bound(root, mcp, task_id, recipient, grant, project=project, write=True)
        if "delivered_at" not in record:
            raise ValueError("read the delivery before acknowledging")
        if delivery_version != record["delivery_version"] or evidence_hashes != record["evidence_hashes"]:
            raise ValueError("receipt does not match the delivery version and evidence hashes")
        _current(root, mcp, record)
        if "receipt" not in record:
            record["receipt"] = {
                "task_id": task_id, "recipient": recipient, "delivery_version": delivery_version,
                "evidence_hashes": evidence_hashes, "acknowledged_at": _now().isoformat(),
            }
            _save(path, record)
    return record["receipt"]


def delivery_schema(*, receipt=False):
    fields = {
        "task_id": {"type": "string", "pattern": memory_workboard.TASK_ID_PATTERN},
        "recipient": {"type": "string"},
        "grant": {"type": "string", "pattern": "^" + GRANT_PATTERN + "$"},
    }
    if receipt:
        checksum = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
        fields.update(delivery_version=checksum, evidence_hashes={"type": "object", "additionalProperties": checksum})
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def add_parser(actions):
    publisher = actions.add_parser("handoff-publish", help="Publish an expiring task delivery for one recipient")
    publisher.add_argument("task_id")
    publisher.add_argument("--entry", required=True)
    publisher.add_argument("--decision", required=True)
    publisher.add_argument("--recipient", required=True)
    publisher.add_argument("--sender", default="codex")
    publisher.add_argument("--ttl-minutes", type=int, default=30)
    actions.add_parser("handoff-status", help="Show local delivery and receipt status").add_argument("task_id")
    for mode in ("read", "ack"):
        actions.add_parser(f"handoff-{mode}", help=f"{mode.capitalize()} one delivery via JSON on stdin")


def dispatch(args, root, mcp):
    try:
        if args.action == "handoff-publish":
            result = publish(root, mcp, args.task_id, entry_id=args.entry, decision_id=args.decision,
                             recipient=args.recipient, sender=args.sender, ttl_minutes=args.ttl_minutes)
        elif args.action == "handoff-status":
            result = status(root, mcp, args.task_id)
        else:
            value = sys.stdin.read(16_385)
            if len(value) > 16_384:
                raise ValueError("handoff request is too large")
            operation = ack if args.action == "handoff-ack" else read
            result = operation(root, mcp, **json.loads(value))
    except (KeyError, OSError, TypeError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
