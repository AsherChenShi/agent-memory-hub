"""Topic conflicts, validity windows, and reviewed resolution plans."""

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from itertools import combinations
import json
from math import exp, log
import os
from pathlib import Path
import re
import shutil
import unicodedata

from memory_episodes import LEVELS, clean_content, digest, identifier, safe_path
from memory_security import high_authority
from memory_similarity import ContentSimilarity, cleaned_text, compatible_projects, content_parts


TOPIC_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_:./-]{0,127}"
DATE_PATTERN = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
TOPIC_FIELDS = ("topic_key", "valid_from", "valid_until", "applies_when")
BOUNDARY_DESCRIPTIONS = {
    "tradeoffs": "Constraints, costs, or rejected alternatives at the time of this decision/rule.",
    "invalidated_when": "Conditions or counterexamples under which this memory expires or must be re-verified.",
}
BOUNDARY_LIMIT = 500
HISTORY_FIELDS = ("approved_at", "recalled_at", "supersedes", "superseded_by", "superseded_at", "expired_at")
HISTORICAL_STATUSES = {"superseded", "recalled", "expired"}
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
PRESENT_STATE_CUE = re.compile(
    r"\b(?:right now|currently|these days|at present|so far|to date|in total|up to now|as of now|"
    r"my (?:current|new|latest|updated))\b|"
    r"\bwhat day of the week (?:do|does)\b|"
    r"\bhow long (?:have|has)\b(?:(?!\bsince\b)[^?])*\b(?:been|had)\b|"
    r"\b(?:what|where|who|which|how (?:many|much|often))\b[^?]*"
    r"\b(?:now|currently|these days|at present|so far|to date)\s*\??$", re.I,
)
COMPARISON_OR_DELTA_CUE = re.compile(
    r"\b(?:how (?:much|many) (?:more|fewer|less|longer|faster)|change(?:d)? from|"
    r"compared (?:to|with)|difference between|before and after|both)\b", re.I,
)
OFFSET_NUMBERS = dict(zip(
    "one two three four five six seven eight nine ten eleven twelve".split(), range(1, 13),
))
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
RELATIVE_PAST = re.compile(
    rf"\b(?:(?P<count>[0-9]+|{'|'.join(OFFSET_NUMBERS)})\s+"
    r"(?P<unit>day|week|month|year)s?\s+ago|"
    r"(?P<yesterday>yesterday)|(?:past|last) (?P<period>weekend|week|month|year)|"
    rf"last (?P<weekday>{'|'.join(WEEKDAYS)}))\b", re.I,
)
HISTORICAL_OR_MULTI_QUERY = re.compile(
    r"\b(?:how (?:long|many (?:days|weeks|months|years))|what (?:date|day|month|year)|"
    r"when (?:did|was|were|have|had)|in what order|chronolog(?:y|ical(?:ly)?)|"
    r"(?:which|who) [^?]*\b(?:first|last|earlier|later|oldest)|the (?:earliest|oldest)|"
    r"first time|initial(?:ly)?|original(?:ly)?|previous(?:ly)?|former(?:ly)?|used to|"
    r"prior to|last time|both)\b|"
    r"\b(?:between\b[^?]+\band|(?:the )?order (?:of|in which|did|were|was)|"
    r"(?:what|which) (?:happened|occurred) (?:before|after|when))\b|"
    r"\b(?:in|during|since|until|before|after|from|through)\s+(?:"
    r"20[0-9]{2}|19[0-9]{2}|january|february|march|april|may|june|"
    r"july|august|september|october|november|december)\b|"
    r"\b(?:on|during)\s+(?:[a-z][\w'’-]*\s+){1,4}day\b", re.I,
)
STATE_CHANGE_CUE = re.compile(
    r"\b(?:switched|moved|now|currently|up to|making it|per week|times a week|"
    r"instead of|no longer|promoted|pre[- ]?approved|bumped|increased|decreased|changed)\b", re.I,
)
STATE_QUANTITY = re.compile(
    r"\$|\b(?:[0-9]+|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|once|twice)\b", re.I,
)
NAMED_ENTITY = re.compile(
    r"\b[A-Z][a-z]+(?:[ -][A-Z][a-z]+)+\b|(?<=[a-z] )\b(?:[A-Z][a-z]{2,}|[A-Z]{2,})\b",
)
QUANTITY_QUERY = re.compile(r"\bhow (?:many|much|often|long)\b", re.I)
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


def boundary_metadata(meta):
    fields = {}
    for field in BOUNDARY_DESCRIPTIONS:
        value = meta.get(field)
        if value is None:
            continue
        if (not isinstance(value, str) or len(value) > BOUNDARY_LIMIT
                or any(unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in value)):
            raise ValueError(f"{field} must be a single line of at most {BOUNDARY_LIMIT} characters without control characters")
        if value.strip():
            fields[field] = value.strip()
    return fields


def render_boundaries(meta):
    bullets = [f"- {label}: {meta[field]}" for field, label in (
        ("tradeoffs", "Tradeoffs"), ("invalidated_when", "Invalidated when"),
    ) if meta.get(field)]
    return "\n".join(["## Context & Boundaries", *bullets]) if bullets else ""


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
    return high_authority(item)


def episodic_metadata(meta):
    session_id = meta.get("session_id")
    if session_id is None:
        return {}
    if (not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 128
            or not session_id.isprintable()):
        raise ValueError("session_id must be a non-empty single line of at most 128 characters")
    return {"session_id": session_id.strip()}


def is_historical_or_multi_query(query: str, *, explicit_as_of: bool = False) -> bool:
    if explicit_as_of or COMPARISON_OR_DELTA_CUE.search(query) or RELATIVE_PAST.search(query):
        return True
    if PRESENT_STATE_CUE.search(query):
        return False
    return bool(HISTORICAL_OR_MULTI_QUERY.search(query))


def calendar_window(query, reference_date):
    """Resolve a past offset against the caller's calendar date."""
    match = RELATIVE_PAST.search(query)
    if not match or not reference_date:
        return None
    ref = date.fromisoformat(reference_date) if isinstance(reference_date, str) else reference_date
    if isinstance(ref, datetime):
        ref = ref.date()
    count = (match["count"] or "one").lower()
    if count.isdecimal():
        count = count.lstrip("0") or "0"
        if len(count) > 7:
            return None
        offset = int(count)
    else:
        offset = OFFSET_NUMBERS[count]
    unit = (match["unit"] or match["period"] or "day").lower()
    try:
        if match["weekday"]:
            weekday = WEEKDAYS.index(match["weekday"].lower())
            target = ref - timedelta(days=(ref.weekday() - weekday) % 7 or 7)
            return target, target
        if unit == "day":
            target = ref - timedelta(days=offset)
            return target, target
        if unit == "weekend":
            sunday = ref - timedelta(days=ref.weekday() + 1)
            return sunday - timedelta(days=1), sunday
        if unit == "week":
            target = ref - timedelta(weeks=offset)
            if match["count"]:
                return target, target
            monday = target - timedelta(days=target.weekday())
            return monday, monday + timedelta(days=6)
        if unit == "month":
            year, month = divmod(ref.year * 12 + ref.month - 1 - offset, 12)
            month += 1
            end = monthrange(year, month)[1]
            if match["count"]:
                target = date(year, month, min(ref.day, end))
                return target, target
            return date(year, month, 1), date(year, month, end)
        year = ref.year - offset
        if match["count"]:
            target = date(year, ref.month, min(ref.day, monthrange(year, ref.month)[1]))
            return target, target
        return date(year, 1, 1), date(year, 12, 31)
    except (ValueError, OverflowError):
        return None


def calendar_bonus(value, window):
    if not value or not window:
        return 0.0
    observed = date.fromisoformat(value)
    start, end = window
    distance = max((start - observed).days, (observed - end).days, 0)
    return 0.40 * exp(-distance / 7.0)


def stem_lite(word):
    if not word.isascii() or not word.isalpha():
        return word
    if len(word) > 4 and word.endswith(("ies", "ied")):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith("es") and word[:-2].endswith(("ch", "sh", "ss", "x", "z")):
        return word[:-2]
    if word.endswith("s") and word.endswith(("ss", "us", "is")):
        return word
    for suffix in ("ing", "ed", "s"):
        if len(word) - len(suffix) >= 3 and word.endswith(suffix):
            root = word[:-len(suffix)]
            if suffix in ("ing", "ed") and root[-1] == root[-2] and root[-1] in "bdfgmnprt":
                root = root[:-1]
            return root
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


def informative_assertion(sentences):
    return any(STATE_QUANTITY.search(sentence) or STATE_CHANGE_CUE.search(sentence)
               or NAMED_ENTITY.search(sentence) for sentence in sentences)


def stem_pairs(stems):
    return set(zip(stems, stems[1:]))


def rank_and_shadow_episodic(items, query: str, *, explicit_as_of: bool = False, reference_date=None):
    """Prefer relevant recent evidence and hide overlapping earlier observations."""
    historical = is_historical_or_multi_query(query, explicit_as_of=explicit_as_of)
    window = calendar_window(query, reference_date)
    if not query.strip() or (historical and window is None):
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
    query_sequence = [stem_lite(word) for word in content_words(query)]
    query_stems = set(query_sequence)
    pairs = stem_pairs(query_sequence)
    unseen_idf = 1 + log(1 + len(episodes))

    def weight(stems):
        return sum(idf.get(stem, unseen_idf) for stem in sorted(stems))

    query_weight = weight(query_stems) or 1.0
    doc_weights = [weight(stems) for stems in full_stems]
    bm = [max(0.0, -(item.get("_bm25_score") or 0.0)) for item in episodes]
    max_bm = max(bm) or 1.0
    dates = sorted({item["valid_from"] for item in episodes if item.get("valid_from")})
    date_pos = {day: rank / max(1, len(dates) - 1) for rank, day in enumerate(dates)}
    assertions = [assertion_sentences(body) for body in bodies]
    concrete = [informative_assertion(sentences) for sentences in assertions]
    asks_quantity = QUANTITY_QUERY.search(query) is not None
    session_positions = {}
    for item in sorted(episodes, key=lambda item: item["id"]):
        positions = session_positions.setdefault(item["session_id"], {})
        positions[item["id"]] = len(positions)
    scores = []
    for idx, item in enumerate(episodes):
        bm_norm = bm[idx] / max_bm
        body_ratio = weight(query_stems & body_stems[idx]) / query_weight
        full_ratio = weight(query_stems & full_stems[idx]) / query_weight
        bonus = calendar_bonus(item.get("valid_from"), window)
        if historical:
            scores.append(0.16 * bm_norm + bonus)
            continue
        sentences = [[stem_lite(word) for word in content_words(sentence)]
                     for sentence in ASSERTION_BOUNDARY.split(bodies[idx])]
        dense_ratio = max((weight(query_stems.intersection(sentence)) / query_weight
                           for sentence in sentences), default=0.0)
        found_pairs = set().union(*(stem_pairs(sentence) for sentence in sentences))
        pair_ratio = len(pairs & found_pairs) / max(1, len(pairs))
        score = (0.31 * bm_norm + 0.25 * body_ratio + 0.24 * full_ratio
                 + 0.14 * dense_ratio + 0.06 * pair_ratio + bonus)
        if item.get("authority_level") == "trusted_source":
            score += 0.30 if assertions[idx] else 0.04
            if concrete[idx] and full_ratio:
                positions = session_positions[item["session_id"]]
                score += 0.18 + 0.08 * positions[item["id"]] / max(1, len(positions) - 1)
                if asks_quantity and any(STATE_QUANTITY.search(sentence) for sentence in assertions[idx]):
                    score += 0.08
            if assertions[idx] and "?" in bodies[idx]:
                score -= 0.05
        if full_ratio >= 0.20 or bm_norm >= 0.30:
            score += 0.32 * date_pos.get(item.get("valid_from"), 0.0)
        scores.append(score)

    order = sorted(range(len(episodes)), key=lambda idx: -scores[idx])
    if historical:
        return fixed + [episodes[idx] for idx in order], {}
    successors = [idx for idx in order
                  if episodes[idx].get("authority_level") == "trusted_source" and assertions[idx]]
    overrides = {}
    for idx in order:
        item = episodes[idx]
        old_query = query_stems & full_stems[idx]
        for newer in successors:
            successor = episodes[newer]
            if (successor["session_id"] == item["session_id"]
                    or (successor.get("valid_from") or "") <= (item.get("valid_from") or "")):
                continue
            shared = full_stems[idx] & full_stems[newer]
            covers_old_query = shared and old_query and old_query <= full_stems[newer]
            successor_relevant = scores[newer] >= scores[idx] or (concrete[newer] and query_stems & full_stems[newer])
            relevant_overlap = (successor_relevant and len(shared) >= 2
                                and weight(shared) >= 0.15 * min(doc_weights[idx], doc_weights[newer]))
            if covers_old_query or relevant_overlap:
                overrides[item["id"]] = "superseded_by_newer_evidence"
                break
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
    if row["status"] in {"recalled", "expired"}:
        end = _recorded_date(evidence.get(row["status"] + "_at"))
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


DISMISSALS = "indexes/conflict-dismissals.json"
GOVERNANCE_TYPES = ("policy_conflict", "stale_fact", "active_overlap", "inbox_redundant")
TERMS = re.compile(r"[a-z][a-z0-9+-]*|[\u3400-\u9fff]+")
URL_OR_LINK = re.compile(r"https?://[^\s)\]>]+|\[[^\]]+\]\([^)]+\)|`[^\n`]*[/\\][^\n`]*`", re.I)
VERSION = re.compile(r"\b\d+\.\d+(?:\.\d+)?\b")
RULE_ACTIONS = (
    (r"关闭|禁用|停用|解除|\bdisable[sd]?\b|\bturn off\b", r"保持|(?<!不)启用|开启|\benable[sd]?\b|\bkeep\b"),
    (r"禁止|不允许|不得|\bforbid\w*\b|\b(?:do not|must not) allow\b",
     r"(?<!不)允许|准许|\b(?:allow(?:s|ed)?|permit(?:s|ted)?)\b"),
    (r"跳过|豁免|不要求|\bskip\b|\bexempt\w*\b", r"仍需|必须|\brequire\w*\b|\bmust\b"),
)
NODE_MISSING = re.compile(
    r"(?:未安装|没有安装|缺少)[^\n。；]{0,18}\bnode(?:\.js)?\b"
    r"|\bnode(?:\.js)?\b[^\n。；]{0,18}(?:未安装|尚未安装|不可用|\bnot (?:installed|available)\b)",
    re.I,
)
CLI_ONLY = re.compile(
    r"(?:晋升|入库|审批|批准)[^\n。；]{0,24}(?:只经|仅经|只通过|仅通过|只能通过)[^\n。；]{0,12}"
    r"\bCLI(?:\s+approve)?\b|\b(?:canonical (?:writes|approvals)|approval)\b[^\n.]{0,24}\bCLI[- ]only\b",
    re.I,
)
REVISION_CUE = re.compile(r"替换|修订|更新|取代|revises|replaces", re.I)
OLD_RULE_CUE = re.compile(r"(?:替换|修订|取代)(?:了)?(?:之前|此前|原有|旧版)|\b(?:revises|replaces) the (?:old|previous)\b", re.I)


def normalized_title(value):
    return re.sub(r"[^\w]+", "", unicodedata.normalize("NFKC", value).casefold())


def _terms(text):
    result = set()
    text = URL_OR_LINK.sub("", text)
    for term in TERMS.findall(unicodedata.normalize("NFKC", text).casefold()):
        if term.isascii():
            if len(term) >= 2 and term not in CONTENT_STOP:
                result.add(term)
        else:
            result.update(term[i:i + 2] for i in range(len(term) - 1))
    return result


def _coverage(left, right):
    return len(left & right) / max(1, min(len(left), len(right)))


def _sentences(item, *, keep_refs=False):
    title = item["title"]
    text = title + "\n" + cleaned_text(item["body"], title, keep_refs=keep_refs, ident=item.get("id"))
    return list(dict.fromkeys(line.strip(" -#*\t") for line in re.split(r"[\n。；!?]+", text)
                              if 8 <= len(line.strip()) <= 550))


def _title_phrases(title):
    parts = TERMS.findall(URL_OR_LINK.sub("", title).casefold())
    phrases = {a + " " + b for a, b in zip(parts, parts[1:])
               if a.isascii() and b.isascii() and not ({a, b} & (CONTENT_STOP | {"knowledge", "node"}))}
    phrases.update(part[i:i + 3] for part in parts if not part.isascii() for i in range(len(part) - 2))
    return phrases


def _aligned_excerpt(left, right):
    best = (0, "", "")
    for a, a_terms in left:
        for b, b_terms in right:
            shared = len(a_terms & b_terms)
            if shared >= 5:
                weight = shared * shared / len(a_terms | b_terms)
                if weight > best[0]:
                    best = (weight, a, b)
    return best


def _relation(left, right):
    return left["id"] in right.get("supersedes", ()) or right["id"] in left.get("supersedes", ())


def _scope_compatible(left, right):
    return (left["scope"] == "global" or right["scope"] == "global"
            or (left["scope"], left["project"]) == (right["scope"], right["project"]))


def _opposing_statements(left, right, left_lines, right_lines):
    # Routing names in headings can refer to a worker while the rule text
    # concerns a router. Prefer statements from the card itself.
    left_title, right_title = (normalized_title(item["title"]) for item in (left, right))
    left_lines = [(line, terms) for line, terms in left_lines if normalized_title(line) != left_title]
    right_lines = [(line, terms) for line, terms in right_lines if normalized_title(line) != right_title]
    best = (0, None)
    for a, a_terms in left_lines:
        for b, b_terms in right_lines:
            shared = a_terms & b_terms
            if len(shared) < 2 or _coverage(a_terms, b_terms) < 0.12:
                continue
            for negative, positive in RULE_ACTIONS:
                if ((re.search(negative, a, re.I) and not re.search(negative, b, re.I)
                     and re.search(positive, b, re.I))
                        or (re.search(negative, b, re.I) and not re.search(negative, a, re.I)
                            and re.search(positive, a, re.I))):
                    named_subject = _title_phrases(a) & _title_phrases(b)
                    rank = len(shared) * _coverage(a_terms, b_terms) + sum(
                        2 for phrase in named_subject if phrase.isascii())
                    if rank > best[0]:
                        best = (rank, [a, b])
    if best[1]:
        return best[1]
    # A later card can name its predecessor and explicitly revise the rule
    # without using a literal antonym. A mere cross-reference is insufficient.
    for old, new in ((left, right), (right, left)):
        newer = (new.get("created_at") or "") > (old.get("created_at") or "")
        same_subject = _title_phrases(old["title"]) & _title_phrases(new["title"])
        for line in _sentences(new, keep_refs=True):
            if ((old["id"] in line and REVISION_CUE.search(line))
                    or (newer and same_subject and OLD_RULE_CUE.search(line))):
                return [line if item is new else old["title"] for item in (left, right)]
    return None


def _stale_fact(item, *, node, web_approval):
    for sentence in _sentences(item):
        if re.search(r"当时|曾经|如果|假设|\b(?:if|previously|historically)\b", sentence, re.I):
            continue
        if node and NODE_MISSING.search(sentence):
            return (f"本机只读探针通过 shutil.which('node') 找到可执行文件 {node}。", sentence)
        if web_approval and CLI_ONLY.search(sentence):
            return ("当前仓库的本机 Web 控制台已注册 POST /api/proposals，并支持人工批准。", sentence)
    return None


def _node_executable():
    # launchd often omits shell-managed binaries from PATH.
    directories = ["/opt/homebrew/bin", "/usr/local/bin",
                   *(str(path) for path in sorted((Path.home() / ".nvm/versions/node").glob("*/bin")))]
    return shutil.which("node", path=os.pathsep.join([os.environ.get("PATH", os.defpath), *directories]))


def review_group(kind, items, note, *, similarity=None, excerpts=(), extra=None):
    items = sorted(items, key=lambda item: (item.get("created_at") or item["updated_at"] or "", item["id"]),
                   reverse=True)
    content = sorted((item["path"], item["content_hash"]) for item in items)
    version = sorted((item["path"], item["file_hash"]) for item in items)
    pairs = list(combinations(content, 2)) if len(content) > 1 else [content]
    fingerprints = [digest(json.dumps([kind, pair], ensure_ascii=False)) for pair in pairs]
    return {
        **(extra or {}), "id": digest(json.dumps([kind, version], ensure_ascii=False)),
        "type": kind, "fingerprints": fingerprints, "evidence_note": note, "similarity": similarity,
        "items": items, "excerpts": dict(excerpts),
    }


def dismissals(root):
    path = safe_path(root, DISMISSALS)
    if path != root / DISMISSALS:
        raise ValueError("conflict dismissal path cannot use symbolic links")
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def governance_groups(root, items, similarity, *, exact_groups=None, web_approval=False):
    """Join exact topic peers with local semantic and independently verified facts."""
    active = [item for item in items if item["status"] == "active"]
    wiki = [item for item in active if item["path"].startswith("wiki/")]
    groups, exact = [], set()
    visible = {item["path"]: item for item in active}
    exact_groups = conflict_groups(active) if exact_groups is None else exact_groups
    for group in exact_groups:
        if any(item["path"] not in visible for item in group["items"]):
            continue
        peers = [visible[item["path"]] for item in group["items"]]
        exact.update(frozenset((a["path"], b["path"])) for a, b in combinations(peers, 2))
        groups.append(review_group("policy_conflict", peers, "主题键、作用域和最高权威级别一致。",
                                   extra={key: group[key] for key in ("topic_key", "scope", "project")}))

    node = _node_executable()
    for item in wiki:
        fact = _stale_fact(item, node=node, web_approval=web_approval)
        if fact:
            note, sentence = fact
            groups.append(review_group("stale_fact", [item], note, excerpts=[(item["id"], sentence)]))

    contents = {item["path"]: content_parts(item) for item in items}
    content_similarity = ContentSimilarity(items)
    summaries = {path: _terms(body[:1000]) for path, (_, body) in contents.items()}
    titles = {item["path"]: _terms(item["title"]) for item in items}
    phrases = {item["path"]: _title_phrases(item["title"]) for item in items}
    lines = {item["path"]: [(line, _terms(line)) for line in _sentences(item)] for item in items}
    linked_sentences = {item["path"]: _sentences(item, keep_refs=True) for item in wiki}
    for left, right in combinations(wiki, 2):
        a, b = left["path"], right["path"]
        if frozenset((a, b)) in exact or _relation(left, right):
            continue
        if not compatible_projects(left, right) or not content_similarity.score(a, b):
            continue
        score = similarity(a, b)
        if score is None or score < .90:
            continue
        shared_title = titles[a] & titles[b]
        title_close = len(shared_title) >= 2 and _coverage(titles[a], titles[b]) >= .28
        body_close = _coverage(summaries[a], summaries[b]) >= .25
        explicit_link = left["id"] in right["body"] or right["id"] in left["body"]
        named_topic = bool(phrases[a] & phrases[b])
        if (score >= .92 and _scope_compatible(left, right)
                and (title_close or body_close or explicit_link or named_topic)):
            opposite = _opposing_statements(left, right, lines[a], lines[b])
            if opposite:
                groups.append(review_group("policy_conflict", [left, right], "发现可能互斥的规则或未建立替代关系的修订。",
                                           similarity=score, excerpts=zip((left["id"], right["id"]), opposite)))
                continue
        alignment, excerpt_a, excerpt_b = _aligned_excerpt(lines[a], lines[b])
        similar_preferences = (left["type"] == right["type"] == "preference" and score >= .92
                               and (bool(shared_title) or left["scope"] != right["scope"])
                               and _coverage(summaries[a], summaries[b]) >= .12 and alignment >= .5)
        same_type = left["type"] == right["type"]
        if same_type and (named_topic and alignment >= 1 or title_close and body_close and score >= .92
                          or similar_preferences):
            groups.append(review_group("active_overlap", [left, right], "标题、摘要或主题实体重合，需核对各自的适用范围。",
                                       similarity=score, excerpts=[(left["id"], excerpt_a), (right["id"], excerpt_b)]))

    proposals = [item for item in items if item["path"].startswith("inbox/proposals/")]
    for proposal in proposals:
        matches = []
        for other in wiki:
            a, b = proposal["path"], other["path"]
            declared = proposal["id"] in other.get("supersedes", ()) or any(
                proposal["id"] in line and re.search(r"取代|替代|替换|覆盖|supersedes|replaces", line, re.I)
                for line in linked_sentences[b])
            related = compatible_projects(proposal, other) and content_similarity.score(a, b)
            if not declared and not related:
                continue
            score = similarity(a, b) if related else None
            same_title = normalized_title(proposal["title"]) == normalized_title(other["title"])
            aligned = bool(phrases[a] & phrases[b]) and _aligned_excerpt(lines[a], lines[b])[0] >= 1.5
            if declared or (score is not None and score >= .92 and (same_title or aligned)):
                matches.append((declared, score if score is not None else -1, other["path"], other))
        if matches:
            declared, score, _, other = max(matches, key=lambda match: match[:3])
            note = "正式卡记录了对此待审提案的替代关系。" if declared else "待审提案与正式卡内容重合，请核对差异后裁决。"
            groups.append(review_group("inbox_redundant", [proposal, other], note,
                                       similarity=score if score >= 0 else None, extra={"kept_path": other["path"]}))

    captures = [item for item in items if item["path"].startswith("inbox/needs-review/")]
    for left, right in combinations(captures, 2):
        a, b = left["path"], right["path"]
        if not compatible_projects(left, right):
            continue
        left_versions, right_versions = (set(VERSION.findall(item["title"])) for item in (left, right))
        if left_versions and right_versions and left_versions.isdisjoint(right_versions):
            continue
        left_core, right_core = contents[a][1], contents[b][1]
        left_terms, right_terms = _terms(left_core), _terms(right_core)
        substantial = min(len(left_terms - {"summary", "key", "points", "knowledge", "node"}),
                          len(right_terms - {"summary", "key", "points", "knowledge", "node"})) >= 8
        if not substantial:
            continue
        score = similarity(a, b) if content_similarity.score(a, b) else None
        if left_core == right_core or (score is not None and score >= .93 and _coverage(left_terms, right_terms) >= .62):
            groups.append(review_group("inbox_redundant", [left, right], "采集内容存在重复，请核对各条保留的来源和细节。",
                                       similarity=score))
    ignored = dismissals(root)
    return sorted((group for group in groups if any(key not in ignored for key in group["fingerprints"])),
                  key=lambda group: (GOVERNANCE_TYPES.index(group["type"]), -len(group["items"]),
                                     -(group["similarity"] or 0), group["id"]))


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


def _den_json(value, default=None):
    try:
        return json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return default


def _den_conditions(left, right):
    if not left or not right:
        return True
    a, b = _den_json(left), _den_json(right)
    if isinstance(a, dict) and isinstance(b, dict):
        return all(a[key] == b[key] for key in a.keys() & b.keys())
    return left.strip().casefold() == right.strip().casefold()


def _den_overlap(left, right):
    start = max(left["effective_from"] or "", right["effective_from"] or "")
    end = min(left["effective_to"] or "9999-12-31", right["effective_to"] or "9999-12-31")
    return start < end


def _den_objects_conflict(left, right):
    from memory_den_claims import MULTI_VALUE, compare_admin_regions, normalize_label

    a, b = (_den_json(row["object_json"], row["object_json"]) for row in (left, right))
    if a is None or b is None:
        return False
    exclusive = left["predicate_key"] not in MULTI_VALUE
    if isinstance(a, dict) and isinstance(b, dict):
        au, bu = (normalize_label(str(value.get("unit", ""))) for value in (a, b))
        if au != bu:
            return False
        exclusive = a.get("exclusive", exclusive) and b.get("exclusive", exclusive)
        a, b = (value.get("value", value) for value in (a, b))
    if isinstance(a, str) and isinstance(b, str):
        if left["predicate_key"] == "location" and compare_admin_regions(a, b) == "same":
            return left["polarity"] != right["polarity"]
        if a[:4].isdigit() and b[:4].isdigit() and (
                a.startswith(b + "-") or b.startswith(a + "-")):
            return False  # Compatible year and more precise date.
        a, b = (normalize_label(value) for value in (a, b))
    if a == b:
        return left["polarity"] != right["polarity"]
    return exclusive and left["polarity"] == right["polarity"] == 1


def _den_homonyms(entities):
    from memory_den_claims import normalize_label

    by_label = defaultdict(set)
    for ident, entity in entities.items():
        labels = _den_json(entity["aliases_json"], []) or []
        if not isinstance(labels, list):
            labels = []
        for value in [entity["canonical_name"], *labels]:
            if isinstance(value, str) and normalize_label(value):
                by_label[normalize_label(value)].add(ident)
    examined = set()
    for matches in by_label.values():
        for pair in combinations(sorted(matches), 2):
            if pair in examined:
                continue
            examined.add(pair)
            a, b = (entities[ident] for ident in pair)
            a_ids, b_ids = (_den_json(e["identifiers_json"], {}) or {} for e in (a, b))
            incompatible = (isinstance(a_ids, dict) and isinstance(b_ids, dict)
                            and any(a_ids[key] != b_ids[key] for key in a_ids.keys() & b_ids.keys()))
            typed = a["entity_type"] not in {"unknown", ""} and b["entity_type"] not in {"unknown", ""}
            if incompatible or (typed and a["entity_type"] != b["entity_type"]):
                yield pair


def _den_explained(left, right, supports, edges, revisions):
    a, b = left["claim_id"], right["claim_id"]
    endpoints = []
    for ident, claim in ((a, left), (b, right)):
        sources, spans = supports[ident]
        endpoints.append({("claim", ident), ("entity", claim["subject_entity_id"]),
                          *(("source", source) for source in sources),
                          *(("span", span) for span in spans)})
    first, second = endpoints
    for src, dst in edges:
        if src == dst or src[0] == dst[0] == "entity":
            continue
        if (src in first and dst in second) or (dst in first and src in second):
            return True
    return any((x, y) in revisions or (y, x) in revisions for x in supports[a][0] for y in supports[b][0])


def _revision_pairs(prior):
    """Only traverse the authorized subgraph, including visible indirect revisions."""
    for sid in prior:
        parent = prior[sid]
        visited = {sid}
        while parent in prior and parent not in visited:
            yield sid, parent
            visited.add(parent)
            parent = prior[parent]


def find_claim_conflicts(conn, *, project, visible_claim_ids, as_of=None, nli=None):
    """Detect conflicts and homonyms inside an already authorized claim set."""
    import memory_den as den
    from memory_den_query import _records

    den.project_name(project)
    ids = sorted(set(visible_claim_ids))
    if not ids:
        return {"contested": [], "ambiguous_homonym": []}
    day = den.effective_date(as_of)
    claims = {row["claim_id"]: row for row in _records(conn, """
        SELECT c.*, e.canonical_name, e.entity_type, e.aliases_json, e.identifiers_json
        FROM memory_claims c JOIN den_entities e ON e.entity_id = c.subject_entity_id AND e.project = c.project
        WHERE c.project = ? AND c.claim_id IN (SELECT value FROM json_each(?))
          AND c.support_status IN ('verified','contested') AND c.predicate_key <> ''
          AND c.polarity IN (-1, 1) AND c.object_json IS NOT NULL
          AND (? = '' OR ((c.effective_from = '' OR c.effective_from <= ?)
                      AND (c.effective_to = '' OR ? < c.effective_to)))
        ORDER BY c.claim_id""", (project, den.json_text(ids), day, day, day))}
    supports = defaultdict(lambda: (set(), set()))
    stale = set()
    for cid, sid, source, expected, actual in conn.execute("""
        SELECT p.claim_id, p.span_id, s.source_id, p.quote_hash_at_compile, s.quote_hash
        FROM den_claim_spans p JOIN evidence_spans s USING(span_id)
        WHERE p.claim_id IN (SELECT value FROM json_each(?)) AND s.project = ?
        """, (den.json_text(list(claims)), project)):
        if expected != actual:
            stale.add(cid)
        else:
            supports[cid][0].add(source)
            supports[cid][1].add(sid)
    claims = {cid: row for cid, row in claims.items() if cid in supports and cid not in stale}
    by_entity, by_slot = defaultdict(list), defaultdict(list)
    entities = {}
    for cid, row in claims.items():
        entity = row["subject_entity_id"]
        entities[entity] = row
        by_entity[entity].append(cid)
        by_slot[entity, row["predicate_key"]].append(row)
    homonyms = [{"kind": "ambiguous_homonym", "entity_ids": list(pair),
                 "claim_ids": sorted(by_entity[pair[0]] + by_entity[pair[1]])}
                for pair in _den_homonyms(entities)]
    visible_spans = set().union(*(supports[cid][1] for cid in claims))
    edges = [((sk, si), (dk, di)) for sk, si, dk, di, span_id in conn.execute("""
        SELECT src_kind, src_id, dst_kind, dst_id, span_id FROM den_relations
        WHERE project = ? AND predicate IN ('supersedes', 'exception_to')""", (project,)) if span_id in visible_spans]
    visible_sources = set().union(*(supports[cid][0] for cid in claims))
    revisions = set(_revision_pairs({sid: prior for sid, prior in conn.execute(
        "SELECT source_id, supersedes_source_id FROM den_sources WHERE project = ?", (project,))
                 if sid in visible_sources}))
    contested = []
    for peers in by_slot.values():
        for left, right in combinations(peers, 2):
            if not (_den_overlap(left, right) and _den_conditions(left["scope_condition"], right["scope_condition"])
                    and _den_objects_conflict(left, right) and not _den_explained(left, right, supports, edges, revisions)):
                continue
            pair = sorted([left["claim_id"], right["claim_id"]])
            contested.append({"kind": "contested", "claim_ids": pair, "method": "slot",
                              "source_ids": sorted(supports[pair[0]][0] | supports[pair[1]][0])})
    # NLI is reserved for unstructured excerpts. All selected facts above have
    # typed objects; cross-predicate comparisons cannot override that contract.
    if not day:
        conn.executemany("INSERT OR IGNORE INTO den_homonyms VALUES (?, ?, ?)",
                         ((project, *decision["entity_ids"]) for decision in homonyms))
        conn.executemany("UPDATE memory_claims SET support_status = 'contested' WHERE claim_id = ?",
                         ((cid,) for decision in contested for cid in decision["claim_ids"]))
    return {"contested": contested, "ambiguous_homonym": homonyms}


def _masked_rows(rows, masks):
    """Preserve the character coordinates of surviving evidence after masking."""
    result = []
    for row in rows:
        text = row["text"]
        if cuts := masks.get(row["span_id"]):
            chars = list(text)
            for start, end in cuts:
                if 0 <= start < end <= len(chars):
                    chars[start:end] = "\n" + " " * (end - start - 1)
            text = "".join(chars)
        if text.strip():
            result.append(dict(row, text=text))
    return result


def _focus_window(text, terms, max_chars=220):
    """Return a literal quote and its unmodified span-relative start."""
    best, score = ("", 0), -1
    for match in re.finditer(r".+?(?:[。！？\n]|[.!?](?=\s|$)|$)", text):
        sentence = match[0].strip()
        if not sentence:
            continue
        overlap = len(terms & set(content_words(sentence)))
        if overlap > score:
            best = (sentence[:max_chars], match.start() + match[0].find(sentence))
            score = overlap
    return best


def _era_fingerprint(text):
    """Extract birth/death lifespan years to separate homonyms from different eras."""
    births, deaths = set(), set()
    for match in re.finditer(
        r"\(\s*(?:[^()]{0,32}?)?\b(1[4-9]\d{2}|20[0-2]\d)\s*[–—-]\s*(?:[^()]{0,25}?)?\b(1[4-9]\d{2}|20[0-2]\d)\s*\)",
        text or "", re.IGNORECASE,
    ):
        b, d = int(match.group(1)), int(match.group(2))
        if b <= d:
            births.add(b)
            deaths.add(d)
    for match in re.finditer(
        r"\b(?:born|date of birth)\s*(?:on\s+|in\s+|[:=]\s*)?(?:[A-Za-z]+\s+\d{1,2},?\s+|(?:\d{1,2}\s+[A-Za-z]+\s+))?(1[4-9]\d{2}|20[0-2]\d)\b",
        text or "", re.IGNORECASE,
    ):
        births.add(int(match.group(1)))
    for match in re.finditer(
        r"\b(?:died|date of death)\s*(?:on\s+|in\s+|[:=]\s*)?(?:[A-Za-z]+\s+\d{1,2},?\s+|(?:\d{1,2}\s+[A-Za-z]+\s+))?(1[4-9]\d{2}|20[0-2]\d)\b",
        text or "", re.IGNORECASE,
    ):
        deaths.add(int(match.group(1)))
    return {"births": births, "deaths": deaths, "all": births | deaths}


def _incompatible_eras(left_era, right_era, *, query=None, predicates=()):
    """Separate different-era homonyms without using the queried answer date itself."""
    predicates = set(predicates or ())
    if predicates == {"death_date"}:
        lb, rb = left_era["births"], right_era["births"]
        return bool(lb and rb and not (lb & rb) and abs(min(lb) - min(rb)) >= 20 and abs(max(lb) - max(rb)) >= 20)
    if predicates == {"birth_date"}:
        ld, rd = left_era["deaths"], right_era["deaths"]
        return bool(ld and rd and not (ld & rd) and abs(min(ld) - min(rd)) >= 20 and abs(max(ld) - max(rd)) >= 20)
    left_years, right_years = left_era["all"], right_era["all"]
    if not left_years or not right_years or (left_years & right_years):
        return False
    if query and re.search(r"\b(?:when|year|born|die|died|birth|death|built|founded|incorporated)\b", query, re.IGNORECASE):
        return False
    return abs(min(left_years) - min(right_years)) >= 35 and abs(max(left_years) - max(right_years)) >= 35


def _text_qualifiers(text):
    """Extract parenthetical, appositive, and ordinal entity qualifiers to guard homonyms."""
    qualifiers = defaultdict(set)
    for match in re.finditer(r"([A-Z][A-Za-z0-9'\" -]{1,40})\s*\(([^()]{2,32})\)", text or ""):
        name = " ".join(match.group(1).strip(" \"'").casefold().split())
        qual = " ".join(match.group(2).strip().casefold().split())
        if name and qual and not qual.isdigit():
            qualifiers[name].add(qual)
    for match in re.finditer(r"\b([A-Z][A-Za-z]{2,24})\s+of\s+([A-Z][A-Za-z]{2,24})\b", text or ""):
        name = match.group(1).strip().casefold()
        place = match.group(2).strip().casefold()
        if name not in {"the", "university", "state", "city", "town", "county", "province", "republic", "united"}:
            qualifiers[f"of:{name}"].add(place)
    for match in re.finditer(r"\b(\d+(?:st|nd|rd|th))\s+(Viscount|Baron|Earl|Duke|Marquess|Pope|King)\b", text or "", re.IGNORECASE):
        prefix = (text or "")[max(0, match.start() - 48):match.start()]
        if re.search(r"\b(?:follows|followed by|preceded by|succeeded by|son of|father of|brother of)\b", prefix, re.IGNORECASE):
            continue
        qualifiers[f"ord:{match.group(2).casefold()}"].add(match.group(1).casefold())
    return qualifiers


def _geo_kinds(text):
    lower = (text or "").casefold()
    kinds = set()
    for kind in ("village", "township", "province", "county", "municipality", "commune", "borough"):
        if re.search(rf"\b(?:is a(?:n)?\s+(?:civil\s+|unincorporated\s+|incorporated\s+)?|as a(?:n)?\s+|this\s+){kind}\b", lower):
            kinds.add(kind)
    return kinds


def _incompatible_qualifiers(left_q, right_q):
    for name in left_q.keys() & right_q.keys():
        if left_q[name] and right_q[name] and left_q[name].isdisjoint(right_q[name]):
            return True
    return False


def find_nli_span_conflicts(
    conn,
    *,
    project,
    visible_source_ids=None,
    query=None, model_version=None, dimensions=None,
    homonym_source_pairs=(), excluded_windows=None, typed_predicates=(),
    revisions=(),
    nli=None,
    max_pairs=32,
    min_similarity=None,
    min_context_overlap=2,
    contradiction_threshold=0.90,
    min_bidirectional_contradiction=0.45,
    entailment_cap=0.12,
    diagnostics=None,
):
    """Two-stage conflict detection: graph/E5 candidate pruning -> bidirectional ONNX NLI."""
    import memory_den as den
    import memory_embeddings as embeddings
    from memory_den_query import _records, fact_predicates
    import memory_disputes as review

    if diagnostics is not None:
        diagnostics.update(model="unavailable", scored_windows=0, omitted_windows=0)
    if nli is None or not nli.available():
        return []
    if diagnostics is not None:
        diagnostics["model"] = "available"
    den.project_name(project)
    if visible_source_ids is not None:
        source_ids = sorted(set(visible_source_ids))
        if len(source_ids) < 2:
            return []
        span_rows = _records(conn, """
            SELECT s.span_id, s.source_id, s.seq_no, s.text, d.supersedes_source_id, d.visibility
            FROM evidence_spans s JOIN den_sources d USING(source_id)
            WHERE s.project = ? AND s.source_id IN (SELECT value FROM json_each(?)) AND s.text <> ''
            ORDER BY s.source_id, s.seq_no""", (project, den.json_text(source_ids)))
    else:
        span_rows = _records(conn, """
            SELECT s.span_id, s.source_id, s.seq_no, s.text, d.supersedes_source_id, d.visibility
            FROM evidence_spans s JOIN den_sources d USING(source_id)
            WHERE s.project = ? AND s.text <> ''
            ORDER BY s.source_id, s.seq_no""", (project,))
    if not span_rows:
        return []

    by_source = defaultdict(list)
    rev_pairs = {tuple(sorted(pair)) for pair in revisions if len(pair) == 2}
    prior = {row["source_id"]: row["supersedes_source_id"] for row in span_rows}
    rev_pairs.update(tuple(sorted(pair)) for pair in _revision_pairs(prior))
    for row in span_rows:
        by_source[row["source_id"]].append(row)
    if len(by_source) < 2:
        return []

    homonym_pairs = {tuple(sorted(pair)) for pair in homonym_source_pairs if len(pair) == 2}
    # Do not expand persisted entity-level homonyms into whole-document exclusions.
    # Authorized query callers provide exact claim ranges keyed by opposing source.
    excluded = defaultdict(lambda: defaultdict(set))
    for (span, against), cuts in (excluded_windows or {}).items():
        excluded[against][span].update(cuts)

    # Load span embeddings if available for fast cosine pruning.
    import struct

    all_span_ids = [row["span_id"] for row in span_rows]
    vectors = {}
    blobs = {}
    spec = embeddings.resolve_spec(Path(__file__).resolve().parents[1])
    for span_id, blob, prefix, text, digest in conn.execute("""
        SELECT v.span_id, v.embedding, s.contextual_prefix, s.text, v.content_hash
        FROM evidence_span_embeddings v JOIN evidence_spans s USING(span_id)
        JOIN den_sources d USING(source_id) WHERE v.model_name=? AND length(v.embedding)=?
        AND v.source_hash=d.content_hash AND v.span_id IN (SELECT value FROM json_each(?))""",
        (model_version or spec["version"], (dimensions or spec["dimensions"])*4, den.json_text(all_span_ids))):
        if den.embedding_hash(prefix,text) != digest:
            continue
        blobs[span_id] = blob
        vectors[span_id] = struct.unpack(f"<{len(blob) // 4}f", blob)

    # Pick one representative span & focused snippet per source.
    reps = {}
    q_words = set(content_words(query or ""))
    focus_terms = q_words.difference(typed_predicates) or q_words
    predicates = fact_predicates(query or "")
    masked = set()
    for sid in by_source:
        if any(row["span_id"] in excluded[None] for row in by_source[sid]):
            masked.add(sid)
        by_source[sid] = _masked_rows(by_source[sid], excluded[None])

    def representative(sid, against):
        rows = by_source[sid]
        if against in excluded and any(row["span_id"] in excluded[against] for row in rows):
            rows = _masked_rows(rows, excluded[against])
        elif sid in reps:
            return reps[sid]
        if not rows:
            return None
        focused = review.sections(rows, predicates, q_words, content_words)
        if q_words and len(rows) > 1:
            focused_span = focused["span_id"] if focused else None
            best = max(
                rows,
                key=lambda r: (
                    r["span_id"] == focused_span,
                    len(q_words & set(content_words(r["text"]))),
                    -r["seq_no"],
                ),
            )
        else:
            best = rows[0]
        lead_rows = list(rows[:3])
        if best not in lead_rows:
            lead_rows.append(best)
        full_text = " ".join(r["text"] for r in lead_rows)
        snippet, offset = _focus_window(best["text"], q_words)
        full_words = set(content_words(full_text))
        if ((sid in masked or rows is not by_source[sid]) and focus_terms and
                not focus_terms.intersection(full_words) and (not focused or focus_terms != q_words)):
            # A shared predicate alone cannot re-open a different subject after
            # masking the only relevant statement in this source.
            return None
        result = {
            "offset": offset, "source_id": sid,
            "span_id": best["span_id"],
            "snippet": snippet,
            "words": set(content_words(snippet)),
            "context_words": full_words - q_words,
            "visibility":best["visibility"],
            "text":full_text,
            "focused":focused,
            "aligned": review.aligned_windows(rows, q_words, content_words) if len(q_words) >= 2 else {},
            "vector": vectors.get(best["span_id"]),
            "blob": blobs.get(best["span_id"]),
            "qualifiers": _text_qualifiers(full_text),
            "geo_kinds": _geo_kinds(full_text),
            "era_years": _era_fingerprint(full_text),
        }

        if rows is by_source[sid]:
            reps[sid] = result
        return result

    # Stage 1: Graph/E5 same-entity candidate pruning + homonym guard.
    candidates, alternatives = [], []
    asks_location = bool(predicates & {"location", "birthplace"}) or bool(
        query and re.search(r"\bwhere\b[^?]*\b(?:located|situated|based|born)\b", query, re.IGNORECASE)
    )
    for left_sid, right_sid in combinations(sorted(by_source), 2):
        pair_key = (left_sid, right_sid)
        if pair_key in rev_pairs or pair_key in homonym_pairs:
            continue
        left = representative(left_sid, right_sid)
        right = representative(right_sid, left_sid)
        if not left or not right or left["visibility"] != right["visibility"]:
            continue
        if not left["snippet"] or not right["snippet"]:
            continue
        if _incompatible_qualifiers(left["qualifiers"], right["qualifiers"]):
            continue
        if not asks_location and left["geo_kinds"] and right["geo_kinds"] and left["geo_kinds"].isdisjoint(right["geo_kinds"]):
            continue
        if _incompatible_eras(left["era_years"], right["era_years"], query=query, predicates=predicates):
            continue
        shared_context = len(left["context_words"] & right["context_words"])
        if (review.different_periods(left["snippet"],right["snippet"])
                or review.separate_context(left["text"],right["text"],predicates,query=query)):
            continue
        if predicates == {"sport"} and not any(
                q_words & set(content_words(x["text"])) - {"sport","associated"} for x in (left,right)):
            continue
        if left["vector"] is not None and right["blob"] is not None:
            sim = embeddings.cosine(left["vector"], right["blob"])
            floor = min_similarity if min_similarity is not None else (0.62 if len(left["vector"]) >= 1024 else 0.84)
            regular = sim >= floor and shared_context >= min_context_overlap
        else:
            union = left["words"] | right["words"]
            sim = len(left["words"] & right["words"]) / max(1, len(union))
            regular = sim >= 0.15
        if min_similarity is not None and sim < min_similarity:
            continue
        if regular and left["snippet"].strip().casefold()!=right["snippet"].strip().casefold():
            candidates.append((sim, left, right))
        for anchors, first in left["aligned"].items():
            other = right["aligned"].get(anchors)
            if not other or first == left["focused"] and other == right["focused"]:
                continue
            a, b = first["snippet"], other["snippet"]
            if (a.casefold() == b.casefold() or (a, b) == (left["snippet"], right["snippet"])
                    or review.different_periods(a, b)):
                continue
            x, y = set(content_words(a)), set(content_words(b))
            overlap = len(x & y) / max(1, len(x | y))
            if overlap >= 0.5:
                alternatives.append((overlap, dict(left, **first), dict(right, **other)))
        if shared_context >= min_context_overlap:
            for one,two in review.substitutions(left["snippet"],right["snippet"])[:1]:
                # A normalized substitution is derived from its original window.
                alternatives.append((sim, dict(left, snippet=one, quote=left["snippet"]),
                                     dict(right, snippet=two, quote=right["snippet"])))
        focus_a, focus_b = left["focused"], right["focused"]
        if focus_a and focus_b and (regular or shared_context>=min_context_overlap or
                len(q_words & set(content_words(left["text"])) & set(content_words(right["text"])))>=2):
            a,b = focus_a["snippet"],focus_b["snippet"]
            if (a.casefold()!=b.casefold() and not review.different_periods(a,b)
                    and (a,b)!=(left["snippet"],right["snippet"])):
                alternatives.append((sim,dict(left,**focus_a),dict(right,**focus_b)))

    candidates.extend(alternatives)
    if not candidates:
        return []
    candidates.sort(key=lambda item: item[0], reverse=True)
    if diagnostics is not None:
        diagnostics["omitted_windows"] = max(0, len(candidates) - max_pairs)
    candidates = candidates[:max_pairs]

    # Stage 2: Bidirectional ONNX NLI adjudication.
    scored = nli.score_contradiction_pairs([(left["snippet"], right["snippet"]) for _, left, right in candidates])
    if scored is None or len(scored) != len(candidates):
        if diagnostics is not None:
            diagnostics["model"] = "scoring_failed"
        return []
    if diagnostics is not None:
        diagnostics["scored_windows"] = len(scored)
    contested, emitted = [], set()
    for (sim, left, right), score in zip(candidates, scored):
        windows = [dict(source_id=w["source_id"], span_id=w["span_id"], start=w["offset"],
                        end=w["offset"] + len(w.get("quote", w["snippet"]))) for w in (left, right)]
        key = tuple((w["span_id"], w["start"], w["end"]) for w in windows)
        if key in emitted:
            continue
        if (score["contradiction"] >= contradiction_threshold
                and score["min_contradiction"] >= min_bidirectional_contradiction
                and score["entailment"] <= entailment_cap):
            emitted.add(key)
            contested.append({
                "kind": "contested",
                "method": "nli_span", "windows": windows,
                "source_ids": [left["source_id"], right["source_id"]],
                "span_ids": [left["span_id"], right["span_id"]],
                "similarity": round(float(sim), 4),
                "contradiction_score": round(score["contradiction"], 4),
                "entailment_score": round(score["entailment"], 4),
            })
    return contested


def reconcile_den_claims(conn, *, project, nli=None):
    """Rebuild persisted decisions without leaking conflicts across visibility levels."""
    conn.execute("DELETE FROM den_homonyms WHERE project = ?", (project,))
    conn.execute("UPDATE memory_claims SET support_status = 'verified' "
                 "WHERE project = ? AND support_status = 'contested'", (project,))
    groups = defaultdict(list)
    for cid, lower, higher in conn.execute("""
        SELECT c.claim_id, min(d.visibility), max(d.visibility)
        FROM memory_claims c JOIN den_claim_spans USING(claim_id)
        JOIN evidence_spans s USING(span_id) JOIN den_sources d USING(source_id)
        WHERE c.project = ? AND c.support_status = 'verified' AND c.subject_entity_id IS NOT NULL
        GROUP BY c.claim_id""", (project,)):
        if lower == higher:
            groups[lower].append(cid)
    return [{**pair, "visibility": visibility} for visibility, ids in groups.items()
            for pair in find_claim_conflicts(conn, project=project, visible_claim_ids=ids, nli=nli)["contested"]]
