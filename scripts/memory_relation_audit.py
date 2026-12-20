"""Opt-in shadow comparison on the exact authorized snapshot used by DEN review."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import combinations, product

import memory_relation_judge as judge

_model = ContextVar("public_relation_model", default=None)
SOURCE_LIMIT = 12


@contextmanager
def public_experiment(config):
    """Only the offline host can opt in. No command or model from tool arguments."""
    if config is not None and type(config) is not judge.LocalModel:
        raise TypeError("expected local model configuration")
    token = _model.set(config)
    try:
        yield
    finally:
        _model.reset(token)


def freeze(candidates, sources, spans):
    """Called after authorization and retrieval, before claim selection or window pruning."""
    selected = set(candidates[:SOURCE_LIMIT])
    groups = defaultdict(list)
    for span_id, span in spans.items():
        sid = span["source_id"]
        if sid not in selected:
            continue
        source = sources[sid]
        row = dict(source_id=sid, span_id=span_id, text=span["text"],
                   quote_hash=span["quote_hash"], revision=source["content_hash"])
        prior = source.get("supersedes_source_id")
        if prior in selected and sources[prior]["visibility"] == source["visibility"]:
            row["supersedes_source_id"] = prior
        groups[source["visibility"]].append(row)
    return dict(groups)


def _project(review, groups):
    """Bind each detector record to one authorized view. One record may emit many decisions."""
    owners = {(r["span_id"], r["source_id"]): level for level, rows in groups.items() for r in rows}
    claims = review.get("_projection", {})
    pending, seen, failures = defaultdict(list), set(), {}
    for key in ("pairs", "ambiguities", "unresolved"):
        for index, record in enumerate(review.get(key, ())):
            origin = (key, index)
            windows = record.get("windows", ())
            if len(windows) < 2:
                failures[origin] = "missing_window"
                continue
            levels = {owners.get((w["span_id"], w["source_id"])) for w in windows}
            if len(levels) != 1 or None in levels:
                failures[origin] = "outside_scope"
                continue
            level, = levels
            ids = sorted(record.get("claim_ids", ()))
            if not ids and key == "pairs" and len(windows) == 2:
                # NLI already provides exactly two anchored excerpts.
                members = [dict(windows=[w]) for w in windows]
            else:
                members = [claims.get(cid, {}) for cid in ids]
                if len(members) < 2 or any(not m.get("windows") for m in members):
                    failures[origin] = "missing_window"
                    continue
                if [w for m in members for w in m["windows"]] != list(windows):
                    failures[origin] = "unbound_window"
                    continue
            ambiguity = key == "ambiguities"
            unresolved = key == "unresolved"
            if ambiguity or unresolved:
                entities = {m.get("entity_id") for m in members}
                if None in entities or (ambiguity and len(entities) < 2) or (unresolved and len(entities) != 1):
                    failures[origin] = "unbound_entity"
                    continue
            relation, same_subject = "conflict", True
            if unresolved:
                relation = "insufficient"
            elif ambiguity:
                distinct = record.get("reason") == "distinct_entities"
                relation, same_subject = ("unrelated", False) if distinct else ("insufficient", None)
            attempts = 0
            for a, b in combinations(members, 2):
                if ambiguity and a["entity_id"] == b["entity_id"]:
                    continue
                for refs in product(a["windows"], b["windows"]):
                    # Keep one extra pair so the shared validator rejects overflow atomically.
                    attempts += 1
                    if len(pending[level]) > judge.MAX_DECISIONS or attempts > judge.MAX_DECISIONS + 1:
                        failures[origin] = "budget_exceeded"
                        break
                    ident = tuple(sorted((w["span_id"], w["start"], w["end"]) for w in refs))
                    if ident[0][0] == ident[1][0]:
                        failures.setdefault(origin, "same_interval" if ident[0] == ident[1] else "same_span")
                    elif (level, ident) in seen:
                        failures.setdefault(origin, "duplicate_window_pair")
                    else:
                        seen.add((level, ident))
                        pair = dict(relation=relation, same_subject=same_subject,
                                    span_ids=[w["span_id"] for w in refs], source_ids=[w["source_id"] for w in refs],
                                    ranges=[(w["start"], w["end"]) for w in refs])
                        pending[level].append((origin, pair))
                if len(pending[level]) > judge.MAX_DECISIONS or failures.get(origin) == "budget_exceeded":
                    break
    return pending, failures


def compare(question, groups, review, elapsed_ms):
    result = dict(groups=[], detector_status=review["status"],
                  scored_windows=review.get("scored_windows", 0), omitted_windows=review.get("omitted_windows", 0),
                  truncated=review.get("truncated", False), detector_ms=round(elapsed_ms, 3))
    pending, failures = _project(review, groups)
    for visibility, rows in sorted(groups.items()):
        pairs = [pair for _, pair in pending[visibility]]
        arms = {}
        for key in ("A", "B", "C"):
            config = _model.get() if visibility == "public" and key != "A" else None
            arms[key] = judge.judge(question, rows, arm=key, pairs=pairs if key == "A" else (), config=config)
        if arms["A"]["status"] != "ok":
            for origin, _ in pending[visibility]:
                failures[origin] = arms["A"]["status"]
        stats = arms["A"]["telemetry"]
        stats["latency_ms"] = round(elapsed_ms + stats["latency_ms"], 3)
        if review["status"].startswith("model_") and arms["A"]["status"] == "ok":
            arms["A"].update(status="unavailable", review_required=True)
        result["groups"].append(dict(visibility=visibility, arms=arms))
    result["unmapped"] = len(failures)
    result["unmapped_by_reason"] = dict(Counter(failures.values()))
    result["review_required"] = bool(result["unmapped"] or result["truncated"] or not groups or
        any(a["review_required"] for g in result["groups"] for a in g["arms"].values()))
    return result
