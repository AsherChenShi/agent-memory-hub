"""Authorized retrieval and bounded evidence graph traversal."""
import datetime as dt
import json
import re
from collections import Counter, defaultdict
from itertools import combinations
from math import fsum
from urllib.parse import urlsplit

import memory_den as den
import memory_embeddings as embeddings
import memory_reranker
import memory_semantics
from memory_den_ingest import can_access
from memory_episodes import identifier
from memory_similarity import STOP

SEEDS = 60
MULTI_SOURCE_SEEDS = 180
TOP_K = 10
EDGE_LIMIT = 300
TRACE_LIMIT = 120
TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
FACET_BREAK = re.compile(r"[,;；，]|\b(?:while|whereas|but|and)\b", re.IGNORECASE)
ANSWER_TYPE = re.compile(
    r"^\s*(?:which|what)\s+(?:person|people|character|individual|company|organization|entity|place|city|country)\s+",
    re.IGNORECASE,
)
KINDS = {"source", "span", "claim", "entity", "event"}


def words(value):
    return tuple(TOKEN.findall(value.casefold()))


def keywords(value):
    return tuple(dict.fromkeys(word for word in words(value) if word not in STOP and len(word) > 1))


def _bounded(value, name, maximum):
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return min(value, maximum)


def _records(conn, sql, parameters=()):
    cursor = conn.execute(sql, parameters)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def _authors(conn, mcp, project, agent, as_of, source_id=None, sensitivity=None):
    den.project_name(project)
    if source_id is not None:
        identifier(source_id)
    if not isinstance(agent, str):
        raise ValueError("DEN agent must be a string")
    date = den.effective_date(as_of) or dt.date.today().isoformat()
    rows = _records(conn, "SELECT * FROM den_sources WHERE project = ? AND (effective_date = '' OR effective_date <= ?) "
                    "AND (? IS NULL OR source_id = ?) ORDER BY source_id", (project, date, source_id, source_id))
    return {row["source_id"]: row for row in rows if (not sensitivity or row["visibility"] == sensitivity) and can_access(mcp, row, agent)}, date


def _visible_spans(conn, authors):
    return {row["span_id"]: row for row in _records(conn, """SELECT * FROM evidence_spans
        WHERE source_id IN (SELECT value FROM json_each(?)) AND text <> '' ORDER BY source_id, seq_no""",
                                                  (json.dumps(list(authors)),)) if
            row["project"] == authors[row["source_id"]]["project"]}


def _phrase_score(terms, target):
    overlap = terms.intersection(keywords(target))
    return len(overlap) * len(overlap) / max(1, len(keywords(target)))


def structure_seeds(question, spans, sources):
    terms = set(keywords(question))
    if not terms:
        return []
    title_scores = {sid: _phrase_score(terms, row["title"]) for sid, row in sources.items()}
    ordered = []
    section_scores = {}
    for ident, row in spans.items():
        key = (row["source_id"], row["section_path"])
        if key not in section_scores:
            section_scores[key] = _phrase_score(terms, row["section_path"])
        section = section_scores[key]
        score = title_scores[row["source_id"]] + section
        if score:
            # Title-only matches nominate a document lead. Other passages compete in BM25/E5.
            ordered.append((score, ident, row["source_id"], row["section_path"], row["seq_no"]))
    seen = set()
    result = []
    for _, ident, source, section, seq in sorted(ordered, key=lambda row: (-row[0], row[2], row[4])):
        if (source, section) not in seen:
            seen.add((source, section))
            result.append(ident)
    return result[:SEEDS]


def _fts_expression(question):
    terms = keywords(question) or words(question)
    return " OR ".join(f'"{term}"' for term in terms[:28])


def lexical_seeds(conn, question, spans, *, prefix=True):
    expression = _fts_expression(question)
    if not expression:
        return []
    table = "evidence_spans_fts"
    # BM25 corpus statistics and ranking are computed on authorized rows only.
    restricted = len(spans) != conn.execute("SELECT count(*) FROM evidence_spans_fts").fetchone()[0]
    if restricted:
        table = "den_authorized_fts"
        conn.execute(f"CREATE VIRTUAL TABLE temp.{table} USING fts5(span_id UNINDEXED, project UNINDEXED, "
                     "section_path, contextual_prefix, text)")
    try:
        if restricted:
            conn.executemany(f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?)", (
                (ident, row["project"], row["section_path"], row["contextual_prefix"], row["text"])
                for ident, row in spans.items()))
        rows = conn.execute(f"""SELECT span_id FROM {table} WHERE {table} MATCH ?
            ORDER BY bm25({table},0,0,0.65,{0.7 if prefix else 0},1.0), span_id LIMIT ?""",
                            (expression, SEEDS * 3))
        return [row[0] for row in rows if row[0] in spans]
    finally:
        if restricted:
            conn.execute(f"DROP TABLE temp.{table}")


def semantic_rankings(conn, questions, spans, embedder):
    if embedder is None or not embedder.available():
        return [[] for _ in questions]
    vectors = embedder.embed([question[:3500] for question in questions], "query")
    if not vectors:
        return [[] for _ in questions]
    source_ids = {row["source_id"] for row in spans.values()}
    model_version = getattr(embedder, "model_version", embeddings.MODEL_VERSION)
    dims = getattr(embedder, "dimensions", embeddings.DIMENSIONS)
    return embeddings.rank_span_vectors(
        conn, vectors, set(spans), source_ids, top_k=SEEDS * 3, model_name=model_version, dimensions=dims
    )


def question_facets(question):
    if len(keywords(question)) < 15:
        return []
    clauses = list(dict.fromkeys(part.strip() for part in FACET_BREAK.split(question)
                                 if len(keywords(part)) >= 4))
    return clauses[:4] if len(clauses) > 1 else []


def _date_allows(row, as_of):
    return (not row["effective_from"] or row["effective_from"] <= as_of) and (
        not row["effective_to"] or as_of < row["effective_to"])


FACT_QUESTIONS = {
    "birth_date": r"\bwhen\b.*\bborn\b|\bdate of birth\b",
    "birthplace": r"\bwhere\b.*\bborn\b|\bplace of birth\b",
    "death_date": r"\bwhen\b.*\b(?:die|died|death)\b|\bdate of death\b",
    "population": r"\bpopulation\b",
    "party": r"\bpolitical party\b",
    "location": r"\bwhere\b.*\b(?:located|based|situated)\b",
    "artist": r"\b(?:artist|performer|recorded)\b",
    "director": r"\bdirect(?:or|ors|ed)\b",
    "sport": r"\bsport\b",
    "feast_day": r"\bfeast day\b",
    "founded": r"\b(?:established|founded|incorporated|built)\b",
}


def fact_predicates(question):
    return {key for key, pattern in FACT_QUESTIONS.items() if re.search(pattern, question, re.I)}


def _mentions(question, name):
    # Whole words for tokenized names, substrings for unsegmented CJK text.
    phrase = " ".join(words(name))
    return bool(phrase) and (f" {phrase} " in f" {question} " or
                             (re.search(r"[\u3400-\u9fff]", phrase) and phrase in question))


def _answer_claims(rows, question):
    """Match authorized subjects and predicate labels; never infer facts from the question."""
    from memory_den_claims import CN_PREDICATES, admin_parts

    text = " ".join(words(question))
    requested = fact_predicates(question)
    requested.update(key for row in rows.values() if (key := row["predicate_key"]) and _mentions(text, key))
    requested.update(key for label, key in CN_PREDICATES.items() if label in text)
    terms = set(keywords(question)) - requested
    names, qualified = set(), defaultdict(dict)
    for row in rows.values():
        entity = row["subject_entity_id"]
        if not entity:
            continue
        aliases = json.loads(row["aliases_json"] or "[]")
        if not isinstance(aliases, list):
            aliases = []
        if any(_mentions(text, name) for name in [row["canonical_name"], *aliases] if isinstance(name, str)):
            names.add(entity)
        ids = json.loads(row["identifiers_json"] or "{}")
        if isinstance(ids, dict):
            labels = admin_parts(ids.get("qualifier"))
            score = sum(1 for label in labels if _mentions(text, label))
            if ids.get("external_id") and _mentions(text, ids["external_id"]):
                score = float("inf")
            if score:
                qualified[row["canonical_name"]][entity] = score

    result = set()
    for cid, row in rows.items():
        subject, key = row["subject_entity_id"], row["predicate_key"]
        if requested and key and key not in requested:
            continue
        specific = qualified.get(row["canonical_name"])
        if specific and specific.get(subject, 0) < max(specific.values()):
            continue
        if names and subject not in names:
            continue
        if not names and not specific:
            # A typed but unrelated sentence in a matching span is not an answer.
            evidence = set(keywords(row["statement"])) | set(keywords(row["canonical_name"] or ""))
            if terms and not terms.intersection(evidence):
                continue
        result.add(cid)
    return result, requested


def _claim_windows(row, anchors, spans):
    """Verbatim offsets relative to each authorized span, including repeated occurrences."""
    statement = row["statement"]
    if statement:
        meta = json.loads(row["compiler_meta_json"] or "{}")
        offsets = meta.get("offsets") if isinstance(meta, dict) else None
        for ref in sorted(anchors):
            span = spans[ref]
            if isinstance(offsets, list) and offsets:
                for start in offsets:
                    if type(start) is int and start >= 0 and span["text"].startswith(statement, start):
                        yield dict(source_id=span["source_id"], span_id=ref, start=start, end=start + len(statement))
                continue
            start = span["text"].find(statement)
            while start >= 0:
                end = start + len(statement)
                yield dict(source_id=span["source_id"], span_id=ref, start=start, end=end)
                start = span["text"].find(statement, end)


def _joint_assertions(row, values):
    """Accept a list or adjacent, explicitly conjoined objects, never an arbitrary 'and'."""
    from memory_den_claims import PATTERNS, normalize_label

    if len(values) > 1:
        yield values
    text = row["statement"]
    pattern = PATTERNS.get(row["predicate_key"])
    if not pattern:
        return
    # Two repeated predicate phrases may share the same subject. Intervening
    # conditions, separate clauses or a different subject invalidate this proof.
    matches = list(pattern.finditer(text))
    for a, b in zip(matches, matches[1:]):
        if text[a.end():b.start()].strip().casefold() == "and":
            yield {normalize_label(a["value"]), normalize_label(b["value"])}


def _multi_value_candidates(ids, claims, supports, windows, explanations, versions):
    """Positive values may coexist. Require support for that conclusion in this slot."""
    import memory_conflicts as conflicts
    from memory_den_claims import normalize_label
    from memory_disputes import different_periods

    values, assertions = {}, []
    superseded = {old for _, old in versions}
    for cid in sorted(ids):
        row = claims[cid]
        if row["polarity"] != 1 or row["object_json"] is None:
            continue
        obj = conflicts._den_json(row["object_json"], row["object_json"])
        if isinstance(obj, dict):
            obj = obj.get("value", obj)
        items = obj if isinstance(obj, list) else [obj]
        parts = frozenset(part for item in items for part in
                          (normalize_label(item).split(" and ") if isinstance(item, str) else [den.json_text(item)]))
        values[cid] = parts
        if windows[cid] and supports[cid][0].isdisjoint(superseded):
            assertions.extend((row, group) for group in _joint_assertions(row, parts))

    for a, b in combinations(values, 2):
        left, right = claims[a], claims[b]
        if len(supports[a][0] | supports[b][0]) < 2 or values[a] == values[b]:
            continue
        if not (conflicts._den_overlap(left, right)
                and conflicts._den_conditions(left["scope_condition"], right["scope_condition"])):
            continue
        if (conflicts._den_objects_conflict(left, right)
                or conflicts._den_explained(left, right, supports, explanations, versions)
                or different_periods(left["statement"], right["statement"])):
            continue
        union = values[a] | values[b]
        if any(witness["scope_condition"] == left["scope_condition"] == right["scope_condition"]
               and union <= asserted
               and not any(different_periods(witness["statement"], peer["statement"]) for peer in (left, right))
               for witness, asserted in assertions):
            continue
        yield dict(kind="unresolved", reason="coexistence_unproven", predicate_key=left["predicate_key"],
                   claim_ids=[a, b], source_ids=sorted(supports[a][0] | supports[b][0]),
                   span_ids=sorted(supports[a][1] | supports[b][1]), windows=windows[a] + windows[b])


def _same_window_pair(candidate, inferred):
    """Require both excerpts, not merely the same documents, to have been adjudicated."""
    return all(any(a["span_id"] == b["span_id"] and a["start"] < b["end"] and b["start"] < a["end"]
                   for a in candidate["windows"]) for b in inferred["windows"])


def _review(conn, project, candidates, sources, spans, as_of, edges, evidence, question, nli, embedder,
            *, include_projection=True):
    import memory_conflicts
    from memory_den_claims import MULTI_VALUE, compare_admin_regions

    selected = set(candidates[:12])
    allowed = {i for i, span in spans.items() if span["source_id"] in selected}
    # A claim cannot be reviewed when even one of its references is out of scope.
    rows = _records(conn, """
        SELECT c.*, e.canonical_name, e.aliases_json, e.identifiers_json, p.span_id, p.quote_hash_at_compile
        FROM memory_claims c JOIN den_claim_spans p USING(claim_id)
        LEFT JOIN den_entities e ON e.entity_id = c.subject_entity_id AND e.project = c.project
        WHERE c.project = ? AND c.support_status IN ('verified','contested')
          AND c.claim_id IN (SELECT claim_id FROM den_claim_spans
              WHERE span_id IN (SELECT value FROM json_each(?)))""", (project, den.json_text(sorted(allowed))))
    refs, stale, claims = defaultdict(set), set(), {}
    for row in rows:
        cid, ref = row["claim_id"], row["span_id"]
        if ref not in allowed or spans[ref]["quote_hash"] != row["quote_hash_at_compile"]:
            stale.add(cid)
        refs[cid].add(ref)
        claims[cid] = row
    claims = {cid: row for cid, row in claims.items() if cid not in stale and
              len({sources[spans[i]["source_id"]]["visibility"] for i in refs[cid]}) == 1}
    active = {cid: row for cid, row in claims.items() if _date_allows(row, as_of)}
    relevant, requested = _answer_claims(active, question)
    windows = {cid: list(_claim_windows(row, refs[cid], spans)) for cid, row in claims.items()}
    masks = defaultdict(set)

    def mask(items, against=None):
        for item in items:
            masks[item["span_id"], against].add((item["start"], item["end"]))

    def peers(ids):
        return [w for cid in sorted(ids) for w in windows[cid]]

    def mask_shared(items):
        for sid in {w["source_id"] for w in items}:
            mask((w for w in items if w["source_id"] != sid), sid)

    by_visibility, slots = defaultdict(list), defaultdict(list)
    for cid, row in claims.items():
        if cid not in relevant:
            mask(windows[cid])
            continue
        level = sources[spans[next(iter(refs[cid]))]["source_id"]]["visibility"]
        by_visibility[level].append(cid)
        if row["predicate_key"] and row["subject_entity_id"]:
            slots[level, row["subject_entity_id"], row["predicate_key"]].append(cid)
    pairs, ambiguities = [], []
    for ids in by_visibility.values():
        decision = memory_conflicts.find_claim_conflicts(
            conn, project=project, visible_claim_ids=ids, as_of=as_of)
        for pair in decision["contested"]:
            pairs.append(dict(pair, windows=peers(pair["claim_ids"])))
        for group in decision["ambiguous_homonym"]:
            by_key = defaultdict(list)
            for cid in group["claim_ids"]:
                by_key[claims[cid]["predicate_key"]].append(cid)
            for key, members in by_key.items():
                entities = {claims[cid]["subject_entity_id"]: claims[cid] for cid in members}
                if len(entities) < 2:
                    continue
                items = peers(members)
                mask_shared(items)
                qualifiers = [json.loads(row["identifiers_json"]).get("qualifier", "") for row in entities.values()]
                relation = compare_admin_regions(*qualifiers)
                # A location being asked for cannot itself disambiguate identity.
                reason = "distinct_entities"
                if key in requested and key in {"location", "birthplace"}:
                    reason = "answer_is_qualifier"
                elif relation in {"partial", "same"}:
                    reason = "incomplete_qualifier"
                ambiguities.append(dict(group, claim_ids=sorted(members), reason=reason, windows=items,
                                        source_ids=sorted({w["source_id"] for w in items}),
                                        span_ids=sorted({w["span_id"] for w in items})))

    revisions, explanations = set(), []
    for edge in edges:
        if edge["predicate"] not in ("exception_to", "supersedes") or edge["span_id"] not in allowed:
            continue
        ends = [(edge[k + "_kind"], edge[k + "_id"]) for k in ("src", "dst")]
        left, right = (evidence[end] for end in ends)
        if not (left <= allowed and right <= allowed):
            continue
        if len({sources[spans[i]["source_id"]]["visibility"] for i in left | right | {edge["span_id"]}}) != 1:
            continue
        explanations.append(ends)
        if all(kind == "source" for kind, _ in ends):
            revisions.add((ends[0][1], ends[1][1]))
            continue
        for (kind, ident), anchors, other in zip(ends, (left, right), (right, left)):
            # A local exception cannot resolve another sentence in the same document.
            if kind == "source":
                continue
            if kind == "claim":
                items = windows.get(ident, ())
            elif kind == "entity":
                items = peers(cid for cid, row in claims.items() if row["subject_entity_id"] == ident)
            else:
                items = [dict(span_id=i, start=0, end=len(spans[i]["text"])) for i in anchors]
            for sid in {spans[i]["source_id"] for i in other}:
                mask(items, sid)
    # Explain only the exact quotes for this opposing source. A value shared
    # with one peer may still be unresolved against a different assertion.
    supports = {cid: ({spans[i]["source_id"] for i in refs[cid]}, refs[cid]) for cid in relevant}
    versions = set(revisions)
    for level in by_visibility:
        versions.update(memory_conflicts._revision_pairs({
            sid: sources[sid]["supersedes_source_id"] for sid in selected if sources[sid]["visibility"] == level}))
    pending = []
    for (_, _, predicate), ids in slots.items():
        if predicate not in MULTI_VALUE:
            mask_shared(peers(ids))
            continue
        exposed = defaultdict(set)
        for candidate in _multi_value_candidates(ids, claims, supports, windows, explanations, versions):
            pending.append(candidate)
            a, b = candidate["claim_ids"]
            for own, other in ((a, b), (b, a)):
                for sid in supports[other][0]:
                    for w in windows[own]:
                        exposed[sid].add((w["span_id"], w["start"], w["end"]))
        items = peers(ids)
        for sid in {w["source_id"] for w in items}:
            mask((w for w in items if w["source_id"] != sid and
                  (w["span_id"], w["start"], w["end"]) not in exposed[sid]), sid)

    detail = {}
    inferred = memory_conflicts.find_nli_span_conflicts(
        conn, project=project, visible_source_ids=selected, query=question, nli=nli,
        model_version=getattr(embedder, "model_version", embeddings.MODEL_VERSION),
        dimensions=getattr(embedder, "dimensions", embeddings.DIMENSIONS),
        revisions=revisions, excluded_windows=masks, typed_predicates=requested, diagnostics=detail)
    pairs.extend(inferred)
    unresolved = [item for item in pending if not any(_same_window_pair(item, pair) for pair in inferred)]
    status = "review_required" if pairs or unresolved else "no_candidate"
    if not pairs and not unresolved:
        if any(group["reason"] != "distinct_entities" for group in ambiguities):
            status = "needs_clarification"
        elif len(selected) < 2:
            status = "insufficient_sources"
        elif detail["model"] != "available":
            status = "model_" + detail["model"]
    # Preserve claim ownership for the optional audit without changing public review rows.
    projection = {cid: dict(entity_id=claims[cid]["subject_entity_id"], windows=windows[cid])
                  for group in pairs + ambiguities + unresolved
                  for cid in group.get("claim_ids", ())} if include_projection else {}
    return dict(status=status, pairs=pairs, ambiguities=ambiguities, unresolved=unresolved,
                reviewed_claim_ids=sorted(relevant),
                _projection=projection,
                examined_sources=len(selected), **detail,
                truncated=len(candidates)>12 or bool(detail["omitted_windows"]))


def low_support_sources(conn, project, spans, sources, question, as_of):
    """Deprioritize an isolated disputed value with corroborated alternatives."""
    from memory_conflicts import find_claim_conflicts

    predicates = fact_predicates(question)
    if not predicates:
        return set()
    rows = _records(conn, """SELECT c.*, p.span_id, p.quote_hash_at_compile
        FROM memory_claims c JOIN den_claim_spans p USING(claim_id)
        WHERE c.project = ? AND c.predicate_key IN (SELECT value FROM json_each(?))
          AND c.support_status IN ('verified','contested')""", (project, den.json_text(sorted(predicates))))
    by_claim = defaultdict(list)
    for row in rows:
        by_claim[row["claim_id"]].append(row)
    values = defaultdict(set)
    keys, seen = {}, defaultdict(set)
    for ident, candidates in by_claim.items():
        if any(row["span_id"] not in spans or row["quote_hash_at_compile"] != spans[row["span_id"]]["quote_hash"]
               for row in candidates) or not _date_allows(candidates[0], as_of):
            continue
        locations = {spans[row["span_id"]]["source_id"] for row in candidates}
        levels = {sources[sid]["visibility"] for sid in locations}
        if len(levels) != 1:
            continue
        row = candidates[0]
        key = (row["subject_entity_id"], row["predicate_key"], row["object_json"], row["polarity"], next(iter(levels)))
        values[key].update(locations)
        keys[ident] = key
        for sid in locations:
            seen[sid].add(ident)
    decisions = find_claim_conflicts(conn, project=project, visible_claim_ids=keys, as_of=as_of)
    weak = set()
    for decision in decisions["contested"]:
        a, b = decision["claim_ids"]
        aa, bb = keys[a], keys[b]
        if aa[-1] != bb[-1]:
            continue
        for lower, higher in ((a, b), (b, a)):
            if len(values[keys[lower]]) == 1 and len(values[keys[higher]]) >= 2:
                weak.add(lower)
    return {sid for sid, claim_ids in seen.items() if claim_ids <= weak}


def graph_nodes(conn, project, spans, as_of, sources):
    evidence = defaultdict(set)
    claims = {}
    seen_claims = _records(conn, """SELECT c.*, x.span_id, x.quote_hash_at_compile,
        e.canonical_name, e.aliases_json, e.identifiers_json FROM memory_claims c
        JOIN den_claim_spans x USING(claim_id)
        LEFT JOIN den_entities e ON e.entity_id = c.subject_entity_id AND e.project = c.project
        WHERE c.project = ? AND c.support_status = 'verified'""", (project,))
    refs = defaultdict(list)
    for row in seen_claims:
        refs[row["claim_id"]].append(row)
    for ident, rows in refs.items():
        claim = rows[0]
        if not _date_allows(claim, as_of) or any(
                row["span_id"] not in spans or spans[row["span_id"]]["quote_hash"] != row["quote_hash_at_compile"]
                for row in rows):
            continue
        claims[ident] = claim
        evidence["claim", ident].update(row["span_id"] for row in rows)
        if claim["subject_entity_id"]:
            evidence["entity", claim["subject_entity_id"]].update(evidence["claim", ident])
    for ident, span in spans.items():
        evidence["span", ident].add(ident)
        evidence["source", span["source_id"]].add(ident)
    for ident, span in conn.execute("SELECT event_id, primary_span_id FROM den_events WHERE project = ?", (project,)):
        if span in spans:
            evidence["event", ident].add(span)
    entities = _records(conn, "SELECT entity_id, canonical_name, aliases_json FROM den_entities WHERE project = ?",
                        (project,))
    entity_ids = {row["entity_id"] for row in entities}
    relations = _records(conn, """SELECT * FROM den_relations WHERE project = ?
          AND span_id IN (SELECT value FROM json_each(?)) ORDER BY weight DESC, relation_id""",
                         (project, json.dumps(list(spans))))
    # A mention attests an entity only where the edge quotes that very same authorized span.
    for edge in relations:
        if (edge["src_kind"] == "span" and edge["src_id"] == edge["span_id"]
                and edge["predicate"] in {"mentions", "identifies"} and edge["dst_kind"] == "entity"
                and edge["dst_id"] in entity_ids):
            evidence["entity", edge["dst_id"]].add(edge["span_id"])
    for kind, ident in tuple(evidence):
        if ((kind == "entity" and ident not in entity_ids) or (kind == "source" and ident not in sources)):
            del evidence[kind, ident]
    return evidence, entities, claims, relations


def entity_seeds(question, entities, evidence, spans):
    query = " " + " ".join(words(question)) + " "
    term_set = set(words(question))
    scores = defaultdict(float)
    for row in entities:
        refs = evidence.get(("entity", row["entity_id"]))
        if not refs:
            continue
        recorded = json.loads(row["aliases_json"])
        if not isinstance(recorded, list):
            continue
        names = [row["canonical_name"], *(name for name in recorded if isinstance(name, str))]
        aliases = {memory_semantics.identity(name) for name in names}
        canonical = {memory_semantics.ALIASES.get(alias) for alias in aliases} - {None}
        names.extend(alias for alias, name in memory_semantics.ALIASES.items() if name in canonical)
        for name in names:
            parts = words(name)
            if not parts:
                continue
            phrase = " ".join(parts)
            weight = len(parts) + 2 if _mentions(query.strip(), phrase) else 0
            if not weight and any(len(term) >= 4 and part.startswith(term) for term in term_set for part in parts):
                weight = _phrase_score(term_set, name) * .75
            if weight:
                for ident in refs:
                    score = weight + _phrase_score(term_set, spans[ident]["section_path"])
                    scores[ident] = max(scores[ident], score)
    return sorted(scores, key=lambda ident: (-scores[ident], ident))[:SEEDS]


def reciprocal_ranks(*routes):
    scores = defaultdict(float)
    for weight, ranking in routes:
        for rank, ident in enumerate(ranking, 1):
            scores[ident] += weight / (16 + rank)
    return scores


def _anchor(row):
    return {"span_id": row["span_id"], "quote_hash": row["quote_hash"],
            "locator": json.loads(row["locator_json"]), "text": row["text"]}


def _next_to(left, right):
    if left["page_no"] != right["page_no"] or left["section_path"] != right["section_path"]:
        return False
    if right["seq_no"] - left["seq_no"] <= 1:
        return True
    for start, end in (("line_start", "line_end"), ("time_start_ms", "time_end_ms")):
        if left[end] is not None and right[start] is not None and right[start] <= left[end]:
            return True
    return False


def fold_spans(spans, scores, sources):
    by_section = defaultdict(list)
    budget = MULTI_SOURCE_SEEDS if len(sources) > 1 else SEEDS
    top = sorted(scores, key=lambda ident: (-scores[ident], ident))[:budget]
    for ident in top:
        row = spans[ident]
        by_section[row["source_id"], row["section_path"]].append(row)
    groups = []
    for (source_id, section), rows in by_section.items():
        chunks = []
        for row in sorted(rows, key=lambda row: row["seq_no"]):
            if chunks and len(chunks[-1]) < 2 and _next_to(chunks[-1][-1], row):
                chunks[-1].append(row)
            else:
                chunks.append([row])
        for chunk in chunks:
            best = min(chunk, key=lambda row: (-scores[row["span_id"]], row["seq_no"]))
            refs = [_anchor(row) for row in chunk]
            groups.append({"source_id": source_id, "title": sources[source_id]["title"],
                           "section_path": section, "topic_key": best["topic_key"],
                           "span_id": best["span_id"], "quote_hash": best["quote_hash"],
                           "span_ids": [ref["span_id"] for ref in refs],
                           "quote_hashes": [ref["quote_hash"] for ref in refs], "span_refs": refs,
                           "score": scores[best["span_id"]]})
    return sorted(groups, key=lambda group: (-group["score"], group["span_id"]))


def select_with_quota(groups, per_source, *, source_id=None, limit=TOP_K):
    if source_id is not None or len({row["source_id"] for row in groups}) == 1:
        return groups[:limit]
    selected, used = [], defaultdict(set)
    # Give separately named origins a representative before spending the
    # remaining distinct-source seats on closely related near-duplicates.
    named = set()
    priority = []
    for row in groups:
        origin = row.get("matched_origin")
        if origin and origin not in named:
            named.add(origin)
            priority.append(row)
    for candidates, cap in ((priority + groups, 1), (groups, per_source)):
        for row in candidates:
            if len(selected) == limit:
                return selected
            sid = row["source_id"]
            # Untitled prose has no chapter metadata. Its disjoint folded anchors serve as sections.
            section = row["section_path"] or row["span_id"]
            if len(used[sid]) >= cap or section in used[sid]:
                continue
            used[sid].add(section)
            selected.append(row)
    return selected


def source_priors(spans, *routes):
    """Max-pool each route by source before fusion so long documents get one vote."""
    return reciprocal_ranks(*(
        (weight, tuple(dict.fromkeys(spans[ident]["source_id"] for ident in ranking)))
        for weight, ranking in routes))


def _query_origins(question, sources):
    query_key = "".join(words(question))
    initials = {"".join(word[0].casefold() for word in match.split())
                for match in re.findall(r"(?=\b([A-Z][a-z]+(?: [A-Z][a-z]+){2})\b)", question)}
    matches = {}
    for sid, source in sources.items():
        origin = source["source_path"]
        if not origin.startswith(("https://", "http://")):
            continue
        try:
            labels = (urlsplit(origin).hostname or "").lower().split(".")
        except ValueError:
            continue
        # Many journal and government origins use a second-level country suffix.
        if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in {"co", "com", "org", "gov", "ac"}:
            labels.pop()
        if len(labels) < 2:
            continue
        publisher = labels[-2]
        if len(publisher) >= 3 and (publisher in query_key or publisher in initials):
            matches[sid] = publisher
    return matches


def refine_groups(groups, spans, sources, question, facets, priors):
    terms = set(keywords(question))
    if not groups or not terms:
        return groups
    titles = {sid: set(keywords(source["title"])) for sid, source in sources.items()}
    frequency = Counter(term for title in titles.values() for term in title & terms)
    weights = {term: 1 / (1 + frequency[term]) ** .5 for term in terms}
    facets = [set(keywords(facet)) & terms for facet in facets]
    budgets = [fsum(weights[term] for term in facet) or 1 for facet in facets]
    ceiling = max(group["score"] for group in groups)
    mentioned_publishers = _query_origins(question, sources)
    weights_total = fsum(weights.values())
    for group in groups:
        sid = group["source_id"]
        title = titles[sid]
        row = spans[group["span_id"]]
        match = set(keywords(row["text"]))
        coverage = fsum(weights[term] for term in terms & (match | title)) / weights_total
        sentence = max((_phrase_score(terms, part) for part in re.split(r"[.!?。！？\n]", row["text"])), default=0)
        proximity = min(1, sentence / 3)
        facet_match = max((fsum(weights[term] for term in facet & (match | title)) / budget
                           for facet, budget in zip(facets, budgets)), default=0)
        origin = mentioned_publishers.get(sid)
        if origin:
            group["matched_origin"] = origin
        group["score"] += .55 * priors.get(sid, 0) + ceiling * (
            .24 * coverage + .10 * proximity + .14 * facet_match + .75 * bool(origin))
    return sorted(groups, key=lambda group: (-group["score"], group["span_id"]))


def expand_context(items, spans, *, radius=16, char_budget=10000):
    """Include adjacent authorized spans without crossing page or heading boundaries."""
    locations = {(row["source_id"], row["seq_no"]): row for row in spans.values()}
    claimed = {ident for item in items for ident in item["span_ids"]}
    for item in items:
        focus = spans[item["span_id"]]
        refs = {ident: spans[ident] for ident in item["span_ids"]}
        frontier = {-1: focus, 1: focus}
        bounds = [json.loads(row["locator_json"]) for row in refs.values()]
        left = min((anchor.get("char_start", 0) for anchor in bounds), default=0)
        right = max((anchor.get("char_end", 0) for anchor in bounds), default=0)
        size = sum(len(row["text"]) for row in refs.values())
        for distance in range(1, radius + 1):
            for direction, previous in tuple(frontier.items()):
                other = locations.get((focus["source_id"], focus["seq_no"] + direction * distance))
                if other is None or not _next_to(*sorted((previous, other), key=lambda row: row["seq_no"])):
                    frontier.pop(direction)
                    continue
                ident = other["span_id"]
                if ident in refs:
                    frontier[direction] = other
                    continue
                locator = json.loads(other["locator_json"])
                start, end = min(left, locator.get("char_start", left)), max(right, locator.get("char_end", right))
                length = end - start if right else size + len(other["text"])
                if ident in claimed and ident not in refs:
                    frontier.pop(direction)
                    continue
                if length > char_budget:
                    frontier.pop(direction)
                    continue
                refs[ident], frontier[direction] = other, other
                left, right = start, end
                size += len(other["text"])
                claimed.add(ident)
        ordered = sorted(refs.values(), key=lambda row: row["seq_no"])
        item["span_ids"] = [row["span_id"] for row in ordered]
        item["quote_hashes"] = [row["quote_hash"] for row in ordered]
        item["span_refs"] = [_anchor(row) for row in ordered]


def _safe_node(kind, ident):
    if kind not in KINDS:
        return None
    try:
        return f"{kind}:{identifier(ident)}"
    except ValueError:
        return None


def authorized_edges(relations, evidence):
    result = []
    for row in relations:
        src, dst = (row["src_kind"], row["src_id"]), (row["dst_kind"], row["dst_id"])
        left, right = _safe_node(*src), _safe_node(*dst)
        if left and right and evidence.get(src) and evidence.get(dst) and evidence.get(("span", row["span_id"])):
            result.append({**row, "src": left, "dst": right})
    return result


def _roots(groups, evidence, spans):
    selected = {ident for row in groups[:6] for ident in row["span_ids"]}
    roots = [f"span:{ident}" for ident in sorted(selected)]
    roots += list(dict.fromkeys(f"source:{spans[ident]['source_id']}" for ident in sorted(selected)))
    roots += [f"{kind}:{ident}" for (kind, ident), refs in sorted(evidence.items())
              if kind not in {"span", "source"} and refs & selected]
    return roots[:24]


def traverse(conn, starts, edges, hops, spans, question):
    if not starts or not edges:
        return []
    terms = set(keywords(question))
    direct = set(starts)
    # The SQL gets only authorized edges. Give query-relevant evidence precedence in each frontier.
    ranked = sorted(edges, key=lambda edge: (
        edge["src"] not in direct, -_phrase_score(terms, spans[edge["span_id"]]["text"]),
        -edge["weight"], edge["relation_id"]))[:EDGE_LIMIT]
    lookup = {edge["relation_id"]: edge for edge in ranked}
    rows = conn.execute("""
        WITH RECURSIVE
        starts(node) AS (SELECT value FROM json_each(?)),
        authorized_edges AS (
            SELECT json_extract(value,'$.src') src, json_extract(value,'$.dst') dst,
                   json_extract(value,'$.relation_id') edge,
                   row_number() OVER (PARTITION BY json_extract(value,'$.src') ORDER BY key) degree
            FROM json_each(?)
        ),
        walk(node, depth, path, edges) AS (
            SELECT node, 0, '|' || node || '|', json_array() FROM starts
            UNION ALL
            SELECT e.dst, w.depth + 1, w.path || e.dst || '|', json_insert(w.edges, '$[#]', e.edge)
            FROM walk w JOIN authorized_edges e ON e.src = w.node
            WHERE w.depth < ? AND e.degree <= 4 AND instr(w.path, '|' || e.dst || '|') = 0
            ORDER BY 2 LIMIT ?
        )
        SELECT edges FROM walk WHERE depth > 0
        """, (json.dumps(starts), json.dumps(ranked), hops, TRACE_LIMIT)).fetchall()
    traces = []
    for (chain,) in rows:
        steps = []
        for ident in json.loads(chain):
            edge = lookup[ident]
            steps.append({"from": edge["src"], "to": edge["dst"], "predicate": edge["predicate"],
                          "span_refs": [_anchor(spans[edge["span_id"]])]})
        traces.append(steps)
    return traces


def _promote_neighbors(groups, roots, edges, evidence, spans, scores, sources):
    roots = set(roots)
    top = groups[0]["score"] if groups else 0
    updated = dict(scores)
    for edge in edges:
        if edge["src"] not in roots:
            continue
        refs = evidence[edge["dst_kind"], edge["dst_id"]]
        best = max(refs, key=lambda ident: (scores.get(ident, 0), ident))
        bump = min(.30, .15 * max(0.0, edge["weight"])) * top
        updated[best] = max(updated.get(best, 0), .36 * top + bump)
        if best in scores:
            updated[best] = max(updated[best], scores[best] + bump)
    return fold_spans(spans, updated, sources)


def _select_rerank_shortlist(groups, *, single_source=False):
    """Build a bounded, source-diverse rerank shortlist without dropping distinct top sources."""
    if single_source:
        return groups[:24], groups[24:]
    shortlist, rest = [], []
    counts = defaultdict(int)
    for row in groups:
        sid = row["source_id"]
        if len(shortlist) < 20 and counts[sid] < 2:
            shortlist.append(row)
            counts[sid] += 1
        else:
            rest.append(row)
    return shortlist, rest


def _fuse_reranked(shortlist, scores, *, single_source=False):
    """Blend RRF order with cross-encoder rank instead of hard-overriding multi-hop facets/priors."""
    for row, score in zip(shortlist, scores):
        row["reranker_score"] = score
    order_rerank = sorted(range(len(shortlist)), key=lambda i: (-shortlist[i]["reranker_score"], i))
    rerank_pos = {idx: rank for rank, idx in enumerate(order_rerank, 1)}
    if single_source:
        w_rrf, w_rerank, k = 0.70, 1.35, 10.0
    else:
        w_rrf, w_rerank, k = 1.00, 1.05, 12.0
    blended = sorted(
        range(len(shortlist)),
        key=lambda i: (-(w_rrf / (k + i + 1) + w_rerank / (k + rerank_pos[i])), -shortlist[i]["reranker_score"], i),
    )
    return [shortlist[i] for i in blended]


def query(conn, mcp, question, *, project, agent, max_hops=3, per_source=2, source_id=None,
          as_of=None, embedder=None, reranker=None, use_reranker=False, sync_embeddings=True, prefix=True,
          quota=True, graph=True, sensitivity=None, claim_governance=True, review_conflicts=False, relation_audit=False):
    # One SQLite read snapshot covers source authorization, original text and graph expansion.
    with den.transaction(conn):
        return _query(conn, mcp, question, project=project, agent=agent, max_hops=max_hops,
                      per_source=per_source, source_id=source_id, as_of=as_of, embedder=embedder,
                      reranker=reranker, use_reranker=use_reranker, sync_embeddings=sync_embeddings,
                      prefix=prefix, quota=quota, graph=graph, sensitivity=sensitivity,
                      claim_governance=claim_governance, review_conflicts=review_conflicts,
                      relation_audit=relation_audit)


def _value_window(claim, value):
    """Bind one typed object to an exact literal inside the original statement."""
    import memory_den_claims as slots

    statement, key = claim["statement"], claim["predicate_key"]
    text = statement.rstrip(" .。")
    # Attribute regexes accept free text. Avoid treating a whole clause as a value.
    for rule in (slots.CN_ATTRIBUTE, slots.ATTRIBUTE):
        match = rule.fullmatch(text)
        if not match or (rule is slots.ATTRIBUTE and slots.normalize_label(match["subject"]) in slots.BOILERPLATE):
            continue
        predicate = slots.CN_PREDICATES.get(match["predicate"], match["predicate"].casefold())
        if key != predicate or claim["polarity"] != (-1 if match["neg"] else 1):
            return None
        raw = match["value"]
        if rule is slots.CN_ATTRIBUTE:
            raw += " " + match["unit"]
        elif not isinstance(value, dict) and not re.fullmatch(r"[\w%-]+", raw):
            return None
        if slots.normalize_value(raw, key) != value:
            return None
        simple = re.fullmatch(r"[A-Z][a-z]*(?: [A-Z][a-z]*)*|[\u3400-\u9fff]+", match["subject"])
        return match.start("value"), len(text), bool(simple)
    if key == "founded" and (event := slots.CN_EVENT.fullmatch(text)):
        if event["year"] == value:
            return (*event.span("year"), True)
    pattern = slots.PATTERNS.get(key)
    if not pattern:
        return None
    hits = []
    for match in pattern.finditer(text):
        group = "value" if match["value"] else "alternate"
        if slots.normalize_value(match[group], key) == value:
            hits.append(match.span(group))
    if len(hits) != 1:
        return None
    start, end = hits[0]
    # A permissive name capture can swallow the next label or stop inside its first word.
    # Do not trim and guess a new value that the compiler never bound.
    if ((end < len(text) and text[end].isalnum()) or
            any(m.start() < end for rule in slots.PATTERNS.values()
                if (m := rule.search(text, start)))):
        return None
    # Preserve simple legacy displays. Never copy an arbitrary sentence into an answer.
    simple = ((key == "director" and end == len(text)
               and re.fullmatch(r"[A-Z][a-z]*(?: [A-Z][a-z]*)* (?:was|is) directed by ", text[:start]))
              or (key == "population" and re.fullmatch(r"The population was \d+ at the \d{4} census", text)))
    return start, end, simple


def _legacy_offsets(claim, refs, spans, sources, meta, value):
    """Re-locate pre-offset offline claims only if their original identity is reproducible."""
    if (len(refs) != 1 or not isinstance(meta, dict) or meta.get("backend") != "offline"
            or set(meta) - {"backend", "visibility", "nli_entailment"}):
        return None
    ident, = refs
    span, statement = spans[ident], claim["statement"]
    if (meta.get("visibility") != sources[span["source_id"]]["visibility"] or not statement
            or span["quote_hash"] != claim["quote_hash_at_compile"]
            or span["quote_hash"] != den.compute_quote_hash(span["text"])):
        return None
    try:
        scope = json.loads(claim["scope_condition"] or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(scope, dict):
        return None
    expected = den.stable_id("claim", claim["project"], ident, span["quote_hash"],
                             claim["subject_entity_id"], claim["predicate_key"], value,
                             claim["polarity"], scope)
    start = span["text"].find(statement)
    if (expected != claim["claim_id"] or start < 0
            or span["text"].find(statement, start + 1) != -1):
        return None
    return [start]


def _deliver_claim(claim, refs, spans, sources):
    """Read-time projection only. No mutation of compiler records or audit input."""
    try:
        meta = json.loads(claim["compiler_meta_json"] or "{}")
        value = json.loads(claim["object_json"] or "null")
    except ValueError:
        return None
    offsets = meta.get("offsets") if isinstance(meta, dict) else None
    if offsets is None:
        offsets = _legacy_offsets(claim, refs, spans, sources, meta, value)
    if (not isinstance(offsets, list) or not offsets or claim["verification_kind"] != "source_backed"
            or any(type(i) is not int or i < 0 for i in offsets)):
        return None
    located = _value_window(claim, value)
    if not located:
        return None
    start, end, simple = located
    statement = claim["statement"]
    raw = statement[start:end]
    if not raw or len({sources[spans[i]["source_id"]]["visibility"] for i in refs}) != 1:
        return None
    anchors = []
    for ident in sorted(refs):
        span = spans[ident]
        source = sources[span["source_id"]]
        if den.compute_quote_hash(span["text"]) != span["quote_hash"]:
            return None
        for offset in sorted(set(offsets)):
            if not span["text"].startswith(statement, offset):
                return None
            anchors.append(dict(_anchor(span), source_id=span["source_id"], source_hash=source["content_hash"],
                                start=offset+start, end=offset+end, text=raw, value_hash=den.compute_quote_hash(raw)))
    fact = dict(subject_entity_id=claim["subject_entity_id"], predicate=claim["predicate_key"],
                value=value.get("value") if isinstance(value, dict) else value,
                unit=value.get("unit", "") if isinstance(value, dict) else "", polarity=claim["polarity"],
                effective_from=claim["effective_from"], effective_to=claim["effective_to"])
    display = statement if simple else f"{fact['predicate']} {'!=' if fact['polarity'] < 0 else '='} {raw}"
    return dict(claim_id=claim["claim_id"], statement=display, scope_condition=claim["scope_condition"],
                fact=fact, support="source_supported", independently_verified=False, span_refs=anchors)


def _query(conn, mcp, question, *, project, agent, max_hops, per_source, source_id,
          as_of=None, embedder=None, reranker=None, use_reranker=False, sync_embeddings=True, prefix=True,
          quota=True, graph=True, sensitivity=None, claim_governance=True, review_conflicts=False, relation_audit=False):
    if not isinstance(question, str) or not question.strip() or len(question) > 5000:
        raise ValueError("DEN question must contain 1–5000 characters")
    hops, per_source = _bounded(max_hops, "max_hops", 5), _bounded(per_source, "per_source", 10)
    sources, as_of = _authors(conn, mcp, project, agent, as_of, source_id, sensitivity)
    spans = _visible_spans(conn, sources)
    result = {"project": project, "question": question, "as_of": as_of, "items": [],
              "delivery": dict(review_status="insufficient_sources" if review_conflicts else "not_requested",
                               model="not_run", independently_verified=False, truncated=False, unlocated_claims=0),
              "verified_conclusions": [], "hop_traces": [], "unverified_supplements": [],
              "retrieval": {"vector": False, "reranker": False}}
    if review_conflicts:
        result["conflict_review"] = {"status":"insufficient_sources","pairs":[],"ambiguities":[],"unresolved":[],"reviewed_claim_ids":[]}
    if type(relation_audit) is not bool or (relation_audit and review_conflicts is not True):
        raise ValueError("relation_audit requires explicit conflict review")
    if relation_audit:
        from time import monotonic
        import memory_relation_audit as audit
        if not spans:
            result["relation_audit"] = audit.compare(question, {}, result["conflict_review"], 0)
    if not spans:
        return result
    if embedder is None:
        embedder = embeddings.runtime(mcp.ROOT)
    if sync_embeddings:
        embeddings.sync_span_embeddings(conn, embedder, source_ids=sources)
    structure = structure_seeds(question, spans, sources)
    lexical = lexical_seeds(conn, question, spans, prefix=prefix)
    semantic_question = ANSWER_TYPE.sub("", question.strip()).rstrip("?!. ") if source_id else question
    facets = [] if source_id else question_facets(question)
    semantic, *facet_vectors = semantic_rankings(conn, [semantic_question or question, *facets], spans, embedder)
    evidence, entities, claims, relations = graph_nodes(conn, project, spans, as_of, sources)
    entity = entity_seeds(question, entities, evidence, spans)
    # A single long source needs semantic matching where lexical overlap is absent.
    lexical_weight = .08 if source_id and semantic else .65
    scores = reciprocal_ranks((.19 if len(sources) > 1 else .46, structure),
                              (lexical_weight, lexical), (1.4, semantic), (.55, entity))
    facet_scores = defaultdict(float)
    for facet, facet_semantic in zip(facets, facet_vectors):
        local_scores = reciprocal_ranks((.30, structure_seeds(facet, spans, sources)),
                                        (1.0, lexical_seeds(conn, facet, spans, prefix=prefix)),
                                        (.80, facet_semantic))
        for ident, score in local_scores.items():
            facet_scores[ident] = max(facet_scores[ident], score)
    for ident, score in facet_scores.items():
        scores[ident] += 1.4 * score
    groups = fold_spans(spans, scores, sources)
    roots = _roots(groups, evidence, spans)
    edges = authorized_edges(relations, evidence) if graph else []
    if edges:
        groups = _promote_neighbors(groups, roots, edges, evidence, spans, scores, sources)
    if len(sources) > 1:
        priors = source_priors(spans, (.65, structure), (.65, lexical), (1.0, semantic))
        groups = refine_groups(groups, spans, sources, question, facets, priors)
    active_reranker = reranker if reranker is not None else (memory_reranker.runtime() if use_reranker else None)
    reranked = None
    if active_reranker is not None and groups:
        shortlist, rest = _select_rerank_shortlist(groups, single_source=bool(source_id))
        reranked = active_reranker.score_pairs(question, [
            spans[row["span_id"]]["contextual_prefix"] + "\n" + "\n".join(ref["text"] for ref in row["span_refs"])
            for row in shortlist]) if shortlist else None
        if reranked is not None:
            groups = _fuse_reranked(shortlist, reranked, single_source=bool(source_id)) + rest
    disputed_claims, disputed_spans, unresolved_spans = set(), set(), set()
    reviewed = set(claims)
    if review_conflicts:
        import memory_nli
        candidates = list(dict.fromkeys(g["source_id"] for g in groups))
        if relation_audit:
            frozen = audit.freeze(candidates, sources, spans)
            started = monotonic()
        review = _review(conn, project, candidates, sources, spans, as_of, authorized_edges(relations, evidence),
                         evidence, question, memory_nli.runtime(mcp.ROOT), embedder, include_projection=relation_audit)
        result["conflict_review"] = review
        result["delivery"].update(review_status=review["status"], model=review.get("model","not_run"),
                                  truncated=bool(review.get("truncated")))
        if relation_audit:
            result["relation_audit"] = audit.compare(question, frozen, review, (monotonic() - started) * 1000)
        review.pop("_projection", None)
        reviewed = set(review.get("reviewed_claim_ids", claims))
        for pair in review["pairs"] + review.get("ambiguities", []) + review.get("unresolved", []):
            if pair.get("kind") == "unresolved":
                unresolved_spans.update(pair["span_ids"])
            disputed_claims.update(pair.get("claim_ids", []))
            if not pair.get("windows") and not pair.get("claim_ids"):
                disputed_spans.update(pair.get("span_ids", []))
            elif pair.get("method") == "nli_span" or pair.get("kind") == "unresolved":
                for w in pair["windows"]:
                    for cid in reviewed.intersection(claims):
                        if w["span_id"] in evidence["claim", cid] and any(
                                r["start"] < w["end"] and w["start"] < r["end"]
                                for r in _claim_windows(claims[cid], [w["span_id"]], spans)):
                            disputed_claims.add(cid)
    if claim_governance and len(sources) > 1:
        import memory_disputes
        weak = low_support_sources(conn, project, spans, sources, question, as_of)
        weak |= memory_disputes.weak_variants(spans, sources, fact_predicates(question))
        if weak and any(group["source_id"] not in weak for group in groups):
            if review_conflicts:
                # Keep both sides available when the caller requests a review.
                groups.sort(key=lambda g: g["source_id"] in weak)
            else:
                groups = [group for group in groups if group["source_id"] not in weak]
    items = select_with_quota(groups, per_source, source_id=source_id) if quota else groups[:TOP_K]
    if len(sources) > 1:
        expand_context(items, spans)
    for item in items:
        item["role"] = "source_context"
    result["items"] = items
    result["retrieval"] = {"vector": bool(semantic), "reranker": reranked is not None}
    result["hop_traces"] = traverse(conn, roots, edges, hops, spans, question)
    selected = {ident for row in items for ident in row["span_ids"]}
    if not review_conflicts:
        selected_claims = {cid: row for cid, row in claims.items() if evidence["claim", cid] & selected}
        reviewed, _ = _answer_claims(selected_claims, question)
    unlocated = set()
    for ident, claim in claims.items():
        refs = evidence["claim", ident]
        if ident in reviewed and refs & selected and ident not in disputed_claims and not refs & disputed_spans:
            item = _deliver_claim(claim, refs, spans, sources)
            if item:
                result["verified_conclusions"].append(item)
            else:
                unlocated.update(refs)
                result["delivery"]["unlocated_claims"] += 1
    verified_spans = {ref["span_id"] for claim in result["verified_conclusions"] for ref in claim["span_refs"]}
    result["unverified_supplements"] = [
        {"span_id": ident, "reason": "coexistence_unproven" if ident in unresolved_spans
         else "value_not_located" if ident in unlocated else "no verified claim in scope"}
        for ident in sorted(selected - (verified_spans - unresolved_spans - unlocated))]
    return result


def compare_clauses(conn, mcp, topic, *, project, agent, as_of=None):
    with den.transaction(conn):
        return _compare_clauses(conn, mcp, topic, project=project, agent=agent, as_of=as_of)


def _compare_clauses(conn, mcp, topic, *, project, agent, as_of):
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError("DEN comparison requires a topic")
    sources, date = _authors(conn, mcp, project, agent, as_of)
    spans = _visible_spans(conn, sources)
    evidence, _, claims, relations = graph_nodes(conn, project, spans, date, sources)
    term_set = set(words(topic))
    chosen = {ident for ident, row in spans.items()
              if topic.casefold() == row["topic_key"].casefold()
              or (term_set and term_set <= set(words(row["section_path"] or row["topic_key"])))}
    chosen.update(span for ident, claim in claims.items() if term_set == set(words(claim["topic_key"]))
                  for span in evidence["claim", ident])
    edges, linked = [], set(chosen)
    for row in authorized_edges(relations, evidence):
        if row["predicate"] not in {"amends", "supersedes", "exception_to"}:
            continue
        left, right = evidence[row["src_kind"], row["src_id"]], evidence[row["dst_kind"], row["dst_id"]]
        if (left | right) & chosen:
            edges.append({"from": row["src"], "to": row["dst"], "predicate": row["predicate"],
                          "span_refs": [_anchor(spans[row["span_id"]])]})
            linked.add(row["span_id"])
            if row["src_kind"] != "source":
                linked.update(left)
            if row["dst_kind"] != "source":
                linked.update(right)
    clauses = []
    for ident in linked:
        row = spans[ident]
        source = sources[row["source_id"]]
        predecessor = source["supersedes_source_id"]
        clauses.append({**_anchor(row), "source_id": row["source_id"], "title": source["title"],
                        "section_path": row["section_path"], "authority_rank": source["authority_rank"],
                        "effective_date": source["effective_date"],
                        "supersedes_source_id": predecessor if predecessor in sources else None,
                        "claims": [{"claim_id": cid, "statement": claim["statement"],
                                    "effective_from": claim["effective_from"], "effective_to": claim["effective_to"],
                                    "scope_condition": claim["scope_condition"]}
                                   for cid, claim in claims.items() if ident in evidence["claim", cid]]})
    clauses.sort(key=lambda row: (row["authority_rank"], row["effective_date"], row["span_id"]), reverse=True)
    if edges:
        hint = "Apply explicit revision and exception relations within their effective dates and scope."
    else:
        hint = "Compare authority ranks and effective dates. Apply a superseding version only within its scope."
    return {"project": project, "topic": topic, "as_of": date, "clauses": clauses,
            "relations": edges, "priority_hint": hint}


def status(conn, mcp, *, project, agent):
    sources, _ = _authors(conn, mcp, project, agent, None)
    rows = conn.execute("""SELECT source_id, count(*), sum(text = '')
        FROM evidence_spans WHERE source_id IN (SELECT value FROM json_each(?)) GROUP BY source_id""",
                        (json.dumps(list(sources)),))
    counts = {sid: (count, ocr) for sid, count, ocr in rows}
    return {"project": project, "sources": [
        {"source_id": sid, "title": row["title"], "effective_date": row["effective_date"],
         "spans": counts.get(sid, (0, 0))[0], "ocr_required": counts.get(sid, (0, 0))[1]}
        for sid, row in sources.items()]}


def tool_schemas():
    string = {"type": "string"}
    common = {"project": string, "agent": {"type": "string", "default": "codex"}}
    for suffix, detail, required, fields in (
        ("ingest", "Import an evidence file staged in sources/den/<project>/incoming.", "path", {
            "effective_date": string, "supersedes": string, "title": string, "source_id": string,
            "visibility": {"type": "string", "enum": list(den.VISIBILITIES)},
            "authority_rank": {"type": "integer"}}),
        ("query", "Retrieve authorized evidence spans, verified claims, and bounded graph paths.", "question", {
            "max_hops": {"type": "integer", "minimum": 1, "maximum": 5, "default": 3},
            "per_source": {"type": "integer", "minimum": 1, "maximum": 10, "default": 2},
            "use_reranker": {"type": "boolean", "default": False},
            "review_conflicts": {"type": "boolean", "default": False},
            "relation_audit": {"type": "boolean", "default": False,
                               "description": "Return shadow relation evidence with review_conflicts enabled."},
            "source_id": string, "as_of": string}),
        ("compare", "Compare authorized clauses, dates, and revision or exception relations.", "topic", {
            "as_of": string}),
    ):
        yield {"name": f"memory.den_{suffix}", "description": detail, "inputSchema": {
            "type": "object", "required": ["project", required], "additionalProperties": False,
            "properties": {**common, required: string, **fields}}}
    commit = {"snapshot_id": string, "snapshot_hash": string, "generate_proposals": {"type": "boolean"}}
    compile_fields = {**commit, "action": {"type": "string", "enum": ["prepare", "run", "commit"]},
                      "source_id": string, "card_ids": {"type": "array", "items": string},
                      "backend": {"type": "string", "enum": ["offline", "api"]}, "model": string}
    for suffix, detail, required, fields in (
        ("compile", "Prepare, run, or commit an evidence-backed compiler snapshot.", [], compile_fields),
        ("compile_commit", "Commit a completed compiler snapshot.", ["snapshot_id"], commit),
        ("export", "Write an authorized Markdown, HTML or PowerPoint evidence bundle.",
         ["question", "format"], {"question": string, "format": {"type": "string", "enum": ["md", "html", "pptx"]},
                                   "out": string}),
    ):
        yield {"name": f"memory.den_{suffix}", "description": detail, "inputSchema": {
            "type": "object", "required": ["project", *required], "additionalProperties": False,
            "properties": {**common, **fields}}}
