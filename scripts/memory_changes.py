"""Serialized, journaled memory changes for human review workflows."""
import datetime as dt
import json
from contextlib import closing
from pathlib import Path
import re
import secrets
import sys
import memory_feedback
import memory_semantics
import memory_security as security
from memory_conflicts import DISMISSALS, conflict_target, dismissals, governing_rule, topic_metadata
from memory_episodes import LEVELS, clean_content, digest, verify_local_ref, private_write, safe_path
from memory_provenance import RootProvenance
from memory_tombstones import LEDGER, check_tombstones, ledger_change, record_for
from memory_trace import references


def recover(root):
    """Roll back interrupted writes before readers rebuild the derived index.

    Caller holds the vault lock. If a human changed a file after interruption,
    refuse recovery rather than overwriting that new content.
    """
    directory=safe_path(root,'inbox/transactions')
    for path in sorted(directory.glob('*.json')):
        entry=json.loads(path.read_text(encoding="utf-8"))
        if entry["state"] == "committed" and entry.get("feedback_events"):
            _flush_feedback(root, path, entry)
        if entry['state']!='prepared':
            continue
        for rel,change in entry['files'].items():
            file=safe_path(root,rel)
            current = None
            if file.exists():
                exact = (entry.get("operation") in {"renew", "web-edit"} or "resolution" in entry
                         or ("web_edit" in entry and Path(rel).parent == Path("inbox/proposals")))
                current = file.read_bytes().decode("utf-8") if exact else file.read_text(encoding="utf-8")
            if current not in (change['before'],change['after']):
                raise ValueError('recovery conflict; review transaction '+path.stem)
        for rel,change in entry['files'].items():
            file=safe_path(root,rel)
            if change['before'] is None:
                file.unlink(missing_ok=True)
            else:
                private_write(file,change['before'])
        entry.pop('feedback_events', None)
        entry['state']='rolled_back'
        private_write(path,json.dumps(entry,ensure_ascii=False,indent=2))


def _append_lineage_bullets(body, bullets):
    heading = re.search(r"^## Lineage[ \t]*$", body, re.MULTILINE)
    if heading:
        tail = body[heading.end():]
        next_heading = re.search(r"^#{1,2} ", tail, re.MULTILINE)
        end = heading.end() + next_heading.start() if next_heading else len(body)
        rest = body[end:]
        return body[:end].rstrip() + "\n" + bullets + ("\n\n" + rest if rest else "\n")
    return body.rstrip() + "\n\n## Lineage\n" + bullets + "\n"


def append_lineage(body, entries):
    """Add missing links, preserving existing prose and link aliases."""
    linked = {path.removesuffix(".md") for path in re.findall(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]", body)}
    lines = [f"- {label}: {link}" for label, path, link in entries if path.removesuffix(".md") not in linked]
    if not lines:
        return body
    bullets = "\n".join(lines)
    # Generated proposal IDs can form a high-entropy scanner token in links.
    clean_content(re.sub(r"\bprop_\d{8}T\d{6}_[0-9a-f]{16}\b", "proposal-id", bullets))
    return _append_lineage_bullets(body, bullets)


def _flush_feedback(root, journal, record):
    memory_feedback.record(root, record["feedback_events"])
    del record["feedback_events"]
    private_write(journal, json.dumps(record, ensure_ascii=False, indent=2))


def _apply_transaction(root, mcp, transaction_id, operation, changes, *, resolution=None, feedback=(), vectors=False, web_edit=None):
    journal = safe_path(root, f"inbox/transactions/{transaction_id}.json")
    record = {"state": "prepared", "operation": operation, "files": changes}
    def revision(text):
        return digest(text) if text is not None else None

    request = digest(json.dumps([operation, changes, resolution, web_edit], sort_keys=True))
    if journal.exists():
        existing = json.loads(journal.read_text(encoding="utf-8"))
        if existing["state"] == "committed":
            if existing.get("request_hash") != request:
                raise ValueError("operation id conflict")
            return existing["receipt"]
        if existing["state"] != "rolled_back":
            raise ValueError("recover pending operation first")
    record.update(operation_id=transaction_id, request_hash=request,
                  revisions={key: {"parent_revision": revision(value["before"]),
                                   "revision": revision(value["after"])} for key, value in changes.items()})
    if resolution is not None:
        record["resolution"] = resolution
    if web_edit is not None:
        record["web_edit"] = web_edit
    if feedback:
        record["feedback_events"] = feedback
    private_write(journal, json.dumps(record, ensure_ascii=False, indent=2))
    try:
        for relative, change in changes.items():
            path = safe_path(root, relative)
            if change["after"] is None:
                path.unlink()
            else:
                private_write(path, change["after"])
                if operation == "renew" and path.read_bytes() != change["after"].encode("utf-8"):
                    raise ValueError("renewal write did not match the verified frontmatter edit")
        result = mcp._refresh_index()
        if vectors:
            mcp.embedding_index(update=True)
        record["receipt"] = result
        record["state"] = "committed"
        record["committed_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        private_write(journal, json.dumps(record, ensure_ascii=False, indent=2))
    except Exception:
        recover(root)
        mcp._refresh_index()
        raise
    if feedback:
        _flush_feedback(root, journal, record)
        with closing(mcp.connect_db()) as conn, conn:
            mcp.replay_memory_feedback(conn)
    return result


def _refresh_obsidian(root, mcp, operation):
    if (Path(root) / "obsidian").is_dir():
        try:
            from memory_obsidian import sync_views
            sync_views(root, mcp, configure_vault=False)
        except Exception as exc:
            print(f"Obsidian view refresh failed after {operation}: {type(exc).__name__}", file=sys.stderr)


def recall(root, mcp, memory_id, reason):
    """Recall one active wiki memory with a recoverable journal. Caller holds the vault lock."""
    from memory_episodes import identifier

    identifier(memory_id)
    reason = clean_content(reason.strip())
    if not reason:
        raise ValueError("--reason must be non-empty")
    wiki = root / "wiki"
    matches = []
    for path in wiki.rglob("*.md"):
        if not path.is_file() or path.resolve() != path:
            continue
        before = path.read_text(encoding="utf-8")
        meta, body = mcp.split_frontmatter(before)
        if meta.get("id") == memory_id:
            matches.append((path, before, meta, body))
    if len(matches) != 1:
        raise ValueError("memory id must identify exactly one wiki note")
    path, before, meta, body = matches[0]
    if meta.get("status") != "active":
        raise ValueError("memory must be active")

    today = dt.date.today().isoformat()
    meta.update(status="recalled", recalled_at=today, recall_reason=reason, updated_at=today)
    body = _append_lineage_bullets(body, "- Recalled: " + " ".join(reason.split()))
    relative = path.relative_to(root).as_posix()
    provenance = RootProvenance(root, mcp.split_frontmatter)
    record = record_for(meta, body, "recalled", reason, mcp.now_iso(), provenance)
    changes = {relative: {"before": before, "after": mcp.markdown_with_frontmatter(meta, body)},
               LEDGER: ledger_change(root, [record])}
    transition = f"recall-{memory_id}"
    feedback = memory_feedback.corrections(root, [memory_id], "recall", transition)
    _apply_transaction(root, mcp, transition, "recall", changes, feedback=feedback)
    _refresh_obsidian(root, mcp, "recall")
    return {"recalled": memory_id, "path": relative, "status": "recalled",
            "recalled_at": today, "reason": reason}


def reject(root, mcp, proposal, meta, body, reason):
    """Journal both sides of the move. Caller holds the vault lock."""
    from memory_episodes import identifier

    memory_id = identifier(meta.get("id"))
    reason = clean_content(reason.strip())
    if not reason:
        raise ValueError("--reason must be non-empty")
    destination = f"inbox/rejected/{proposal.name}"
    target = safe_path(root, destination)
    if target.exists() or target != root / destination:
        raise ValueError("rejected target already exists or is symbolic")
    today = dt.date.today().isoformat()
    rejected = dict(meta, status="rejected", rejected_at=today, updated_at=today, reject_reason=reason)
    body = body.rstrip() + f"\n\n## Rejection\n- {today}: " + " ".join(reason.split()) + "\n"
    source = proposal.relative_to(root).as_posix()
    provenance = RootProvenance(root, mcp.split_frontmatter)
    record = record_for(rejected, body, "rejected", reason, mcp.now_iso(), provenance)
    changes = {
        destination: {"before": None, "after": mcp.markdown_with_frontmatter(rejected, body)},
        source: {"before": proposal.read_text(encoding="utf-8"), "after": None},
        LEDGER: ledger_change(root, [record]),
    }
    _apply_transaction(root, mcp, f"reject-{memory_id}", "reject", changes)
    return {"rejected": memory_id, "to": destination, "reason": reason}


def _adjudication_edit(mcp, before, meta, **fields):
    from memory_evolve import FRONTMATTER

    frontmatter = FRONTMATTER.match(before)
    if not frontmatter:
        raise ValueError("adjudication requires existing frontmatter")
    expected = {**meta, **fields}
    metadata = FRONTMATTER.match(mcp.markdown_with_frontmatter(expected, ""))
    if mcp.yaml_like_load(metadata["meta"]) != expected:
        raise ValueError("adjudication would alter protected frontmatter")
    header = metadata[0].replace("\n", frontmatter["newline"])
    return header + before[frontmatter.end():]


def adjudicate(root, mcp, group, action, keep, reason):
    """Apply the owner's reviewed group under the existing vault and journal protocol."""
    reason = clean_content(reason)
    kind = group["type"]
    items = group["items"]
    today = dt.date.today().isoformat()
    audit = {"group_id": group["id"], "type": kind, "by": "web_ui", "at": mcp.now_iso(),
             "reason": reason, "kept_path": keep, "targets": []}
    notes = {}
    for item in items:
        target = conflict_target(root, item)
        path = target["path"]
        raw = (root / path).read_bytes()
        if digest(raw) != target["hash"]:
            raise ValueError("conflict target changed during review; re-run conflicts resolve")
        before = raw.decode("utf-8")
        meta, _ = mcp.split_frontmatter(before.replace("\r\n", "\n"))
        if (meta.get("id") != item["id"] or (meta.get("status") or "active") != item["status"]
                or meta.get("sensitivity", "confidential") not in LEVELS.keys() - {"secret"}):
            raise ValueError("conflict target identity, status or sensitivity changed")
        notes[path] = (before, meta)
        audit["targets"].append({"id": item["id"], **target})
    if action == "dismiss" and keep is None:
        path = safe_path(root, DISMISSALS)
        existing = dismissals(root)
        before = path.read_text(encoding="utf-8") if path.exists() else None
        after = json.dumps({**existing, **dict.fromkeys(group["fingerprints"], audit)}, ensure_ascii=False, indent=2)
        changes = {DISMISSALS: {"before": before, "after": after}}
    elif action == "retain" and kind in {"policy_conflict", "active_overlap"} and keep in notes:
        if any(not path.startswith("wiki/") or governing_rule(meta) for path, (_, meta) in notes.items()):
            raise ValueError("governing rules and non-wiki notes require manual review")
        winner, winner_meta = notes[keep]
        older = {path: pair for path, pair in notes.items() if path != keep}
        if any(winner_meta["id"] in references(meta.get("supersedes")) for _, meta in older.values()):
            raise ValueError("the selection would reverse an existing supersedes relationship")
        changes = {
            path: {"before": before, "after": _adjudication_edit(
                mcp, before, meta, status="superseded", superseded_by=winner_meta["id"],
                superseded_at=today, updated_at=today,
            )} for path, (before, meta) in older.items()
        }
        supersedes = list(dict.fromkeys([*references(winner_meta.get("supersedes")),
                                         *(meta["id"] for _, meta in older.values())]))
        changes[keep] = {"before": winner, "after": _adjudication_edit(
            mcp, winner, winner_meta, supersedes=supersedes, updated_at=today)}
    elif action == "archive" and kind == "inbox_redundant" and keep in notes:
        required_keep = group.get("kept_path")
        if required_keep is not None and keep != required_keep:
            raise ValueError("select the covering canonical note")
        changes = {}
        for path, (before, meta) in notes.items():
            if path == keep:
                continue
            if (Path(path).parent.as_posix() not in {"inbox/proposals", "inbox/needs-review"}
                    or meta["status"] != "proposed"):
                raise ValueError("only pending redundant entries can be archived")
            destination = f"inbox/rejected/{Path(path).name}"
            target = safe_path(root, destination)
            if target != root / destination or target.exists() or destination in changes:
                raise ValueError("archive destination already exists or is symbolic")
            # A redundant entry is archived with its text intact. Its claim was
            # not disproved, so do not create a content tombstone.
            changes[path] = {"before": before, "after": None}
            changes[destination] = {"before": None, "after": _adjudication_edit(
                mcp, before, meta, status="rejected", rejected_at=today, updated_at=today,
                reject_reason=reason, redundant_with=notes[keep][1]["id"],
            )}
    elif action == "expire" and kind == "stale_fact" and keep is None and len(notes) == 1:
        path, (before, meta) = next(iter(notes.items()))
        if not path.startswith("wiki/") or governing_rule(meta):
            raise ValueError("governing rules and non-wiki notes require manual review")
        changes = {path: {"before": before, "after": _adjudication_edit(
            mcp, before, meta, status="expired", expired_at=today, expiry_reason=reason, updated_at=today)}}
    else:
        raise ValueError("action is unavailable for this conflict group")
    operation = "conflict-" + action
    transaction = operation + "-" + secrets.token_hex(12)
    _apply_transaction(root, mcp, transaction, operation, changes, resolution=audit,
                       vectors=action in {"retain", "expire"})
    if action != "dismiss":
        _refresh_obsidian(root, mcp, operation)
    return {"ok": True, "action": action, "transaction": transaction}


def approve(root,mcp,proposal,meta,body,target_dir,by, *, override_tombstone=False, expected_sha256=None,
            edited_markdown=None, web_edit=None):
    """Apply one reviewed proposal. Caller serializes via vault_lock()."""
    raw = proposal.read_bytes()
    current = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    current_meta, current_body = mcp.split_frontmatter(current)
    if current_meta != meta or current_body.rstrip() != body.rstrip():
        raise security.ApprovalError("REVISION_CONFLICT: proposal changed during review")
    if expected_sha256 is not None:
        security.check_revision(current, expected_sha256)
    if edited_markdown is not None:
        if (by != "web_ui" or web_edit is None or digest(raw) != web_edit["before_sha256"]
                or digest(edited_markdown) != web_edit["after_sha256"]):
            raise security.ApprovalError("REVISION_CONFLICT: proposal changed during web edit")
        current = edited_markdown
        meta, current_body = mcp.split_frontmatter(current)
        if meta.get("id") != proposal.stem or meta.get("status") != "proposed":
            raise security.ApprovalError("edited proposal identity or status mismatch")
    checked = security.scan_pending(meta, current_body)
    if security.is_auto(by):
        reasons = security.evaluate_auto_approve_policy(checked)
        if meta.get("status") != "proposed" or meta.get("id") != proposal.stem:
            reasons.append("not_pending")
        if reasons:
            raise security.ApprovalError(
                f"Human approval required ({', '.join(reasons)}). "
                "Review the proposal in a terminal without :auto or use the Web Hub."
            )
        if meta.get("revision_sha256"):
            security.check_revision(current, meta["revision_sha256"])
    meta, body = checked, current_body
    clean_content(body)
    clean_content(meta.get('title',''))
    topic = topic_metadata(meta).get("topic_key")
    plan=json.loads(meta.get('change_plan') or '{}')
    operation=plan.get('operation','create')
    if operation not in ('create','supersede','merge','retract'):
        raise ValueError('unsupported change operation')
    targets=plan.get('targets',{})
    conflict_resolution = meta.get("conflict_resolution") is True
    retained = json.loads(meta["retained_memory"]) if conflict_resolution and "retained_memory" in meta else None
    if conflict_resolution and (not topic or operation != ("supersede" if retained else "merge")):
        raise ValueError("invalid topic conflict resolution")
    if operation=='create' and targets or operation!='create' and not targets:
        raise ValueError('invalid change targets')
    if operation in ('supersede','retract') and len(targets)!=1 and not retained:
        raise ValueError('operation needs exactly one target')
    if operation=='merge' and len(targets)<2:
        raise ValueError('merge needs at least two targets')
    project=meta.get('project','')
    for ref,expected in plan.get('evidence_hashes',{}).items():
        verify_local_ref(root, mcp, project, ref, meta.get('proposed_by','codex'), expected)
    target=safe_path(root,(target_dir.relative_to(Path(root).resolve()) / proposal.name).as_posix())
    if target.exists():
        raise ValueError('approved target already exists')
    destination=target.relative_to(Path(root).resolve()).as_posix()
    successor_id = meta["id"]
    successor_path = destination
    if retained:
        successor_id = retained["id"]
        successor_path = retained["path"]
        if successor_id in targets:
            raise ValueError("retained memory cannot also be superseded")
        _read_conflict_target(root, mcp, successor_id, retained, meta, topic)
    backlinks = [("Recalled by" if operation == "retract" else "Superseded by",
                  successor_path, mcp.obsidian_wikilink(successor_path, successor_id))]
    lineage = []
    changes={}
    tombstones = []
    inherited_refs = set()
    provenance = RootProvenance(root, mcp.split_frontmatter)
    today=dt.date.today().isoformat()
    for ident,target in targets.items():
        relative=target['path']
        if not relative.startswith('wiki/'):
            raise ValueError('correction target must be a wiki memory')
        if conflict_resolution:
            before, old, old_body = _read_conflict_target(root, mcp, ident, target, meta, topic)
        else:
            path=safe_path(root,relative)
            before=path.read_text(encoding="utf-8")
            if digest(before)!=target['hash']:
                raise ValueError('target changed since review; re-run dreaming')
            old,old_body=mcp.split_frontmatter(before)
            if old.get('id')!=ident or old.get('status')!='active' or old.get('project')!=project:
                raise ValueError('target identity/status/project mismatch')
        if governing_rule(old):
            raise ValueError('cannot replace governing rules; resolve by manual review and edit')
        old['status']='recalled' if operation=='retract' else 'superseded'
        old['superseded_by']=successor_id
        old['updated_at']=today
        if retained:
            # The retained note already existed when the conflict was resolved.
            old['superseded_at']=today
        if operation == 'retract':
            old['recalled_at']=today
            tombstones.append(record_for(old, old_body, "recalled", "Retracted by " + successor_id,
                                         mcp.now_iso(), provenance))
        else:
            inherited_refs.update(references(old.get("evidence_refs")))
            inherited_refs.update(references(old.get("source_id")))
        old_body = append_lineage(old_body, backlinks)
        lineage.append((operation.capitalize(), relative, mcp.obsidian_wikilink(relative, ident)))
        changes[relative]={'before':before,'after':mcp.markdown_with_frontmatter(old,old_body)}
    approved=dict(meta,status='recalled' if operation=='retract' else 'active',approved_by=by,
                  approved_at=today,updated_at=today)
    approved.pop("revision_sha256", None)
    approved["approved_revision_sha256"] = security.revision_sha256(current)
    approved.setdefault('last_validated_at',None)
    approved.setdefault('verification_kind','legacy_unchecked')
    if targets:
        approved['supersedes']=list(targets)
        body = append_lineage(body, lineage)
    if operation in ("merge", "supersede"):
        approved["derived_from"] = list(dict.fromkeys([*references(meta.get("derived_from")), *targets]))
        approved["evidence_refs"] = sorted(set(references(meta.get("evidence_refs"))) | inherited_refs)
    if security.from_external(approved):
        approved["derived_trust_tier"] = security.T2
    approved["trust_tier"] = security.T1
    if operation != "retract":
        approved["trust_tier"] = security.trust_tier(dict(approved, path=destination, access="allow"))
    source=proposal.relative_to(Path(root).resolve()).as_posix()
    if not retained:
        semantics = memory_semantics.extract(approved, approved.get("title", ""), body, Path(destination), meta["id"])
        for field in memory_semantics.SEMANTIC_FIELDS:
            approved.pop(field, None)
        approved.update(semantics)
        changes[destination]={'before':None,'after':mcp.markdown_with_frontmatter(approved,body)}
    before = raw.decode("utf-8") if conflict_resolution or web_edit is not None else current
    changes[source]={'before':before,'after':None}
    resolution = dict(approved_by=by, approved_at=today, successor=successor_id) if conflict_resolution else None
    if operation == "retract":
        tombstones.append(record_for(approved, body, "recalled", "Retraction record", mcp.now_iso(), provenance))
        changes[LEDGER] = ledger_change(root, tombstones)
    elif not retained:
        # Evaluate the proposal's own evidence. Inherited refs preserve lineage
        # but cannot justify reviving another previously removed claim.
        check_tombstones(root, mcp.split_frontmatter, meta, body, override=override_tombstone)
    feedback = memory_feedback.lineage(mcp, meta, targets, meta["id"], operation)
    if operation in {"supersede", "retract"}:
        feedback += memory_feedback.corrections(root, targets, operation, successor_id)
    if proposal.read_bytes() != raw:
        raise security.ApprovalError("REVISION_CONFLICT: proposal changed during approval")
    result = _apply_transaction(root, mcp, meta['id'], operation, changes, resolution=resolution, feedback=feedback, web_edit=web_edit)
    _refresh_obsidian(root, mcp, "approval")
    return {'approved':meta['id'],'from':source,'to':successor_path,'status':approved['status'],
            'operation':operation,'indexed_total':result['total'],'similar':[]}


def _read_conflict_target(root, mcp, ident, target, proposal, topic):
    relative = target["path"]
    path = safe_path(root, relative)
    if path != root / relative:
        raise ValueError("conflict resolution requires a non-symbolic memory path")
    before = path.read_bytes()
    if digest(before) != target["hash"]:
        raise ValueError("conflict target changed since review; re-run conflicts resolve")
    text = before.decode("utf-8")
    meta, body = mcp.split_frontmatter(text.replace("\r\n", "\n"))
    if (meta.get("id") != ident or (meta.get("status") or "active") != "active"
            or (meta.get("scope") or "global") != proposal["scope"]
            or (meta.get("project") or "") != proposal["project"]
            or topic_metadata(meta).get("topic_key") != topic):
        raise ValueError("conflict target identity, status, scope, project or topic mismatch")
    return text, meta, body
