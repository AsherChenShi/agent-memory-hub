"""CLI-only memory validation, maintenance proposals, and golden recalls."""
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import re
import secrets

import memory_changes
import memory_feedback
from memory_episodes import digest, private_write, safe_path, vault_lock
from memory_provenance import RootProvenance
from memory_tiers import pending_proposals
from memory_trace import recall_counts, references


def anchor_root(mcp, repo):
    resolved = mcp.resolve_anchor_repo(str(repo), git_root=False)
    if resolved is None:
        raise ValueError("Anchor checks require an existing repository directory")
    return resolved


def active_notes(root, mcp, project=None):
    # The caller holds the vault lock. Refresh the derived index without
    # recovering canonical transactions in preview or proposal mode.
    mcp._refresh_index()
    with closing(mcp.connect_db()) as conn:
        rows = conn.execute(f"""
            SELECT m.id, m.path, m.title, m.project, m.scope, m.sensitivity,
                   m.last_validated_at, files.file_hash, {mcp.feedback_projection()}
            FROM memories m JOIN files ON files.path = m.path
            LEFT JOIN memory_feedback_buckets b ON b.memory_id = m.id
            WHERE m.status = 'active' AND (m.path GLOB 'wiki/*' OR m.path GLOB 'projects/*')
              AND (? IS NULL OR m.project = ?)
            ORDER BY m.path
        """, (project, project)).fetchall()
    for row in rows:
        path = root / row["path"]
        if path.suffix.lower() != ".md" or path.resolve() != path:
            continue
        raw = path.read_bytes()
        if digest(raw) != row["file_hash"]:
            continue  # The file changed or its latest revision failed indexing.
        before = raw.decode("utf-8")
        metadata, _ = mcp.split_frontmatter(before.replace("\r\n", "\n"))
        if not metadata or metadata.get("status", "active") != "active":
            continue
        if str(metadata.get("id") or row["path"]) != row["id"]:
            raise ValueError(f"Memory changed during maintenance: {row['path']}")
        yield row, metadata, before


FRONTMATTER = re.compile(r"\A---(?P<newline>\r?\n)(?P<meta>.*?)(?P<end>^---[ \t]*(?:\r?\n|\Z))", re.MULTILINE | re.DOTALL)
RENEWAL_FIELDS = ("last_validated_at", "updated_at")


def renewal_text(mcp, text, today):
    frontmatter = FRONTMATTER.match(text)
    if frontmatter is None:
        raise ValueError("Renewal requires existing Markdown frontmatter")
    metadata = frontmatter["meta"]
    for field in RENEWAL_FIELDS:
        line = re.compile(rf"^{field}:[^\r\n]*(?P<newline>\r?\n)", re.MULTILINE)
        metadata, count = line.subn(lambda match: f'{field}: "{today}"' + match["newline"], metadata)
        if count > 1:
            raise ValueError(f"Repeated renewal field: {field}")
        if not count:
            metadata += f'{field}: "{today}"' + frontmatter["newline"]

    after = text[:frontmatter.start("meta")] + metadata + text[frontmatter.end("meta"):]
    renewed = FRONTMATTER.match(after)
    original_fields = mcp.yaml_like_load(frontmatter["meta"])
    renewed_fields = mcp.yaml_like_load(renewed["meta"])
    expected = {**original_fields, **dict.fromkeys(RENEWAL_FIELDS, today)}
    if renewed_fields != expected or after[renewed.end():] != text[frontmatter.end():]:
        raise ValueError("Renewal would change another frontmatter field or the memory body")
    return after


def renew(root, mcp, *, apply=False, min_recalls=2, min_helpful=1, repo=None, if_preview=None):
    if if_preview is not None and (not apply or not re.fullmatch(r"[0-9a-f]{64}", if_preview)):
        raise ValueError("--if-preview requires --apply and a valid preview revision")
    repo_root = anchor_root(mcp, repo or root)
    candidates, revisions, changes = [], [], {}
    today = date.today().isoformat()
    with vault_lock(root):
        if apply:
            memory_changes.recover(root)
        recalls = recall_counts(root)
        provenance = RootProvenance(root, mcp.split_frontmatter)
        for row, meta, before in active_notes(root, mcp):
            ident = row["id"]
            counts = memory_feedback.buckets(row)
            verified = (counts["verified_agent_helpful"] if counts["human_misleading"] == 0
                        and counts["agent_helpful"] > counts["agent_misleading"] else 0)
            helpful = counts["human_helpful"] + verified
            if (recalls[ident] < min_recalls or helpful < min_helpful
                    or counts["human_misleading"] or memory_feedback.demoted(counts)):
                continue
            anchors = mcp.anchor_metadata(meta)
            if mcp.probe_anchors(anchors, repo_root):
                continue
            root_count = len(provenance.resolve(meta))
            if ((recalls[ident] > 0 or counts["followup_gets"] > 0) and not helpful
                    and not root_count and not anchors.get("anchors")
                    and (meta.get("authority_level") or "inferred") == "inferred"):
                continue
            relative = row["path"]
            revisions.append((ident, relative, row["file_hash"]))
            candidates.append({"id": ident, "path": relative, "recall_count": recalls[ident],
                               "helpful": helpful, "last_validated_at": row["last_validated_at"] or None,
                               "distinct_root_evidence_count": root_count})
            if apply:
                after = renewal_text(mcp, before, today)
                if after != before:
                    changes[relative] = {"before": before, "after": after}
        preview_revision = digest(json.dumps([today, revisions]))
        if if_preview is not None and if_preview != preview_revision:
            raise ValueError("Renewal candidates changed. Preview again before applying.")
        if changes:
            for relative, change in changes.items():
                path = safe_path(root, relative)
                if path != root / relative or path.read_bytes() != change["before"].encode("utf-8"):
                    raise ValueError(f"Memory changed during renewal: {relative}")
            memory_changes._apply_transaction(root, mcp, f"renew-{mcp.now_stamp()}-{secrets.token_hex(6)}", "renew", changes)
    return {"applied": apply, "last_validated_at": today, "eligible": candidates,
            "updated_paths": list(changes), "preview_revision": preview_revision}


def open_targets(root, mcp):
    targets = set()
    for _, meta, _ in pending_proposals(root, mcp):
        targets.update(ref.removeprefix("memory:") for ref in references(meta.get("evidence_refs")))
        try:
            plan = meta.get("change_plan") or {}
            plan = json.loads(plan) if isinstance(plan, str) else plan
        except json.JSONDecodeError:
            continue
        if not isinstance(plan, dict):
            continue
        plan_targets = plan.get("targets")
        targets.update(plan_targets if isinstance(plan_targets, dict) else references(plan_targets))
        for field in ("target_id", "target_memory_id"):
            targets.update(references(plan.get(field)))
    return targets


def propose(root, mcp, *, project=None, repo=None):
    override = anchor_root(mcp, repo) if repo else None
    proposals, skipped = [], []
    with vault_lock(root):
        directory = safe_path(root, "inbox/proposals")
        if directory != root / "inbox/proposals":
            raise ValueError("Proposal directory must not be symbolic")
        targets = open_targets(root, mcp)
        for row, meta, _ in active_notes(root, mcp, project):
            ident = row["id"]
            project_dir = root / "projects" / row["project"]
            local_project = (row["project"] != root.name and project_dir.parent == root / "projects"
                             and project_dir.resolve() == project_dir and project_dir.is_dir())
            issues = mcp.probe_anchors(mcp.anchor_metadata(meta), override or (project_dir if local_project else root))
            reasons = list(issues)
            if memory_feedback.demoted(memory_feedback.buckets(row)):
                reasons.append("feedback_demoted")
            if not reasons:
                continue
            if ident in targets:
                skipped.append(ident)
                continue

            proposal_id = f"prop_{mcp.now_stamp()}_{secrets.token_hex(8)}"
            path = directory / f"{proposal_id}.md"
            created_at = mcp.now_iso()
            sensitivity = max((row["sensitivity"], "local-private"), key=mcp.sensitivity_rank)
            metadata = {
                "id": proposal_id, "title": mcp.clean_title(f"Review memory maintenance: {row['title']}"),
                "type": "knowledge_node", "status": "proposed", "scope": row["scope"], "project": row["project"],
                "sensitivity": sensitivity, "authority_level": "inferred", "source_trust": "inferred",
                "created_at": created_at, "updated_at": created_at, "proposed_by": "evolve",
                "verification_kind": "inferred", "review_only": True, "evidence_refs": [ident],
            }
            body = ("# Memory maintenance review\n\n"
                    "Manual review is required. Inspect the referenced note and current evidence before "
                    "deciding whether to correct, supersede, or retain it.\n\n"
                    f"Signals: {', '.join(reasons)}.\n")
            markdown = mcp.markdown_with_frontmatter(metadata, body)
            if any(hit["rule"] != "high_entropy" for hit in mcp.secret_scan_text(markdown)):
                raise ValueError("Maintenance proposal contains a likely secret")
            private_write(path, markdown)
            targets.add(ident)
            proposals.append({"id": proposal_id, "path": path.relative_to(root).as_posix(),
                              "target_id": ident, "reasons": reasons, "review_only": True})
    return {"proposals": proposals, "skipped_existing": skipped}


def golden_cases(mcp, path):
    document = mcp.yaml_like_load(path.read_text(encoding="utf-8"), strict=True)
    cases = document.get("cases") if isinstance(document, dict) else document
    if isinstance(cases, dict):
        cases = [dict(case, id=case.get("id", key)) if isinstance(case, dict) else case
                 for key, case in cases.items()]
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"Golden suite must contain cases: {path.name}")
    seen = set()
    for case in cases:
        if (not isinstance(case, dict)
                or not all(isinstance(case.get(key), str) and case[key].strip()
                           for key in ("id", "project", "agent", "task"))):
            raise ValueError(f"Golden case requires id, project, agent and task: {path.name}")
        if case["id"] in seen:
            raise ValueError(f"Repeated golden case ID: {case['id']}")
        seen.add(case["id"])
        for field in ("must_include", "must_exclude"):
            if not isinstance(case.get(field), list) or not all(isinstance(ident, str) for ident in case[field]):
                raise ValueError(f"{case['id']} requires a list of IDs in {field}")
        yield case


def check_golden(root, mcp, file=None):
    files = [Path(file)] if file else sorted((root / "evals/golden").glob("*.yaml"))
    if not files:
        raise ValueError("No golden recall suites found")
    results = []
    for path in files:
        for case in golden_cases(mcp, path):
            args = {key: case[key] for key in ("agent", "project", "task", "task_type", "budget_tokens") if key in case}
            actual = set(mcp.context_pack({**args, "record_log": False})["source_ids"])
            missing = sorted(set(case["must_include"]) - actual)
            suspects = sorted(set(case["must_exclude"]) & actual)
            results.append({"id": case["id"], "file": path.name, "ok": not (missing or suspects),
                            "source_ids": sorted(actual), "missing_ids": missing, "suspect_recall_ids": suspects})
    passed = sum(case["ok"] for case in results)
    return {"ok": passed == len(results), "passed": passed, "failed": len(results) - passed, "cases": results,
            **{key: sorted({ident for case in results for ident in case[key]})
               for key in ("missing_ids", "suspect_recall_ids")}}
