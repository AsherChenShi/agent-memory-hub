"""Governance classification shared by the local review surfaces."""
import json
from pathlib import Path
import re

from memory_episodes import LEVELS, identifier
from memory_conflicts import active_canonical, governing_rule, topic_conflicts
from memory_review import rank_candidates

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
}


def _strict_scope(value):
    return isinstance(value, str) and value.strip().lower().replace("_", "-") in STRICT_SCOPES


def _strict_review_scope(value):
    if not isinstance(value, dict):
        return _strict_scope(value)
    return (any(_strict_scope(value.get(field)) for field in ("scope", "kind", "level"))
            or any(value.get(field) is True for field in ("cross_project", "repo_wide"))
            or isinstance(value.get("projects"), list) and len(value["projects"]) > 1)


def classify_proposal_tier(meta, similar, agent_policy, *, conflicts=()):
    if (governing_rule(meta) or any(governing_rule(item) for item in conflicts)
            or meta.get("source_trust") == "external"
            or _strict_scope(meta.get("scope"))
            or _strict_review_scope(meta.get("review_scope"))):
        return "L3"
    sensitivity = meta.get("sensitivity")
    proposer = meta.get("proposed_by")
    if (meta.get("type") == "preference" and meta.get("scope") in ("global", "personal")
            and isinstance(proposer, str) and proposer.strip() and not similar
            and not conflicts and not meta.get("topic_conflicts")
            and isinstance(sensitivity, str) and LEVELS.get(sensitivity, float("inf")) <= LEVELS["local-private"]
            and agent_policy(proposer).get("write_mode") == "proposal_only"):
        return "L1"
    return "L2"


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


def proposal_tier(conn, mcp, meta, body, pool, *, conflicts=None):
    def policy(agent):
        return mcp.configured_agent_policy(agent, allow_fallback=False)

    try:
        conflicts = topic_conflicts(meta, pool) if conflicts is None else conflicts
    except ValueError:
        return "L3"  # malformed hand-edited topic metadata requires individual review
    tier = classify_proposal_tier(meta, (), policy, conflicts=conflicts)
    if tier != "L1":
        return tier
    # Targeted corrections change existing memories and need individual review.
    try:
        plan = json.loads(meta.get("change_plan") or "{}")
    except (TypeError, ValueError):
        return "L2"
    if not isinstance(plan, dict) or plan.get("operation", "create") != "create" or plan.get("targets"):
        return "L2"
    if any(item["id"] == meta.get("id") for item in pool):
        return "L2"
    candidates = rank_candidates(conn, mcp, pool,
                                 [str(meta.get("title") or ""), proposal_text(meta, body)], source=meta, limit=1)
    return classify_proposal_tier(meta, candidates, policy)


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
