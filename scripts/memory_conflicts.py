"""Topic conflicts, validity windows, and reviewed resolution plans."""

from collections import Counter, defaultdict
from datetime import date
import json
from math import log
import re

from memory_episodes import LEVELS, clean_content, digest, identifier, safe_path


TOPIC_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_:./-]{0,127}"
DATE_PATTERN = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
TOPIC_FIELDS = ("topic_key", "valid_from", "valid_until", "applies_when")
HISTORY_FIELDS = ("approved_at", "recalled_at", "superseded_by", "superseded_at")
HISTORICAL_STATUSES = {"superseded", "recalled"}
AUTHORITY_RANK = {
    authority: rank for rank, authority in enumerate((
        "external_source", "inferred", "trusted_source",
        "accepted_decision", "project_rule", "hard_rule",
    ))
}
CANONICAL_PATHS = "(path GLOB 'wiki/*' OR path GLOB 'profile/*' OR path GLOB 'agents/*' OR path GLOB 'projects/*')"
QUERY_FUNCTION_WORDS = frozenset(
    "a an the am is are was were be been being do does did doing have has had having "
    "i me my mine myself you your yours yourself he him his she her hers it its we our us "
    "they them their what which who whom whose why how where in on at to of for with by "
    "about into onto from as that this these those and or if so than".split()
)
CONTENT_STOP = QUERY_FUNCTION_WORDS | frozenset(
    "s t m ve re ll d not no yes can could would should will may might must now "
    "currently recently just still also really quite very more some any one ones there "
    "then here all up out get got like want know think thanks please".split()
)
HISTORICAL_OR_MULTI_QUERY = re.compile(
    r"\b(?:when\b|what (?:date|day|month|year|all|activities|hobbies|books|movies|places|events|things|items|countries|cities)\b"
    r"|which (?:books|movies|places|events|activities|cities|countries|items|ones|things)\b"
    r"|how (?:long|many (?:days|weeks|months|years))\b|which .* (?:first|last|earlier|later)\b"
    r"|first time\b|initial(?:ly)?\b|original(?:ly)?\b|previous(?:ly)?\b|former(?:ly)?\b"
    r"|used to\b|before\b|after\b|between\b|prior to\b|order\b|both\b|all the\b)", re.I,
)
ASSERTION_BOUNDARY = re.compile(r"(?<=[!?;])\s*|(?<=\.)\s+|\n+")


def normalize_topic_key(value):
    if isinstance(value, str) and re.fullmatch(TOPIC_PATTERN, value.strip()):
        return value.strip()
    raise ValueError("invalid topic_key")


def parse_date(value, field):
    if isinstance(value, str) and re.fullmatch(DATE_PATTERN, value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError(f"{field} must be a valid YYYY-MM-DD date")


def topic_metadata(meta):
    fields = {key: meta[key] for key in TOPIC_FIELDS if meta.get(key) is not None}
    if "topic_key" in fields:
        fields["topic_key"] = normalize_topic_key(fields["topic_key"])
    for field in ("valid_from", "valid_until"):
        if field in fields:
            parse_date(fields[field], field)
    if fields.get("valid_from", "") > fields.get("valid_until", "9999-12-31"):
        raise ValueError("valid_from must be on or before valid_until")
    if "applies_when" in fields:
        condition = fields["applies_when"]
        if not isinstance(condition, str) or len(condition.strip()) > 500 or len(condition.splitlines()) > 1:
            raise ValueError("applies_when must be a single line of at most 500 characters")
        fields["applies_when"] = condition.strip()
    return fields


def active_canonical(conn):
    for row in conn.execute(f"""
        SELECT *, (SELECT file_hash FROM files WHERE files.path = memories.path) AS file_hash
        FROM memories WHERE status = 'active' AND {CANONICAL_PATHS} ORDER BY id
    """):
        item = dict(row)
        evidence = json.loads(item.pop("evidence_meta") or "{}")
        item.update({key: evidence[key] for key in (*TOPIC_FIELDS, "review_scope") if key in evidence})
        yield item


def topic_conflicts(meta, active):
    topic = meta.get("topic_key")
    if topic is None:
        return []
    topic = normalize_topic_key(topic)
    return [
        item for item in active
        if item.get("topic_key") == topic and item["id"] != meta.get("id")
        and (meta.get("scope") == "global" or item["scope"] == "global"
             or (meta.get("project") or "") == (item["project"] or ""))
    ]


def governing_rule(item):
    return (item.get("type") == "project_rule"
            or item.get("authority_level") in ("hard_rule", "project_rule")
            or item.get("authority") in ("hard_rule", "project_rule"))


def episodic_metadata(meta):
    session_id = meta.get("session_id")
    if session_id is None:
        return {}
    if (not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 128
            or not session_id.isprintable()):
        raise ValueError("session_id must be a non-empty single line of at most 128 characters")
    return {"session_id": session_id.strip()}


def is_historical_or_multi_query(query: str, *, explicit_as_of: bool = False) -> bool:
    return explicit_as_of or bool(HISTORICAL_OR_MULTI_QUERY.search(query))


def stem_lite(word):
    if not word.isascii() or not word.isalpha():
        return word
    if len(word) > 4 and word.endswith(("ies", "ied")):
        return word[:-3] + "y"
    for suffix in ("ing", "ed", "s"):
        if len(word) - len(suffix) >= 3 and word.endswith(suffix):
            return word[:-len(suffix)]
    return word


def content_words(text):
    return (word for word in re.findall(r"[^\W_]+", text.casefold()) if word not in CONTENT_STOP)


def content_stems(text):
    return {stem_lite(word) for word in content_words(text)}


def corpus_idf(documents):
    frequencies = Counter(stem for document in documents for stem in document)
    return {stem: 1 + log((1 + len(documents)) / (1 + count))
            for stem, count in frequencies.items()}


def assertion_sentences(text):
    return [sentence for sentence in ASSERTION_BOUNDARY.split(text.strip())
            if sentence.strip() and not sentence.rstrip().endswith("?")]


def rank_and_shadow_episodic(items, query: str, *, explicit_as_of: bool = False):
    """Prefer relevant recent evidence and hide overlapping earlier observations."""
    if not query.strip() or is_historical_or_multi_query(query, explicit_as_of=explicit_as_of):
        return items, {}
    fixed, episodes = [], []
    for item in items:
        (episodes if item.get("session_id") and not governing_rule(item) else fixed).append(item)
    if not episodes:
        return items, {}

    bodies = [item.get("_body_text") or item.get("body") or "" for item in episodes]
    body_stems = [content_stems(body) for body in bodies]
    full_stems = [stems | content_stems(item.get("summary") or "")
                  for item, stems in zip(episodes, body_stems)]
    idf = corpus_idf(full_stems)
    query_stems = content_stems(query)
    unseen_idf = 1 + log(1 + len(episodes))

    def weight(stems):
        return sum(idf.get(stem, unseen_idf) for stem in sorted(stems))

    query_weight = weight(query_stems) or 1.0
    doc_weights = [weight(stems) for stems in full_stems]
    bm = [max(0.0, -(item.get("_bm25_score") or 0.0)) for item in episodes]
    max_bm = max(bm) or 1.0
    dates = sorted({item["valid_from"] for item in episodes if item.get("valid_from")})
    date_pos = {day: rank / max(1, len(dates) - 1) for rank, day in enumerate(dates)}
    scores = []
    for idx, item in enumerate(episodes):
        bm_norm = bm[idx] / max_bm
        body_ratio = weight(query_stems & body_stems[idx]) / query_weight
        full_ratio = weight(query_stems & full_stems[idx]) / query_weight
        score = 0.45 * bm_norm + 0.40 * body_ratio + 0.15 * full_ratio
        if item.get("authority_level") == "trusted_source":
            score += 0.30 if assertion_sentences(bodies[idx]) else 0.10
        if full_ratio >= 0.20 or bm_norm >= 0.30:
            score += 0.32 * date_pos.get(item.get("valid_from"), 0.0)
        scores.append(score)

    order = sorted(range(len(episodes)), key=lambda idx: -scores[idx])
    kept, overrides = [], {}
    for idx in order:
        item = episodes[idx]
        old_query = query_stems & full_stems[idx]
        for newer in kept:
            successor = episodes[newer]
            if (successor.get("authority_level") != "trusted_source"
                    or successor["session_id"] == item["session_id"]
                    or (successor.get("valid_from") or "") <= (item.get("valid_from") or "")):
                continue
            shared = full_stems[idx] & full_stems[newer]
            if ((len(shared) >= 2 and weight(shared) >= 0.18 * min(doc_weights[idx], doc_weights[newer]))
                    or (shared and old_query and old_query <= full_stems[newer])):
                overrides[item["id"]] = "superseded_by_newer_evidence"
                break
        else:
            kept.append(idx)
    return fixed + [episodes[idx] for idx in order], overrides


def valid_on(evidence, day):
    return evidence.get("valid_from", "") <= day <= evidence.get("valid_until", "9999-12-31")


def _recorded_date(value):
    # Existing created_at and approval fields can carry an ISO timestamp.
    prefix = str(value or "")[:10]
    try:
        return parse_date(prefix, "recorded date").isoformat()
    except ValueError:
        return None


def historical_on(conn, row, evidence, day):
    if row["status"] not in HISTORICAL_STATUSES | {"active"}:
        return False
    start = _recorded_date(evidence.get("valid_from") or evidence.get("approved_at") or evidence.get("created_at"))
    if not start or start > day:
        return False
    if row["status"] == "recalled":
        end = _recorded_date(evidence.get("recalled_at"))
    elif row["status"] == "superseded":
        end = _recorded_date(evidence.get("superseded_at"))
        if not end and evidence.get("superseded_by"):
            successor = conn.execute("SELECT evidence_meta FROM memories WHERE id = ?",
                                     (evidence["superseded_by"],)).fetchone()
            if successor:
                metadata = json.loads(successor["evidence_meta"] or "{}")
                end = _recorded_date(metadata.get("approved_at"))
        end = end or _recorded_date(row["updated_at"])
    else:
        return True
    return bool(end and day < end)


def _scope_group(item):
    return item["scope"] or "global", item["project"] or ""


def _topic_groups(items):
    groups = defaultdict(list)
    for item in items:
        if item.get("topic_key"):
            groups[(item["topic_key"], *_scope_group(item))].append(item)
    return groups


def _top_peers(items):
    def rank(item):
        return AUTHORITY_RANK.get(item["authority_level"], -1)

    highest = max(map(rank, items))
    return [item for item in items if rank(item) == highest]


def adjudicate(items):
    """Use only the authorized, in-window candidates supplied by the caller."""
    groups = _topic_groups(items)
    project_scopes = defaultdict(set)
    for topic, scope, project in groups:
        if scope == "project" and project:
            project_scopes[topic].add(project)
    overrides, conflicts = {}, {}
    for (topic, scope, project), group in groups.items():
        if scope == "global" and (project in project_scopes[topic] or (not project and project_scopes[topic])):
            overrides.update((item["id"], "overridden_by_scope") for item in group)
            continue
        peers = sorted(item["id"] for item in _top_peers(group))
        peer_ids = set(peers)
        for item in group:
            ident = item["id"]
            if ident not in peer_ids:
                overrides[ident] = "overridden_by_authority"
            elif len(peers) > 1:
                conflicts[ident] = [peer for peer in peers if peer != ident]
    return overrides, conflicts


def conflict_groups(active, project=None):
    groups = []
    for (topic, scope, name), items in sorted(_topic_groups(active).items()):
        if project is not None and name != project:
            continue
        peers = _top_peers(items)
        if len(peers) > 1:
            groups.append({"topic_key": topic, "scope": scope, "project": name, "items": peers})
    return groups


def conflict_target(root, item):
    identifier(item["id"])
    relative = item["path"]
    path = safe_path(root, relative)
    if path != root / relative:
        raise ValueError("conflict resolution requires a non-symbolic memory path")
    fingerprint = digest(path.read_bytes())
    if fingerprint != item["file_hash"]:
        raise ValueError("conflict target changed during review; re-run conflicts resolve")
    return {"path": relative, "hash": fingerprint}


def resolve(root, mcp, group, *, keep, merge_title, merge_body, reason):
    """Emit one pending proposal with pinned targets, leaving canonical files alone."""
    items = group["items"]
    by_id = {item["id"]: item for item in items}
    if keep is not None and keep not in by_id:
        raise ValueError("--keep must identify a top-ranked peer in the selected conflict")
    targets = [item for item in items if item["id"] != keep]
    for item in targets:
        if governing_rule(item) or not item["path"].startswith("wiki/"):
            raise ValueError("cannot replace governing rules or targets outside wiki/; resolve by manual review and edit")

    reason = clean_content(reason.strip())
    operation = "supersede" if keep is not None else "merge"
    change = {"conflict_resolution": True, "change_plan": json.dumps({
        "operation": operation,
        "targets": {item["id"]: conflict_target(root, item) for item in targets},
        "evidence_hashes": {},
    })}
    if reason:
        change["resolution_reason"] = reason
    if keep is not None:
        change["retained_memory"] = json.dumps({"id": keep, **conflict_target(root, by_id[keep])})
    title = f"Resolve topic conflict: {group['topic_key']}" if keep is not None else merge_title.strip()
    body = "Retain the selected memory and supersede the peers in the reviewed change plan." if keep is not None else merge_body.strip()
    if not title or not body:
        raise ValueError("merge requires a non-empty title and body")

    sensitivities = {item["sensitivity"] for item in items}
    if not sensitivities <= LEVELS.keys() or "secret" in sensitivities:
        raise ValueError("conflict resolution requires known, non-secret sensitivity levels")
    visibility = {}
    for item in items:
        visibility.update({agent: False for agent, allowed in mcp.decode_visibility(item["agent_visibility"]).items()
                           if allowed is False})
    if visibility:
        change["agent_visibility"] = visibility

    result = mcp.propose_write({
        "title": clean_content(title),
        "body": clean_content(body),
        "type": items[0]["type"] if items[0]["type"] in mcp.PROPOSAL_TYPES else "knowledge_node",
        "topic_key": group["topic_key"],
        "project": group["project"],
        "scope": group["scope"],
        "sensitivity": max(sensitivities, key=LEVELS.get),
        "authority_level": items[0]["authority_level"],
    }, reviewed_change=change)
    result.update(operation=operation, targets=list(item["id"] for item in targets))
    if keep is not None:
        result.update(retained_id=keep, retained_path=by_id[keep]["path"],
                      note="Approval keeps the selected memory unchanged and supersedes only the listed wiki targets.")
    return result
