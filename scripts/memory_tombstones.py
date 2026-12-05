"""Local rejection and recall history, checked while holding the vault write lock."""
import json
from pathlib import Path
import re
import unicodedata

from memory_episodes import digest, local_path
from memory_provenance import RootProvenance, evidence_refs, markdown_notes
from memory_trace import references

LEDGER = "logs/tombstones.jsonl"
GENERATED = re.compile(r"^## (?:Provenance|Review|Rejection|Lineage)[ \t]*\n.*?(?=^#{1,2} |\Z)",
                       re.MULTILINE | re.DOTALL)


class TombstoneBlocked(ValueError):
    def __init__(self, record):
        self.details = {
            "code": "TOMBSTONE_BLOCKED",
            "tombstoned_id": record["memory_id"],
            "action": record["action"],
            "reason": record["reason"],
            "hint": "Set override_tombstone=true (CLI: --override-tombstone) to explicitly proceed.",
        }
        super().__init__(f"TOMBSTONE_BLOCKED: {record['memory_id']} was {record['action']}. "
                         + self.details["hint"])


def normalize(value):
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def content_hash(meta, body):
    from memory_coauthor import proposal_parts

    detail, _ = proposal_parts(body, meta)
    if detail is not None:
        body = detail
    else:
        lines = body.splitlines(keepends=True)
        if lines and lines[0].startswith("# ") and normalize(lines[0][2:]) == normalize(meta.get("title")):
            body = "".join(lines[1:])
    body = GENERATED.sub("", body)
    if str(meta.get("task") or "").startswith("Reviewed dream "):
        claim, separator, review = body.rpartition("\n\nReason: ")
        if separator and "\n\nApplicability: " in review:
            body = claim
    return digest(" ".join(unicodedata.normalize("NFKC", body).split()))


def record_for(meta, body, action, reason, created_at, provenance):
    project = meta.get("project") or ""
    record = {
        "tombstone_id": f"{action}:{meta['id']}",
        "memory_id": meta["id"],
        "action": action,
        "scope": meta.get("scope") or ("project" if project else "global"),
        "project": project,
        "type": meta.get("type") or "knowledge_node",
        "topic_key": normalize(meta.get("topic_key")),
        "title_norm": normalize(meta.get("title")),
        "content_sha256": content_hash(meta, body),
        "excluded_evidence_refs": sorted(evidence_refs(meta.get("evidence_refs")) | provenance.resolve(meta)),
        "reason": reason or "",
        "created_at": created_at or "",
    }
    if task := workboard_task(meta):
        record["workboard_task"] = task
    return record


def ledger_change(root, records):
    path = local_path(root, LEDGER)
    before = path.read_text(encoding="utf-8") if path.exists() else None
    ledger = parse_ledger(before)
    ledger.update({record["tombstone_id"]: record for record in records})
    return {"before": before, "after": "".join(
        json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n" for record in ledger.values()
    )}


def parse_ledger(text):
    entries = (json.loads(line) for line in (text or "").splitlines() if line.strip())
    return {record["tombstone_id"]: record for record in entries}


def active_tombstones(root, split_frontmatter):
    root = Path(root).resolve()
    path = local_path(root, LEDGER)
    records = parse_ledger(path.read_text(encoding="utf-8") if path.exists() else None)
    wiki = list(markdown_notes(root, split_frontmatter, "wiki", recursive=True))
    memories = {meta["id"]: meta for _, meta, _ in wiki}
    provenance = RootProvenance(root, split_frontmatter)
    successors = {}
    for ident, meta in memories.items():
        if successor := meta.get("superseded_by"):
            successors.setdefault(ident, set()).add(successor)
        for previous in references(meta.get("supersedes")):
            successors.setdefault(previous, set()).add(ident)

    def has_active_successor(ident):
        seen = {ident}
        pending = list(successors.get(ident, ()))
        while pending:
            successor = pending.pop()
            if successor in seen:
                continue
            seen.add(successor)
            if successor in memories and memories[successor].get("status", "active") == "active":
                return True
            pending.extend(successors.get(successor, ()))
        return False

    for notes, action, verb in (
        (markdown_notes(root, split_frontmatter, "inbox/rejected"), "rejected", "reject"),
        (wiki, "recalled", "recall"),
    ):
        for _, meta, body in notes:
            key = f"{action}:{meta['id']}"
            if meta.get("status") == action and key not in records and not has_active_successor(meta["id"]):
                records[key] = record_for(meta, body, action, meta.get(verb + "_reason"),
                                          meta.get(action + "_at"), provenance)
    return [record for _, record in sorted(records.items()) if not has_active_successor(record["memory_id"])]


def workboard_task(meta):
    if meta.get("source") == "workboard":
        for ref in sorted(evidence_refs(meta.get("evidence_refs"))):
            if match := re.fullmatch(r"workboard:([^:]+):[^:]+", ref):
                return match[1]
    return None


def overlaps(record, meta):
    project = meta.get("project") or ""
    scope = meta.get("scope") or ("project" if project else "global")
    # Task-specific handoffs can contain identical notes about different work.
    if record.get("workboard_task") and (task := workboard_task(meta)) and record["workboard_task"] != task:
        return False
    return (record["project"] == project or (scope == "global" and not project)
            or (record["scope"] == "global" and not record["project"]))


def check_tombstones(root, split_frontmatter, meta, body, *, override=False, records=None):
    if override:
        return
    records = active_tombstones(root, split_frontmatter) if records is None else records
    matching = [record for record in records if overlaps(record, meta)]
    if not matching:
        return
    fingerprint = content_hash(meta, body)
    topic, title = normalize(meta.get("topic_key")), normalize(meta.get("title"))
    project = meta.get("project") or ""
    resolver = RootProvenance(root, split_frontmatter)
    raw_refs = evidence_refs(meta.get("evidence_refs"))
    related = []
    for record in matching:
        if fingerprint == record["content_sha256"]:
            raise TombstoneBlocked(record)
        if (topic and topic == record["topic_key"]) or (title and title == record["title_norm"]):
            related.append(record)
    if related:
        excluded = {ref for record in related for ref in record["excluded_evidence_refs"]}
        if not raw_refs <= excluded:
            old_roots = set().union(*(resolver.resolve(record["excluded_evidence_refs"],
                                                      project=record["project"] or project) for record in related))
            if resolver.resolve(list(raw_refs), project=project) - old_roots:
                return
        raise TombstoneBlocked(related[0])
