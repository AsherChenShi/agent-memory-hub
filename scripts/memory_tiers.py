"""Governance classification shared by the local review surfaces."""
import json
from pathlib import Path
import re

from memory_episodes import LEVELS, identifier
from memory_conflicts import active_canonical, governing_rule, topic_conflicts
from memory_review import rank_similar

TIERS = ("L1", "L2", "L3")
STRICT_SCOPES = {"repo", "repo-wide", "cross-project"}
TYPE_TARGET_DIR = {
    "decision": "wiki/decisions",
    "knowledge_node": "wiki/nodes",
    "procedural": "wiki/runbooks",
    "runbook": "wiki/runbooks",
    "preference": "wiki/preferences",
    "profile": "wiki/profiles",
    "pitfall": "wiki/pitfalls",
    "project_rule": "wiki/project-rules",
    "rule": "wiki/project-rules",
    "hard_rule": "wiki/project-rules",
}


def _strict_scope(value):
    return isinstance(value, str) and value.strip().lower().replace("_", "-") in STRICT_SCOPES


def _strict_review_scope(value):
    if not isinstance(value, dict):
        return _strict_scope(value)
    return (any(_strict_scope(value.get(field)) for field in ("scope", "kind", "level"))
            or any(value.get(field) is True for field in ("cross_project", "repo_wide"))
            or isinstance(value.get("projects"), list) and len(value["projects"]) > 1)


def classification(meta, similar, agent_policy, *, conflicts=()):
    reasons = []
    if governing_rule(meta):
        reasons.append("governing_rule")
    if any(governing_rule(item) for item in conflicts):
        reasons.append("governing_conflict")
    if meta.get("source_trust") == "external":
        reasons.append("external_source")
    if _strict_scope(meta.get("scope")) or _strict_review_scope(meta.get("review_scope")):
        reasons.append("wide_scope")
    if reasons:
        return "L3", reasons

    if meta.get("type") != "preference":
        reasons.append("individual_type")
    if meta.get("scope") not in ("global", "personal"):
        reasons.append("scoped_memory")
    if similar:
        reasons.append("similar_memory")
    if conflicts or meta.get("topic_conflicts"):
        reasons.append("topic_conflict")
    sensitivity = meta.get("sensitivity")
    if not isinstance(sensitivity, str) or LEVELS.get(sensitivity, float("inf")) > LEVELS["local-private"]:
        reasons.append("sensitive_memory")
    proposer = meta.get("proposed_by")
    if not isinstance(proposer, str) or not proposer.strip() or agent_policy(proposer).get("write_mode") != "proposal_only":
        reasons.append("proposer_policy")
    return ("L2", reasons) if reasons else ("L1", ["personal_preference"])


def classify_proposal_tier(meta, similar, agent_policy, *, conflicts=()):
    return classification(meta, similar, agent_policy, conflicts=conflicts)[0]


def resolve_approval_target(root, target, mem_type):
    target_rel = target or TYPE_TARGET_DIR.get(mem_type, "wiki/nodes")
    target_path = (root / target_rel).resolve()
    try:
        repo_rel = target_path.relative_to(root)
    except ValueError as exc:
        raise ValueError("target must stay inside the repository") from exc
    if not repo_rel.parts or repo_rel.parts[0] != "wiki":
        raise ValueError("approved proposals must land under wiki/")
    return target_path


def read_pending(root, mcp, proposal_id):
    proposal_id = identifier(proposal_id)
    path = root / "inbox" / "proposals" / f"{proposal_id}.md"
    if path.resolve() != path or not path.is_file():
        raise ValueError("pending proposal not found")
    meta, body = mcp.split_frontmatter(path.read_text(encoding="utf-8"))
    if meta.get("id") != proposal_id or meta.get("status") != "proposed":
        raise ValueError("pending proposal identity or status mismatch")
    return path, meta, body


def pending_proposals(root, mcp):
    for path in sorted((root / "inbox" / "proposals").glob("*.md")):
        try:
            yield read_pending(root, mcp, path.stem)
        except ValueError:
            continue


def governance_pool(conn):
    """Use all active canonical notes for the eligibility check, including hidden conflicts."""
    yield from active_canonical(conn)


def proposal_text(meta, body):
    # Generated review instructions and provenance repeat on every proposal.
    # Use its authored detail when the standard proposal template is present.
    template = re.search(r"^## Detail\s*\n(.*?)\n## Provenance\s*$", body, re.MULTILINE | re.DOTALL)
    return template.group(1).strip() if template else body.strip() or str(meta.get("summary") or "").strip()


def proposal_risk(conn, mcp, meta, body, pool, *, conflicts=None):
    def policy(agent):
        return mcp.configured_agent_policy(agent, allow_fallback=False)

    try:
        conflicts = topic_conflicts(meta, pool) if conflicts is None else conflicts
    except ValueError:
        return "L3", ["invalid_topic"]
    tier, reasons = classification(meta, (), policy, conflicts=conflicts)
    if tier != "L1":
        return tier, reasons
    try:
        plan = json.loads(meta.get("change_plan") or "{}")
    except (TypeError, ValueError):
        return "L2", ["invalid_change_plan"]
    if not isinstance(plan, dict) or plan.get("operation", "create") != "create" or plan.get("targets"):
        return "L2", ["targeted_change"]
    if any(item["id"] == meta.get("id") for item in pool):
        return "L2", ["existing_id"]
    candidates = rank_similar(pool, {**meta, "body": body}, limit=1, include_subject=True)
    if candidates and candidates[0]["signals"] == ["subject"]:
        return "L2", ["topic_conflict"]
    return classification(meta, candidates, policy)


def proposal_tier(conn, mcp, meta, body, pool, *, conflicts=None):
    return proposal_risk(conn, mcp, meta, body, pool, conflicts=conflicts)[0]


def feishu_card(entries):
    def plain(text):
        return {"tag": "plain_text", "content": text}

    elements = []
    for meta, tier, summary in entries:
        proposal_id = meta["id"]
        title = meta.get("title") or proposal_id
        text = f"[{tier}] {title}\n{proposal_id} · {meta.get('type') or 'memory'}"
        if summary:
            text += "\n" + summary
        elements.append({"tag": "div", "text": plain(text)})
        elements.append({"tag": "action", "actions": [
            {"tag": "button", "text": plain(label), "type": style,
             "value": {"action": action, "proposal_id": proposal_id, "tier": tier}}
            for action, label, style in (("approve", "Approve", "primary"), ("reject", "Reject", "danger"))
        ]})
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": plain("Agent Memory Review"), "template": "blue"},
        "elements": elements or [{"tag": "div", "text": plain("No proposals match this digest.")}],
    }
