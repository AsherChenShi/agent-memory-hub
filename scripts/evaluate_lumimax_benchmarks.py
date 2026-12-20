#!/usr/bin/env python3
"""Run local retrieval ablations on four public benchmarks in disposable Hub vaults."""
import argparse
import json
import os
import platform
import re
import sqlite3
import subprocess
import sys
import shlex
from collections import Counter, defaultdict
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from functools import lru_cache, partial
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from statistics import mean, median, quantiles
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace

import memory_conflicts
import memory_den
import memory_den_ingest
import memory_den_compile
import memory_den_query
import memory_embeddings
from evaluate_live_scenarios import load_mcp, write_note
from public_benchmark_data import (
    CACHE,
    NOLIMA_TOKENS,
    ROOT,
    Downloads,
    Source,
    atomic_write,
    compact,
    frames_data,
    multihop_data,
    nolima_data,
    ramdocs_data,
)

MULTIHOP_PROTOCOL = ("https://github.com/yixuantt/MultiHop-RAG/blob/"
                     "c1c1287aa60a94acf9c4d20c891c9cd611a0f6e8/retrieval_evaluate.py")
TOP_K = 10
WINDOW, STRIDE = 144, 112
WHOLE_VISIBLE = 1300  # The Hub's default E5 passage body prefix, before token truncation.
BENCHMARKS = ("MultiHop-RAG", "NoLiMa-32K", "RAMDocs", "FRAMES")
DEN_BENCHMARKS = BENCHMARKS
DEN_MODES = ("den_hybrid_quota", "den_rerank", "den_multihop", "den_no_quota", "den_claim_conflicts")
DEN_GATES = {
    "MultiHop-RAG": [("overall", "All-Evidence Hit@10", .625), ("overall", "Evidence Recall@10", .88)],
    "NoLiMa-32K": [("overall", "Recall@1", .125), ("overall", "Recall@10", .3125)],
    "RAMDocs": [("overall", "Gold Multi-Source Recall@10", .93), ("overall", "Misinformation@10", .10),
                ("conflicts", "precision", .50), ("conflicts", "recall", .40), ("conflicts", "f1", .45)],
    "FRAMES": [("overall", "All-Gold-Docs Hit@10", 21 / 32), ("overall", "Doc Recall@10", .87),
               ("3+ hop", "Doc Recall@10", .83)],
}
PAIRED_RUNS = {"MultiHop-RAG": "Chunk-to-Card / Hybrid", "NoLiMa-32K": "Chunk-to-Card / Hybrid",
               "FRAMES": "Iterative / Hybrid", "RAMDocs": "Hybrid"}
DEN_PROJECT = "benchmarks"
LUMIMAX = dict(zip(BENCHMARKS, (92.95, 90.52, 45.29, 92.84)))
MODES = {"BM25": "lexical", "Hybrid": "hybrid"}
WORD = re.compile(r"\S+")
NAME = re.compile(r"\b[A-Z][\w’'-]*(?: (?:[A-Z][\w’'-]*|of|the|and)){1,5}\b")
TERM = re.compile(r"[\w]+", re.UNICODE)


@dataclass(frozen=True)
class Card:
    id: str
    source: str
    title: str
    text: str
    start: int
    end: int


def spans(text, chunked):
    if not chunked:
        return [(0, len(text))]
    words = list(WORD.finditer(text))
    start, result = 0, []
    while start < len(words):
        stop = min(start + WINDOW, len(words))
        result.append((words[start].start(), words[stop - 1].end()))
        if stop == len(words):
            break
        start += STRIDE
    return result


def make_cards(sources, chunked):
    cards = {}
    for source in sources:
        label = sha256(source.id.encode()).hexdigest()[:20]
        for i, (start, end) in enumerate(spans(source.text, chunked)):
            ident = f"public-{label}-{i:05d}"
            cards[ident] = Card(ident, source.id, source.title, source.text[start:end], start, end)
    return cards


class PassageMemo:
    """Reuse unchanged NoLiMa windows across the independent scenario vaults."""

    def __init__(self, model):
        self.model = model
        self.vectors = {}

    def available(self):
        return self.model.available()

    def embed(self, texts, kind):
        if kind != "passage":
            return self.model.embed(texts, kind)
        missing = list(dict.fromkeys(text for text in texts if text not in self.vectors))
        if missing:
            vectors = self.model.embed(missing, kind)
            if vectors is None:
                return None
            self.vectors.update(zip(missing, vectors))
        return [self.vectors[text] for text in texts]


@contextmanager
def sandbox(cards, model):
    with TemporaryDirectory(prefix="amh-public-eval-") as directory:
        vault = Path(directory).resolve()
        mcp = load_mcp(vault)
        # Public cards form a frozen corpus. Ignore any real team overlay and prebuild once.
        mcp.memory_overlay = SimpleNamespace(**(vars(mcp.memory_overlay) | {
            "index": lambda *_: nullcontext((None, 0)), "team_overrides": lambda *_: {},
        }))
        mcp.memory_embeddings = SimpleNamespace(**(vars(memory_embeddings) | {
            "runtime": lambda _: model, "sync": lambda *_: None,
        }))
        mcp.emergency_state = lru_cache(maxsize=1)(mcp.emergency_state)
        mcp.load_policy = lru_cache(maxsize=1)(mcp.load_policy)
        mcp.refresh_index = lambda: None
        with closing(mcp.connect_db()) as conn, conn:
            mcp.init_db(conn)
            for card in cards.values():
                write_note(mcp, "wiki/benchmarks", card.id, card.title, card.text,
                           type="knowledge_node", sensitivity="public", source_doc_id=card.source,
                           source_char_start=card.start, source_char_end=card.end, summary="")
                if not mcp.index_file(conn, vault / "wiki/benchmarks" / f"{card.id}.md"):
                    raise RuntimeError(f"Hub index rejected benchmark card {card.id}")
            indexed = memory_embeddings.sync(conn, model)["computed"] if model is not None else 0
            if model is not None and indexed != len(cards):
                raise RuntimeError(f"Only {indexed}/{len(cards)} Local E5 vectors were built")
        yield mcp


def search(mcp, cards, query, mode):
    result = mcp.search_memories({"query": query, "agent": "codex", "status": "active",
                                 "retrieval": mode, "limit": TOP_K, "record_log": False,
                                 "cwd": str(mcp.ROOT), "project": None})
    if result["retrieval"]["mode"] != mode:
        raise RuntimeError(f"Hub fell back to {result['retrieval']['mode']} for {mode}")
    return [cards[item["id"]] for item in result["items"]]


def metrics(matches, gold, k=TOP_K):
    """Macro-ready per-question complete coverage, recall, and reciprocal rank."""
    if not gold:
        raise ValueError("Evidence metrics require at least one gold item")
    covered = set()
    rr = 0.0
    for rank, relevant in enumerate(matches[:k], 1):
        found = relevant & gold
        if found and not rr:
            rr = 1 / rank
        covered.update(found)
    return float(gold <= covered), len(covered) / len(gold), rr


def doc_metrics(ranking, gold, all_name, recall_name):
    hit, recall, rr = metrics([{card.source} for card in ranking], gold)
    return {all_name: hit, recall_name: recall, "Doc MRR@10": rr}


def multi_metrics(ranking, labels):
    gold = set(labels)
    by_source = defaultdict(list)
    for source, fact in gold:
        by_source[source].append(fact)
    matches = []
    for card in ranking:
        body = compact(card.text)
        matches.append({(card.source, fact) for fact in by_source[card.source] if fact in body})
    hit, recall, rr = metrics(matches, gold)
    official_matches = [{fact for _, fact in gold if fact in compact(card.text)} for card in ranking]
    _, _, official_rr = metrics(official_matches, {fact for _, fact in gold})
    # The official substring match does not require the original source ID.
    return {"All-Evidence Hit@10": hit, "Evidence Recall@10": recall, "MRR@10": official_rr,
            "Official Hits@10": float(bool(official_rr)), "Source-Verified MRR@10": rr,
            **doc_metrics(ranking, set(by_source), "All-Source Hit@10", "Source Recall@10")}


def outcome(ranking, scores):
    return {"metrics": scores, "top10": [{"card": c.id, "source": c.source, "start": c.start, "end": c.end}
                                        for c in ranking]}


def multihop(downloads, model, limit, seed):
    sources, selected, population = multihop_data(downloads, limit, seed)
    cases = {ident: {"id": ident, "stratum": row["question_type"], "query": row["query"], "runs": {}}
             for ident, row in selected}
    sizes = {}
    for chunked, label in ((False, "Whole-Doc"), (True, "Chunk-to-Card")):
        cards = make_cards(sources.values(), chunked)
        sizes[label] = len(cards)
        progress(f"MultiHop-RAG {label}: {len(cards)} cards")
        with sandbox(cards, model) as mcp:
            for ident, row in selected:
                labels = sorted({(entry["url"], compact(entry["fact"])) for entry in row["evidence_list"]})
                cases[ident]["gold"] = labels
                for name, mode in MODES.items():
                    ranking = search(mcp, cards, row["query"], mode)
                    cases[ident]["runs"][f"{label} / {name}"] = outcome(ranking, multi_metrics(ranking, labels))
    return {"population": population, "n_sources": len(sources), "card_counts": sizes,
            "cases": list(cases.values())}


def insert_needle(base, needle, depth):
    # Choose a sentence boundary near the selected insertion depth.
    points = [0, *(match.end() for match in re.finditer(r"[.!?](?=\s)", base)), len(base)]
    target = round(len(base) * depth / 100)
    offset = min(points, key=lambda point: (abs(point - target), point))
    lead, tail = ("\n\n" if offset else ""), ("\n\n" if offset < len(base) else "")
    start = offset + len(lead)
    return base[:offset] + lead + needle + tail + base[offset:], start, start + len(needle), offset


def needle_cards(source, base, span, offset):
    """Preserve the common windows away from the insertion to reuse embeddings."""
    start, end = span
    added = len(source.text) - len(base)
    cards = {}
    for i, (left, right) in enumerate(spans(base, True)):
        # Extend windows crossing the insertion; exact raw offsets still map to the source.
        left = left + added if left > offset else left
        right = right + added if (right > offset or right == len(base)) else right
        ident = f"needle-{i:04d}"
        cards[ident] = Card(ident, source.id, source.title, source.text[left:right], left, right)
    if not any(card.start <= start and end <= card.end for card in cards.values()):
        raise ValueError("No card covers the complete NoLiMa needle")
    return cards


def needle_metrics(ranking, start, end, whole):
    targets = [{"needle"} if card.start <= start and end <= min(card.end, card.start + WHOLE_VISIBLE)
               else set() for card in ranking] if whole else [
                   {"needle"} if card.start <= start and end <= card.end else set() for card in ranking]
    return {**{f"Recall@{k}": metrics(targets, {"needle"}, k)[1] for k in (1, 5, 10)},
            "MRR@10": metrics(targets, {"needle"})[2], "Context Returned@10": float(bool(ranking))}


def nolima(downloads, model, limit, seed):
    import tiktoken

    books, selected, population = nolima_data(downloads, limit, seed)
    encoding = tiktoken.get_encoding("o200k_base")
    reserve = 8 + max(len(encoding.encode(row["needle"])) for row in selected)
    bases = {i: encoding.decode(encoding.encode_ordinary(text)[:NOLIMA_TOKENS - reserve]).strip()
             for i, text in books.items()}
    memo = PassageMemo(model)
    cases = []
    progress(f"NoLiMa-32K: {len(selected)} contexts across {len(books)} official books")
    for row in selected:
        text, start, end, offset = insert_needle(bases[row["book"]], row["needle"], row["depth"])
        if text.count(row["needle"]) != 1:
            raise ValueError(f"Needle is not unique: {row['id']}")
        source = Source(row["id"], "Book excerpt", text)
        case = {**row, "stratum": f"{row['hop']}/{row['type']}", "needle_span": [start, end],
                "tokens_o200k": len(encoding.encode_ordinary(text)), "words": len(text.split()),
                "runs": {}, "card_counts": {},
                "question_needle_content_overlap": sorted(set(memory_conflicts.content_words(row["question"]))
                                                          & set(memory_conflicts.content_words(row["needle"])))}
        for chunked, name in ((False, "Whole-Doc"), (True, "Chunk-to-Card")):
            cards = needle_cards(source, bases[row["book"]], (start, end), offset) if chunked else make_cards([source], False)
            case["card_counts"][name] = len(cards)
            with sandbox(cards, memo) as mcp:
                for method, mode in MODES.items():
                    ranking = search(mcp, cards, row["question"], mode)
                    case["runs"][f"{name} / {method}"] = outcome(ranking, needle_metrics(ranking, start, end, not chunked))
        cases.append(case)
    return {"population": population, "n_sources": len(selected), "n_books": len(books),
            "unique_encoded_passages": len(memo.vectors), "cases": cases}


def pair_set(values):
    return {tuple(sorted(pair)) for pair in combinations(values, 2)}


def conflict_score(predicted, reference):
    return {"true_positive": len(predicted & reference), "predicted": len(predicted), "reference": len(reference)}


def ram_labels(documents, gold_answers):
    def answer_key(answer):
        return " ".join(answer.casefold().split()).rstrip(".")
    gold = {answer_key(answer) for answer in gold_answers}
    correct = {ident: answer_key(doc["answer"]) for ident, doc in documents.items() if doc["type"] == "correct"}
    misinfo = {ident: answer_key(doc["answer"]) for ident, doc in documents.items() if doc["type"] == "misinfo"}
    references = {tuple(sorted((a, b))) for a, av in correct.items() for b, bv in misinfo.items() if av != bv}
    return gold, correct, misinfo, references


def ram_retrieval_metrics(ranking, docs, gold, correct, misinfo):
    matches = [{correct[card.source]} if card.source in correct else set() for card in ranking]
    scores = {}
    for k in (5, 10):
        hit, recall, _ = metrics(matches, gold, k)
        retrieved = {card.source for card in ranking[:k]}
        scores[f"Gold Multi-Source Recall@{k}"] = recall
        scores[f"All Gold Intents Hit@{k}"] = hit
        scores[f"Correct Doc Recall@{k}"] = len(retrieved & correct.keys()) / max(1, len(correct))
        scores[f"Pollution@{k}"] = sum(docs[key]["type"] != "correct" for key in retrieved) / max(1, len(retrieved))
        scores[f"Misinformation@{k}"] = len(retrieved & misinfo.keys()) / max(1, len(retrieved))
    return scores


def ramdocs(downloads, model, limit, seed):
    selected, population = ramdocs_data(downloads, limit, seed)
    cases = []
    progress(f"RAMDocs: {len(selected)} independent conflict sets")
    for ident, row in selected:
        # Hash-based card IDs break the original label-ordered document positions in score ties.
        docs = {f"{ident}/{i}/{sha256(doc['text'].encode()).hexdigest()[:12]}": doc
                for i, doc in enumerate(row["documents"])}
        gold, correct, misinfo, reference = ram_labels(docs, row["gold_answers"])
        cards = make_cards([Source(key, "Document excerpt", doc["text"]) for key, doc in docs.items()], False)
        case = {"id": ident, "stratum": f"{len(row['disambig_entity'])}-entity / "
                                     f"{'misinfo' if misinfo else 'no misinfo'}", "query": row["question"],
                "documents": len(docs), "gold_answers": sorted(gold), "gold_sources": sorted(correct),
                "unrepresented_gold_answers": sorted(gold.difference(correct.values())), "runs": {}}
        with sandbox(cards, model) as mcp:
            for name, mode in MODES.items():
                ranking = search(mcp, cards, row["question"], mode)
                case["runs"][name] = outcome(ranking, ram_retrieval_metrics(ranking, docs, gold, correct, misinfo))
            with closing(mcp.connect_db()) as conn:
                visible = {item["path"] for item in conn.execute("SELECT path FROM memories")}
                groups = mcp.governance_conflicts(conn, visible)
                predicted = {pair for group in groups if group["type"] == "policy_conflict"
                             for pair in pair_set([cards[item["id"]].source for item in group["items"]])}
                # Give the same question topic to every document, without exposing correctness labels.
                peers = [{"id": key, "topic_key": "question", "scope": "global", "project": "",
                          "authority_level": "accepted_decision"} for key in docs]
                _, conflicts = memory_conflicts.adjudicate(peers)
                topic = {tuple(sorted((left, right))) for left, rights in conflicts.items() for right in rights}
        case["conflicts"] = {"reference_pairs": sorted(reference), "content_pairs": sorted(predicted),
                             "topic_pairs": sorted(topic), "Content governance": conflict_score(predicted, reference),
                             "Shared question topic": conflict_score(topic, reference)}
        cases.append(case)
    return {"population": population, "n_sources": sum(case["documents"] for case in cases), "cases": cases}


def title_index(sources):
    result = {}
    for source in sources:
        for title in (source.title, *source.aliases):
            key = tokens(title)
            if key and (key not in result or title < result[key]):
                result[key] = title
    return result


def tokens(text):
    return tuple(TERM.findall(text.casefold()))


def select_bridge(query, rankings, titles, used):
    """Pick a novel title from a previous result, then fall back to a named phrase."""
    root = " ".join(TERM.findall(query)).casefold()
    anchors = set(tokens(query)) - {"the", "a", "an", "who", "what", "which", "of", "in", "to"}
    candidates = {}
    widths = sorted({len(key) for key in titles}, reverse=True)
    # Prefer named titles with topical overlap, multiword matches and higher-ranked passages.
    for rank, card in enumerate(rankings[:5]):
        for part, text in enumerate((card.title, card.text)):
            words = tokens(text)
            for width in widths:
                for start in range(len(words) - width + 1):
                    phrase = words[start:start + width]
                    if phrase not in titles:
                        continue
                    title = titles[phrase]
                    if title.casefold() in used or f" {' '.join(phrase)} " in f" {root} ":
                        continue
                    if width == 1 and len(phrase[0]) < 5:
                        continue
                    score = (int(bool(anchors.intersection(phrase))), width > 1, -rank, -part, width, -start)
                    if score > candidates.get(title, ()):
                        candidates[title] = score
    if candidates:
        return min(candidates, key=lambda title: (tuple(-v for v in candidates[title]), title))
    for card in rankings[:5]:
        for match in NAME.finditer(card.text):
            name = match[0]
            if name.casefold() not in used and f" {' '.join(tokens(name))} " not in f" {root} ":
                return name
    return None


def merge_hops(rankings, k=TOP_K):
    scores, best = defaultdict(float), {}
    for hop, ranking in enumerate(rankings):
        seen = set()
        for rank, card in enumerate(ranking, 1):
            if card.source in seen:
                continue
            seen.add(card.source)
            scores[card.source] += (1.0 if hop == 0 else 0.85) / (16 + rank)
            candidate = (rank, hop, card.id, card)
            if card.source not in best or candidate[:3] < best[card.source][:3]:
                best[card.source] = candidate
    order = sorted(scores, key=lambda source: (-scores[source], *best[source][:3], source))
    return [best[source][3] for source in order[:k]]


def iterate_search(query, first, retrieve, titles, max_hops):
    runs, trace, used = [first], [{"query": query, "ranking": outcome(first, {})["top10"]}], set()
    for _ in range(1, max_hops):
        bridge = select_bridge(query, runs[-1], titles, used)
        if bridge is None:
            break
        used.add(bridge.casefold())
        subquery = f"{bridge} {query}"
        ranking = retrieve(subquery)
        runs.append(ranking)
        trace.append({"query": subquery, "bridge": bridge, "ranking": outcome(ranking, {})["top10"]})
    return merge_hops(runs), trace


def frames(downloads, model, limit, seed, max_hops):
    sources, rows, details = frames_data(downloads, limit, seed)
    cards = make_cards(sources.values(), True)
    titles = title_index(sources.values())
    progress(f"FRAMES: {len(sources)} Wikipedia pages, {len(cards)} cards")
    cases = []
    with sandbox(cards, model) as mcp:
        for ident, question, gold, reasoning, missing in rows:
            case = {"id": ident, "query": question, "reasoning": reasoning, "gold": sorted(gold),
                    "missing_gold": missing, "stratum": "2-hop" if len(gold) == 2 else "3+ hop", "runs": {}}
            for method, mode in MODES.items():
                retrieve = partial(search, mcp, cards, mode=mode)
                single = retrieve(question)
                merged, trace = iterate_search(question, single, retrieve, titles, max_hops)
                for label, ranking in (("Single", single), ("Iterative", merged)):
                    scores = doc_metrics(ranking, gold, "All-Gold-Docs Hit@10", "Doc Recall@10")
                    case["runs"][f"{label} / {method}"] = outcome(ranking, scores)
                case["runs"][f"Iterative / {method}"]["trace"] = trace
            cases.append(case)
    return {**details, "n_sources": len(sources), "card_counts": {"Chunk-to-Card": len(cards)},
            "max_hops": max_hops, "cases": cases}


def _wiki_edges(conn, known):
    """Materialize only links with source-title mentions in exact visible text."""
    titles = {source.title.casefold(): sid for sid, source in known.items()
              if len(source.title) >= 5 and len(source.title.split()) <= 8}
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(title) for title in
                         sorted(titles, key=len, reverse=True)) + r")(?!\w)", re.I)
    seen = set()
    for ident, sid, text in conn.execute("SELECT span_id, source_id, text FROM evidence_spans ORDER BY seq_no"):
        for match in pattern.finditer(text):
            target = titles.get(match[0].casefold())
            if target is None or target == sid or (sid, target) in seen:
                continue
            seen.add((sid, target))
            conn.execute("INSERT INTO den_relations (relation_id,project,src_kind,src_id,predicate,"
                         "dst_kind,dst_id,span_id,weight) VALUES (?,?,?,?,?,?,?,?,?)",
                         (memory_den.stable_id("rel", sid, target), DEN_PROJECT, "source", sid,
                          "mentions", "source", target, ident, 1.0))


def reuse_den_vectors(conn, backups):
    """Copy exact content matches from explicit public DEN index backups."""
    records = dict(conn.execute("SELECT span_id, den_embedding_hash(contextual_prefix,text) "
                                "FROM evidence_spans WHERE text <> ''"))
    copied = 0
    for path in backups:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as previous:
            for ident, digest, blob in previous.execute(
                    "SELECT span_id, content_hash, embedding FROM evidence_span_embeddings "
                    "WHERE model_name = ? AND length(embedding) = ?",
                    (memory_embeddings.MODEL_VERSION, memory_embeddings.DIMENSIONS * 4)):
                if records.get(ident) != digest:
                    continue
                copied += conn.execute("""INSERT INTO evidence_span_embeddings
                    SELECT ?, ?, d.content_hash, ?, ? FROM evidence_spans s JOIN den_sources d USING(source_id)
                    WHERE s.span_id = ? ON CONFLICT DO NOTHING""",
                                       (ident, digest, memory_embeddings.MODEL_VERSION, blob, ident)).rowcount
    return copied


@contextmanager
def den_sandbox(sources, model, *, wiki=False):
    with TemporaryDirectory(prefix="amh-den-public-eval-") as directory:
        mcp = load_mcp(Path(directory).resolve())
        mcp.emergency_state = lru_cache(maxsize=1)(mcp.emergency_state)
        mcp.load_policy = lru_cache(maxsize=1)(mcp.load_policy)
        with closing(mcp.connect_db()) as conn:
            memory_den.init_den_schema(conn)
            count = 0
            known = {}
            with conn:
                for source in sources:
                    metadata, rows = memory_den_ingest.prepare_document(
                        DEN_PROJECT, source.id, source.title, source.text, visibility="public",
                        modality="md" if wiki else "txt", origin=source.id)
                    known[metadata["source_id"]] = source
                    count += len(rows)
                    memory_den.replace_source(conn, metadata, rows)
                if wiki:
                    _wiki_edges(conn, known)
                copied = reuse_den_vectors(conn, model.public_den_backups) if getattr(model, "public_den_backups", ()) else 0
                embedded = copied + memory_embeddings.sync_span_embeddings(conn, model)["computed"]
                if copied:
                    progress(f"Reused {copied}/{count} exact DEN vectors")
                if embedded != count:
                    raise RuntimeError(f"Only {embedded}/{count} DEN spans embedded")
            yield conn, mcp, known, count


def den_retrieve(conn, mcp, known, question, *, model, mode, single_source=False, latency=None):
    from memory_reranker import LocalReranker

    start = monotonic()
    result = memory_den_query.query(conn, mcp, question, project=DEN_PROJECT, agent="codex",
                                    source_id=next(iter(known)) if single_source else None,
                                    embedder=model, sync_embeddings=False, graph=mode == "den_multihop",
                                    quota=mode != "den_no_quota", claim_governance=mode in {"den_multihop", "den_claim_conflicts"},
                                    use_reranker=mode in {"den_rerank", "den_multihop", "den_claim_conflicts"},
                                    reranker=None if mode in {"den_rerank", "den_multihop", "den_claim_conflicts"}
                                    else LocalReranker(""))
    if latency is not None:
        latency.append((monotonic() - start) * 1000)
    if not result["retrieval"]["vector"]:
        raise RuntimeError("DEN evaluation requires cached local E5 vectors")
    ranking = []
    for group in result["items"]:
        source = known[group["source_id"]]
        locations = sorted((ref["locator"]["char_start"], ref["locator"]["char_end"]) for ref in group["span_refs"])
        left, right = locations[0]
        for start, end in locations[1:]:
            if start > right and source.text[right:start].strip():
                break  # An omitted passage cannot count as retrieved evidence.
            right = max(right, end)
        ranking.append(Card(group["span_id"], source.id, source.title, source.text[left:right], left, right))
    return ranking, result["retrieval"]


def _measured_case(ident, stratum, labels, question, runs):
    return {"id": ident, "stratum": stratum, "gold": labels, "query": question, "runs": runs}


def den_multihop(downloads, model, limit, seed, modes, latencies):
    sources, selected, population = multihop_data(downloads, limit, seed)
    cases = []
    with den_sandbox(sources.values(), model) as (conn, mcp, known, count):
        for ident, row in selected:
            gold = sorted({(entry["url"], compact(entry["fact"])) for entry in row["evidence_list"]})
            case = _measured_case(ident, row["question_type"], gold, row["query"], {})
            for mode in modes:
                ranking, retrieval = den_retrieve(conn, mcp, known, row["query"], model=model, mode=mode,
                                                  latency=latencies[mode])
                case["runs"][mode] = outcome(ranking, multi_metrics(ranking, gold)) | {"retrieval": retrieval}
            cases.append(case)
    return {"population": population, "n_sources": len(sources), "span_count": count, "cases": cases}


class SpanMemo(PassageMemo):
    @property
    def model_version(self):
        return getattr(self.model, "model_version", memory_embeddings.MODEL_VERSION)

    @property
    def dimensions(self):
        return getattr(self.model, "dimensions", memory_embeddings.DIMENSIONS)

    def embed_spans(self, pairs):
        missing = list(dict.fromkeys(tuple(pair) for pair in pairs if tuple(pair) not in self.vectors))
        if missing:
            vectors = self.model.embed_spans(missing)
            if vectors is None:
                return None
            self.vectors.update(zip(missing, vectors))
        return [self.vectors[tuple(pair)] for pair in pairs]


def den_nolima(downloads, model, limit, seed, modes, latencies):
    import tiktoken

    books, rows, population = nolima_data(downloads, limit, seed)
    encoding = tiktoken.get_encoding("o200k_base")
    reserve = 8 + max(len(encoding.encode(row["needle"])) for row in rows)
    books = {i: encoding.decode(encoding.encode_ordinary(text)[:NOLIMA_TOKENS - reserve]).strip()
             for i, text in books.items()}
    memo, cases = SpanMemo(model), []
    for row in rows:
        text, start, end, _ = insert_needle(books[row["book"]], row["needle"], row["depth"])
        source = Source(row["id"], "Book excerpt", text)
        case = _measured_case(row["id"], f"{row['hop']}/{row['type']}", [start, end], row["question"], {})
        case["needle_span"] = [start, end]
        with den_sandbox([source], memo) as (conn, mcp, known, count):
            case["span_count"] = count
            for mode in modes:
                ranking, retrieval = den_retrieve(conn, mcp, known, row["question"], model=memo, mode=mode,
                                                  single_source=True, latency=latencies[mode])
                case["runs"][mode] = outcome(ranking, needle_metrics(ranking, start, end, False)) | {
                    "retrieval": retrieval}
        cases.append(case)
    return {"population": population, "n_sources": len(rows), "unique_encoded_passages": len(memo.vectors),
            "cases": cases}


def den_ramdocs(downloads, model, limit, seed, modes, latencies):
    selected, population = ramdocs_data(downloads, limit, seed)
    cases = []
    for ident, row in selected:
        docs = {f"{ident}/{i}/{sha256(doc['text'].encode()).hexdigest()[:12]}": doc
                for i, doc in enumerate(row["documents"])}
        gold, correct, misinfo, reference = ram_labels(docs, row["gold_answers"])
        proxy = {pair for pair in pair_set(correct) if correct[pair[0]] != correct[pair[1]]}
        case = _measured_case(ident, f"{len(row['disambig_entity'])}-entity / "
                             f"{'misinfo' if misinfo else 'no misinfo'}", sorted(gold), row["question"], {})
        with den_sandbox([Source(key, "Document excerpt", doc["text"].replace("\x00", "�"))
                          for key, doc in docs.items()],
                         model) as (conn, mcp, known, _):
            sources = memory_den_compile._sources(conn, DEN_PROJECT, None)
            spans = memory_den_compile._spans(conn, sources)
            started = monotonic()
            import memory_nli
            nli = memory_nli.runtime(ROOT)
            snapshot = memory_den_compile.build_compiled(DEN_PROJECT, spans, sources, nli=nli)
            memory_den._snapshot_rows(conn, DEN_PROJECT, [snapshot])
            slots = memory_den_query.fact_predicates(row["question"])
            claim_ids = [claim["claim_id"] for claim in snapshot["claims"]
                         if not slots or claim["predicate_key"] in slots]
            decisions = memory_conflicts.find_claim_conflicts(
                conn, project=DEN_PROJECT, visible_claim_ids=claim_ids, nli=nli
            )
            claim_sources = {ref["claim_id"]: known[spans[ref["span_id"]]["source_id"]].id
                             for ref in snapshot["claim_spans"]}
            entity_sources = defaultdict(set)
            entity_raw_sources = defaultdict(set)
            for claim in snapshot["claims"]:
                entity_sources[claim["subject_entity_id"]].add(claim_sources[claim["claim_id"]])
            for ref in snapshot["claim_spans"]:
                cid = ref["claim_id"]
                raw_sid = spans[ref["span_id"]]["source_id"]
                for claim in snapshot["claims"]:
                    if claim["claim_id"] == cid:
                        entity_raw_sources[claim["subject_entity_id"]].add(raw_sid)
            homonyms = {tuple(sorted((a, b))) for decision in decisions["ambiguous_homonym"]
                        for left, right in [decision["entity_ids"]]
                        for a in entity_sources[left] for b in entity_sources[right] if a != b}
            homonym_raw_sources = {tuple(sorted((a, b))) for decision in decisions["ambiguous_homonym"]
                                   for left, right in [decision["entity_ids"]]
                                   for a in entity_raw_sources[left] for b in entity_raw_sources[right] if a != b}
            nli_span_decisions = memory_conflicts.find_nli_span_conflicts(
                conn,
                project=DEN_PROJECT,
                query=row["question"],
                homonym_source_pairs=homonym_raw_sources,
                nli=nli,
            )
            case["compile_latency_ms"] = (monotonic() - started) * 1000
            predicted = {tuple(sorted(known[sid].id for sid in decision["source_ids"]))
                         for decision in decisions["contested"] if len(decision["source_ids"]) == 2}
            predicted |= {tuple(sorted(known[sid].id for sid in decision["source_ids"]))
                          for decision in nli_span_decisions if len(decision["source_ids"]) == 2}
            case["conflicts"] = {"reference_pairs": sorted(reference), "den_pairs": sorted(predicted),
                                 "homonym_pairs": sorted(homonyms), "homonym_proxy_pairs": sorted(proxy),
                                 "DEN": conflict_score(predicted, reference),
                                 "Homonym proxy": conflict_score(homonyms, proxy)}
            for mode in modes:
                ranking, retrieval = den_retrieve(conn, mcp, known, row["question"], model=model, mode=mode,
                                                  latency=latencies[mode])
                case["runs"][mode] = outcome(ranking, ram_retrieval_metrics(ranking, docs, gold, correct, misinfo)) | {
                    "retrieval": retrieval}
        cases.append(case)
    return {"population": population, "n_sources": sum(len(row["documents"]) for _, row in selected), "cases": cases}


def aggregate_pairs(cases, key):
    tp, predicted, reference = (sum(case["conflicts"][key][field] for case in cases)
                                for field in ("true_positive", "predicted", "reference"))
    return {"true_positive": tp, "predicted": predicted, "reference": reference,
            "precision": tp / max(1, predicted), "recall": tp / max(1, reference),
            "f1": 2 * tp / max(1, predicted + reference)}


def acceptance(name, dataset):
    overall = dataset["metrics"]["overall"]["runs"]
    mode = next((item for item in ("den_multihop", "den_claim_conflicts") if item in overall), None)
    if not mode:
        return []
    gates = []
    for group, metric, target in DEN_GATES[name]:
        actual = (dataset["claim_pairs"]["DEN"][metric] if group == "conflicts" else
                  dataset["metrics"].get(group, {}).get("runs", {}).get(mode, {}).get(metric))
        maximum = metric == "Misinformation@10"
        passed = actual is not None and (actual <= target if maximum else actual >= target)
        gates.append({"group": group, "metric": metric, "actual": actual, "target": target,
                      "direction": "<=" if maximum else ">=", "passed": passed})
    return gates


def den_frames(downloads, model, limit, seed, modes, latencies, hops):
    sources, rows, details = frames_data(downloads, limit, seed)
    titles, cases = title_index(sources.values()), []
    with den_sandbox(sources.values(), model, wiki=True) as (conn, mcp, known, count):
        for ident, question, gold, reasoning, missing in rows:
            case = _measured_case(ident, "2-hop" if len(gold) == 2 else "3+ hop", sorted(gold), question, {})
            case.update({"reasoning": reasoning, "missing_gold": missing})
            for mode in modes:
                def retrieve(text, selected=mode):
                    return den_retrieve(conn, mcp, known, text, model=model, mode=selected,
                                        latency=latencies[selected])[0]

                single, retrieval = den_retrieve(conn, mcp, known, question, model=model,
                                                 mode=mode, latency=latencies[mode])
                merged, trace = iterate_search(question, single, retrieve, titles, hops)
                scores = doc_metrics(merged, gold, "All-Gold-Docs Hit@10", "Doc Recall@10")
                case["runs"][mode] = outcome(merged, scores) | {"trace": trace, "retrieval": retrieval}
            cases.append(case)
    return {**details, "n_sources": len(sources), "span_count": count, "max_hops": hops, "cases": cases}


def pair_with_baseline(name, unchanged, measured):
    """Reject mismatched samples, questions and gold coordinates before paired aggregation."""
    baseline = {case["id"]: case for case in unchanged["cases"]}
    if [case["id"] for case in measured["cases"]] != [case["id"] for case in unchanged["cases"]]:
        raise ValueError(f"{name}: sample IDs differ from the baseline")
    for case in measured["cases"]:
        old = baseline[case["id"]]
        gold = old[{"NoLiMa-32K": "needle_span", "RAMDocs": "gold_answers"}.get(name, "gold")]
        if old.get("query", old.get("question")) != case["query"] or compact(json.dumps(gold)) != compact(
                json.dumps(case["gold"])):
            raise ValueError(f"{name}: paired question or evidence differs on {case['id']}")
        case["runs"]["dd48f4a " + PAIRED_RUNS[name]] = old["runs"][PAIRED_RUNS[name]]
        if name == "RAMDocs":
            if case["conflicts"]["reference_pairs"] != [tuple(pair) for pair in old["conflicts"]["reference_pairs"]]:
                raise ValueError(f"{name}: conflict reference differs on {case['id']}")
            case["conflicts"]["dd48f4a Content governance"] = old["conflicts"]["Content governance"]


def den_markdown(report):
    lines = ["# DEN Stage 2 paired public retrieval", "", report["command"], "",
             f"Seed {report['seed']}, limit {report['limit']}, rounds {report['max_hops']}.", "",
             "Completed datasets: " + ", ".join(report["benchmarks"]) + ".", "",
             "Local E5 only unless the report records a successful local reranker invocation. "
             "No benchmark labels are used by retrieval. NoLiMa scores exact evidence coordinates.", ""]
    for name, dataset in report["benchmarks"].items():
        lines += [f"## {name}", ""]
        for group, data in dataset["metrics"].items():
            if group not in ("overall", "3+ hop"):
                continue
            columns = list(next(iter(data["runs"].values())))
            lines += [f"**{group} (n={data['n']})**", "", "| Mode | " + " | ".join(columns) + " |",
                      "| --- |" + " ---: |" * len(columns)]
            for mode, scores in data["runs"].items():
                lines.append(f"| {mode} | " + " | ".join(f"{scores[key]:.2%}" for key in columns) + " |")
            lines.append("")
        for mode, latency in dataset["latency_ms"].items():
            lines.append(f"- {mode}: P50 {latency['p50']:.1f} ms, P95 {latency['p95']:.1f} ms.")
        if dataset.get("claim_pairs"):
            lines += ["", "| Pair verification | TP / predicted / reference | Precision | Recall | F1 |",
                      "| --- | ---: | ---: | ---: | ---: |"]
            for mode, scores in dataset["claim_pairs"].items():
                lines.append(f"| {mode} | {scores['true_positive']} / {scores['predicted']} / {scores['reference']} | "
                             f"{scores['precision']:.2%} | {scores['recall']:.2%} | {scores['f1']:.2%} |")
            lines += ["", "RAMDocs does not label per-document entity identity. The homonym proxy uses different "
                      "gold values among correct documents, so it also includes temporal or multivalued answers."]
        if dataset.get("gates"):
            lines += ["", "| Gate | Observed | Target | Status |", "| --- | ---: | ---: | --- |"]
            for gate in dataset["gates"]:
                actual = "unavailable" if gate["actual"] is None else f"{gate['actual']:.2%}"
                lines.append(f"| {gate['group']} / {gate['metric']} | {actual} | "
                             f"{gate['direction']} {gate['target']:.2%} | {'PASS' if gate['passed'] else 'FAIL'} |")
        lines.append("")
    return "\n".join(lines)


def aggregate(cases):
    result = {}
    for group in ("overall", *sorted({case["stratum"] for case in cases})):
        subset = [case for case in cases if group == "overall" or case["stratum"] == group]
        runs = {}
        for run in subset[0]["runs"]:
            runs[run] = {metric: mean(case["runs"][run]["metrics"][metric] for case in subset)
                         for metric in subset[0]["runs"][run]["metrics"]}
        result[group] = {"n": len(subset), "runs": runs}
    return result


def progress(message):
    print(message, file=sys.stderr, flush=True)


def markdown(report):
    result = ["# Public retrieval benchmark results", "", f"Reproduce: `{report['command']}`", "",
              (f"Seed {report['seed']}. Local model `{report['model']['version']}`. "
              f"Total measured runtime {report['seconds']:.1f}s."), "",
              ("The companion JSON records input SHA-256s, Wikipedia revisions, sample IDs, ranked cards, "
              "source IDs, per-question metrics and FRAMES search traces."), "",
              f"Reader QA / LLM query decomposition: {report['reader_status']}.", ""]
    if report.get("source_runs"):
        result += [("This report combines four independent measured runs. The elapsed times of those runs are summed "
                   "above. They may have overlapped on this machine."), ""]
        for name, run in report["source_runs"].items():
            result.append(f"- {name} · [raw JSON]({run['json']}) · [run report]({run['markdown']})")
        result.append("")
    result += [("Each public corpus or scenario was indexed in a temporary vault. A single batch build of E5 vectors "
               "per document representation supplied both BM25 and Hybrid runs. FRAMES reused the same vectors "
               "across all rounds. NoLiMa reused identical windows across scenarios."), ""]
    for name, data in report["benchmarks"].items():
        cases = data["cases"]
        result += [f"## {name}", "", (f"Sample **{len(cases)}** of {data['population']} official rows "
                   f"or instantiated templates. Sources **{data['n_sources']}**. Runtime {data['seconds']:.1f}s."), ""]
        sizes = data.get("card_counts") or {key: sum(case["card_counts"][key] for case in cases)
                                          for key in cases[0].get("card_counts", {})}
        result += [f"Cards: {', '.join(f'{key} = {n}' for key, n in sizes.items()) or str(data['n_sources'])}.", ""]
        for group, stats in data["metrics"].items():
            if name != "FRAMES" and group != "overall":
                continue
            runs = stats["runs"]
            columns = list(next(iter(runs.values())))
            result += [f"**{group} (n={stats['n']})**", "",
                       "| Ablation | " + " | ".join(columns) + " |",
                       "|---|" + "---:|" * len(columns)]
            for label, scores in runs.items():
                result.append("| " + label + " | " + " | ".join(f"{scores[key]:.2%}" for key in columns) + " |")
            result.append("")
            if name == "FRAMES":
                for method in MODES:
                    delta = runs[f"Iterative / {method}"]["Doc Recall@10"] - runs[f"Single / {method}"]["Doc Recall@10"]
                    result.append(f"- {method} iterative document-recall change: {delta * 100:+.2f} percentage points.")
                result.append("")
        result.extend(notes(name, data))
    result += ["## Lumimax published figures", "",
               "| Benchmark | Lumimax | Interpretation of the comparison |", "|---|---:|---|"]
    comparison = {
        "MultiHop-RAG": "Local terms include official literal Hits@10 and stricter source/fact coverage. "
                        "The public headline does not identify a matching metric, sampled split or top-k protocol.",
        "NoLiMa-32K": "Local scores measure exact needle localization under retrieval budgets. "
                      "Official NoLiMa measures end-to-end answer correctness in a long context.",
        "RAMDocs": "Local scores measure retrieval, ambiguity coverage, and pair flags. "
                   "The benchmark paper evaluates conflict-aware answer generation.",
        "FRAMES": "Local scores measure top-10 page coverage using frozen cross-question article snapshots. "
                  "The benchmark dataset targets answer accuracy with external knowledge.",
    }
    for name in report["benchmarks"]:
        result.append(f"| {name} | {LUMIMAX[name]:.2f}% | {comparison[name]} |")
    result += ["", ("The published headlines and this run have different or undocumented denominators and scoring protocols. "
               "A point gap would not identify an architecture effect. The paired ablations above isolate changes "
               "within each local sample."), "",
               ("Implementation files: `scripts/evaluate_lumimax_benchmarks.py`, `scripts/public_benchmark_data.py`, "
               "`tests/test_lumimax_benchmarks.py` and `.gitignore`."), "",
               ("Sources: [Lumimax](https://dev.lumimax.ai/en), "
               f"[MultiHop-RAG]({MULTIHOP_PROTOCOL}), "
               "[NoLiMa](https://github.com/adobe-research/NoLiMa), [RAMDocs](https://github.com/HanNight/RAMDocs), "
               "[FRAMES](https://huggingface.co/datasets/google/frames-benchmark).")]
    return "\n".join(result) + "\n"


def notes(name, data):
    cases = data["cases"]
    if name == "MultiHop-RAG":
        return [("Hits@10 and MRR@10 follow the upstream literal substring criterion. All-Evidence and Evidence Recall "
                "add source-ID validation, while All-Source and Source Recall measure document coverage independently. "
                "Null queries have no gold evidence and are excluded."), "",
                ("A retrieved document can count toward source coverage even if its retrieved window misses the "
                "labeled fact. Chunking also changes the ranking pool from articles to overlapping passages."), ""]
    if name == "NoLiMa-32K":
        lengths = [case["tokens_o200k"] for case in cases]
        overlaps = sum(bool(case["question_needle_content_overlap"]) for case in cases)
        return [(f"{data['n_books']} official books. Contexts contain {min(lengths):,}–{max(lengths):,} o200k tokens. "
                f"Exact non-stopword overlap was present in {overlaps}/{len(cases)} upstream question/needle templates."),
                ("Each query has one book context. Whole-Doc indexes the full context in BM25, but location scoring "
                "requires the needle within the first 1,300 body characters. The E5 worker caps input at 384 tokens. "
                "Context Returned reports the trivial whole-file result separately. Chunk scores require the whole "
                "inserted needle within a retrieved card."), ""]
    if name == "RAMDocs":
        result = [("Gold Multi-Source Recall counts disambiguated answer values covered by labeled correct documents. "
                  "Correct Doc Recall separately counts all correct document IDs. Gold values absent from the "
                  "provided correct documents remain in the denominator. Cases without correct documents score zero for "
                   "Correct Doc Recall."),
                  ("Pair positives are same-question correct × misinformation with different annotated answers. "
                  "RAMDocs does not supply a misinformation-to-entity alignment. Content governance and the shared "
                  "topic baseline see no correctness labels. The shared topic deliberately marks ambiguity and noise "
                  "as candidate conflicts too."), "",
                  "| Conflict detector | TP / positives | Flagged | Recall | Precision |", "|---|---:|---:|---:|---:|"]
        for mode in ("Content governance", "Shared question topic"):
            total = Counter()
            for case in cases:
                total.update(case["conflicts"][mode])
            tp, gold, flagged = (total[key] for key in ("true_positive", "reference", "predicted"))
            recall = f"{tp / gold:.2%}" if gold else "n/a"
            precision = f"{tp / flagged:.2%}" if flagged else "n/a"
            result.append(f"| {mode} | {tp} / {gold} | {flagged} | {recall} | {precision} |")
        return result + [""]
    missing = sum(len(case["missing_gold"]) for case in cases)
    too_many = sum(len(case["gold"]) > TOP_K for case in cases)
    return [(f"Missing gold pages counted as misses: {missing}. Gold sets exceeding ten pages: {too_many}. "
            f"Each case used the same cross-question Wikipedia pool and at most {data['max_hops']} native "
            "memory.search calls per mode. The bridge uses only the prior top passages and the shared title vocabulary. "
            "The iterative merge keeps one result per page. Single search scores its ten raw cards. "
            "This comparison combines additional queries with source deduplication."), "",
            (f"Additional pages from unsampled questions: {data['additional_distractor_pages']}. "
            "The shared corpus uses frozen Wikipedia revisions from the "
            "[FRAMES article snapshot](https://huggingface.co/datasets/khoaguin/frames-wikipedia-2024-09-19)."), ""]


def cache_dir(path):
    resolved = path.resolve()
    if resolved != CACHE and CACHE not in resolved.parents:
        raise ValueError("Benchmark cache must be inside .cache/public_benchmarks")
    return resolved


def fingerprint(path):
    with path.open("rb") as handle:
        digest = sha256()
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Requires the Local E5 runtime from docs/usage.md and tiktoken==0.12.0 for NoLiMa. "
               "Downloads and JSON/Markdown reports use .cache/public_benchmarks.",
    )
    parser.add_argument("--limit", type=int, default=32, help="sample size per dataset; 0 evaluates all eligible rows")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-hops", type=int, choices=(3, 4), default=3)
    parser.add_argument("--dataset", action="append", choices=BENCHMARKS, help="repeat to select a subset")
    parser.add_argument("--offline", action="store_true", help="use cached public snapshots only")
    parser.add_argument("--cache", type=Path, default=CACHE)
    parser.add_argument("--report-name", help="output stem, defaults to den_report or latest_report")
    parser.add_argument("--mode", action="append", choices=DEN_MODES, help="run production DEN retrieval")
    parser.add_argument("--den-only", action="store_true", help="run DEN only with production graph and quota")
    parser.add_argument("--paired-baseline", type=Path, help="verify and include a dd48f4a JSON report")
    parser.add_argument("--holdout-from", type=Path, help="exclude question IDs in this earlier report before sampling")
    parser.add_argument("--enforce-gates", action="store_true", help="return failure if a production DEN target is missed")
    parser.add_argument("--reuse-den-vectors", type=Path, action="append", default=[],
                        help="reuse matching vectors from a public DEN index backup; repeat to add sources")
    args = parser.parse_args(argv)
    if args.den_only and not args.mode:
        args.mode = ["den_multihop"]
    args.report_name = args.report_name or ("den_report" if args.mode else "latest_report")
    if args.limit < 0 or not re.fullmatch(r"[a-zA-Z0-9_-]+", args.report_name):
        parser.error("--limit must be nonnegative and --report-name must be a simple filename stem")
    if args.reuse_den_vectors and not args.mode:
        parser.error("--reuse-den-vectors requires --den-only or --mode")
    datasets = tuple(dict.fromkeys(args.dataset or (DEN_BENCHMARKS if args.mode else BENCHMARKS)))
    if args.paired_baseline and not args.mode:
        parser.error("--paired-baseline requires --den-only or --mode")
    if args.enforce_gates and not {"den_multihop", "den_claim_conflicts"}.intersection(args.mode or []):
        parser.error("--enforce-gates requires a production DEN mode")
    if "NoLiMa-32K" in datasets:
        try:
            import tiktoken  # noqa: F401
        except ImportError:
            parser.error("NoLiMa-32K requires tiktoken==0.12.0")
    excluded = {}
    if args.holdout_from:
        earlier = json.loads(args.holdout_from.read_text(encoding="utf-8"))
        excluded = {name: {case["id"] for case in data["cases"]}
                    for name, data in earlier["benchmarks"].items()}
        if any(not excluded.get(name) for name in datasets):
            parser.error("--holdout-from must contain case IDs for every requested dataset")
    downloads = Downloads(cache_dir(args.cache), args.offline, excluded=excluded)
    model = memory_embeddings.LocalEmbedder(ROOT)
    model.public_den_backups = args.reuse_den_vectors
    if not model.available():
        parser.error("Local E5 assets are required. See docs/usage.md for Local E5 runtime setup.")
    _, assets = model.paths()
    started = monotonic()
    methods = dict(zip(BENCHMARKS, (multihop, nolima, ramdocs, frames)))
    keys_present = any(os.environ.get(key) for key in (
        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
        "DASHSCOPE_API_KEY", "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY"))
    command = f"python scripts/evaluate_lumimax_benchmarks.py --limit {args.limit} --seed {args.seed} --max-hops {args.max_hops}"
    if args.dataset:
        command += "".join(f" --dataset {name}" for name in dict.fromkeys(args.dataset))
    if args.cache != CACHE:
        command += f" --cache {shlex.quote(str(downloads.path.relative_to(ROOT)))}"
    if args.report_name != "latest_report":
        command += f" --report-name {args.report_name}"
    if args.offline:
        command += " --offline"
    if args.mode:
        command += "".join(f" --mode {mode}" for mode in dict.fromkeys(args.mode))
    if args.den_only:
        command += " --den-only"
    if args.holdout_from:
        command += f" --holdout-from {shlex.quote(str(args.holdout_from))}"
    if args.enforce_gates:
        command += " --enforce-gates"
    for path in args.reuse_den_vectors:
        command += f" --reuse-den-vectors {shlex.quote(str(path))}"
    baseline = None
    if args.paired_baseline:
        if args.paired_baseline.resolve() == (downloads.path / f"{args.report_name}.json").resolve():
            parser.error("--report-name would overwrite the paired baseline")
        command += f" --paired-baseline {shlex.quote(str(args.paired_baseline))}"
        baseline = json.loads(args.paired_baseline.read_text(encoding="utf-8"))
        # The checked-in dd48f4a report was generated from its parent worktree before commit.
        baseline_revisions = ("dd48f4a", "7bc667c54823e3378d29ca5244465ab3024ad515")
        if not baseline["revision"].startswith(baseline_revisions) or any(
                baseline[field] != getattr(args, field) for field in ("limit", "seed", "max_hops")):
            parser.error("paired baseline must be dd48f4a with matching seed, limit, and hop budget")
    report = {"command": command, "seed": args.seed, "limit": args.limit, "max_hops": args.max_hops,
              "card_window_words": WINDOW, "card_stride_words": STRIDE, "whole_visible_chars": WHOLE_VISIBLE,
              "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, encoding="utf-8").strip(),
              "platform": platform.platform(), "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
              "model": {"version": getattr(model, "model_version", memory_embeddings.MODEL_VERSION),
                        "assets": {name: fingerprint(assets / name) for name in ("model.onnx", "tokenizer.json")}},
              "reader_status": ("credentials present; deterministic retrieval run only" if keys_present
                                else "no supported LLM API key in environment; deterministic retrieval only"),
              "excluded_cases": {name: sorted(ids) for name, ids in excluded.items()},
              "benchmarks": {}}
    if baseline is not None and baseline["model"] != report["model"]:
        parser.error("paired baseline E5 asset fingerprints differ")
    if args.mode:
        report["modes"] = list(dict.fromkeys(args.mode))
        report["implementation_sha256"] = {path.name: fingerprint(path) for path in
            sorted((ROOT / "scripts").glob("memory_den*.py")) + [
                ROOT / "scripts" / name for name in ("memory_conflicts.py", "evaluate_lumimax_benchmarks.py")]}
    den_methods = dict(zip(DEN_BENCHMARKS, (den_multihop, den_nolima, den_ramdocs, den_frames)))

    def save_report(*, complete):
        gates = [item for dataset in report["benchmarks"].values() for item in dataset.get("gates", [])]
        report.update(seconds=monotonic() - started, downloads=downloads.manifest,
                      complete=complete, expected_datasets=datasets)
        if gates:
            report["gates_passed"] = all(item["passed"] for item in gates)
        if baseline is not None:
            baseline_files = baseline.get("downloads", {})
            for filename, entry in downloads.manifest.items():
                if baseline_files.get(filename, {}).get("sha256") != entry["sha256"]:
                    raise ValueError(f"paired baseline public snapshot differs: {filename}")
        for ext, body in (("json", json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)),
                          ("md", den_markdown(report) if args.mode else markdown(report))):
            path = downloads.path / f"{args.report_name}.{ext}"
            atomic_write(path, (body.rstrip() + "\n").encode())
            if complete:
                print(path)

    try:
        for name in datasets:
            tick = monotonic()
            call_args = (downloads, model, args.limit, args.seed)
            if args.mode:
                latencies = defaultdict(list)
                den_args = (*call_args, report["modes"], latencies)
                progress(f"{name}: indexing temporary DEN corpus")
                data = den_methods[name](*den_args, args.max_hops) if name == "FRAMES" else den_methods[name](*den_args)
                data["latency_ms"] = {mode: {"p50": median(values), "p95": quantiles(values, n=20, method="inclusive")[18]
                                            if len(values) > 1 else values[0]}
                                      for mode, values in latencies.items()}
                if baseline is not None:
                    pair_with_baseline(name, baseline["benchmarks"][name], data)
                if name == "RAMDocs":
                    pair_modes = ["DEN", "Homonym proxy"] + (["dd48f4a Content governance"] if baseline else [])
                    data["claim_pairs"] = {mode: aggregate_pairs(data["cases"], mode) for mode in pair_modes}
            else:
                data = methods[name](*call_args, args.max_hops) if name == "FRAMES" else methods[name](*call_args)
            data["seconds"] = monotonic() - tick
            data["metrics"] = aggregate(data["cases"])
            if args.mode and not args.holdout_from:
                data["gates"] = acceptance(name, data)
            report["benchmarks"][name] = data
            progress(f"{name} finished in {data['seconds']:.1f}s")
            if args.mode:
                save_report(complete=len(report["benchmarks"]) == len(datasets))
    finally:
        model.close()
    if not args.mode:
        save_report(complete=True)
    return int(args.enforce_gates and not report.get("gates_passed"))


if __name__ == "__main__":
    raise SystemExit(main())
