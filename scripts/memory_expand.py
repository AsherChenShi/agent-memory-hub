"""Optional lossless body view for a version-pinned personal pack pointer."""
from datetime import date
import re

import memory_conflicts
from memory_lexicon import authored
import memory_security as security
import memory_semantics
import memory_v11 as v11


def enabled():
    return v11.enabled()


def requested(args):
    view = args.get("view", "full")
    if view == "full":
        return False
    if view != "compact" or not enabled():
        raise ValueError("unsupported memory view")
    revision = args.get("expected_revision")
    if not (isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{64}", revision)
            and isinstance(args.get("agent"), str) and args["agent"].strip()):
        raise ValueError("compact view requires agent and expected_revision")
    return True


def validate(item):
    """Run after the existing caller, project and revision checks, before feedback."""
    if (item["layer"] != "personal" or item["access"] != "allow" or item["status"] != "active"
            or not item["path"].startswith(("profile/", "wiki/", "projects/", "agents/"))
            or not memory_conflicts.valid_on(item, date.today().isoformat())
            or security.trust_tier(item) != security.T1 or security.high_authority(item)
            or security.from_external(item) or security.requires_taint(item) or item.get("quarantined")):
        raise ValueError("compact view unavailable for this memory")
    clean = authored(item["body"], item["id"])
    metadata = projected(item)
    metadata.pop("body")
    clean += "\n" + security.metadata_text(metadata)
    if security.risk_flags(clean) or security.HIDDEN.search(clean) or security.BODY_CONTROLS.search(clean):
        raise ValueError("compact view unavailable for this memory")


def projected(item):
    # The full indexed body and decision boundaries stay intact. Omit derived
    # relation graphs, raw feedback counters and summaries duplicated by body.
    fields = ("id", "title", "type", "status", "access", "project", "scope", "body",
              "sensitivity", "authority_level", "source_trust", "verification_kind", "last_validated_at",
              "applicability", "applies_when", "review_scope", "stale_warning", "feedback_warning", "review_required",
              "requires_human_approval", "cross_project", *memory_conflicts.TOPIC_FIELDS,
              *memory_conflicts.BOUNDARY_DESCRIPTIONS, *memory_semantics.PROCEDURE_FIELDS)
    data = {k: item[k] for k in fields if k in item}
    if (item.get("summary") and item["summary"] not in item["body"]
            and item["summary"] not in authored(item["body"], item["id"])):
        data["summary"] = item["summary"]
    return data


def response(item, revision, agent):
    data = projected(item)
    data.update(source_revision=revision, trust_tier=security.T1)
    return {"agent": agent, "view": "compact", "item": data}
