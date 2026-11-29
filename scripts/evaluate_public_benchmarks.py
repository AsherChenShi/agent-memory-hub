#!/usr/bin/env python3
"""Compare SQLite BM25 with and without Hub governance on public retrieval data."""

import argparse
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import copyfileobj
from statistics import mean
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import urlopen

from evaluate_live_scenarios import ROOT, load_mcp, write_note


DATASETS = {
    "longmemeval_oracle.json": (
        "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/main/longmemeval_oracle.json"
    ),
    "locomo10.json": "https://raw.githubusercontent.com/snap-research/locomo/main/data/locomo10.json",
}
CACHE = ROOT / "evals/datasets/cache"
LONGMEMEVAL = ("knowledge-update", "temporal-reasoning")
LOCOMO = {1: "single-hop", 2: "multi-hop", 3: "temporal"}
DIALOG_ID = re.compile(r"(?<![\w:])D\d+:\d+(?![\w:])")
SESSION = re.compile(r"session_\d+")
AS_OF = re.compile(
    r"\b(?:as of|through|before)\s+(\d{4}-\d{2}-\d{2}|\d{1,2} [A-Za-z]+,? \d{4})\b",
    re.I,
)
# Only slots that are assumed to have one current value per speaker. Past,
# hypothetical, negated and compound statements do not establish replacements.
SLOTS = {
    "residence": r"(?:(?:now|currently) )?(?:live|lives|am living|is living) in|(?:just )?moved to",
    "employer": r"(?:(?:now|currently) )?(?:work|works|am working|is working) (?:at|for)",
    "job-title": r"(?:my|their|his|her) (?:current |new )?job title is",
    "project-name": r"(?:my|their|his|her) (?:current |new )?project name is",
}
VALUE = r"(?P<value>[\w][\w '&-]{0,63})[.!]?"
COMPOUND = re.compile(r"\b(?:and|or|but|also|because|when|until|before|after|since|while|if|used|not)\b", re.I)


@dataclass(frozen=True)
class Document:
    id: str
    session: str
    recorded: datetime
    body: str
    speaker: str = ""


@dataclass(frozen=True)
class Question:
    category: str
    text: str
    as_of: str
    gold: frozenset
    stale: frozenset = frozenset()


def load_dataset(cache, filename, force=False):
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / filename
    if force or not target.is_file():
        partial = None
        try:
            with NamedTemporaryFile(dir=cache, suffix=".part", delete=False) as output:
                partial = Path(output.name)
                with urlopen(DATASETS[filename], timeout=60) as response:
                    copyfileobj(response, output)
            result = dataset_contents(partial, filename)
            partial.replace(target)
            return result
        finally:
            if partial is not None:
                partial.unlink(missing_ok=True)
    return dataset_contents(target, filename)


def dataset_contents(path, filename):
    raw = path.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, list) or not data:
        raise ValueError(f"{filename} must contain a nonempty JSON array")
    return data, sha256(raw).hexdigest()


def lme_date(value):
    return datetime.strptime(value, "%Y/%m/%d (%a) %H:%M")


def locomo_date(value):
    return datetime.strptime(value.upper(), "%I:%M %p ON %d %B, %Y")


def day(value):
    return value.date().isoformat()


def question_cutoff(text, recorded):
    match = AS_OF.search(text)
    cutoff = recorded.date()
    if match:
        value = match[1].replace(",", "")
        formats = ("%Y-%m-%d", "%d %B %Y", "%d %b %Y")
        for fmt in formats:
            try:
                explicit = datetime.strptime(value, fmt).date()
            except ValueError:
                continue
            if match[0].lower().startswith("before "):
                explicit -= timedelta(days=1)
            cutoff = min(cutoff, explicit)
            break
    return cutoff.isoformat()


def longmemeval_documents(row):
    documents = []
    parts = [row[key] for key in ("haystack_session_ids", "haystack_dates", "haystack_sessions")]
    if len({len(part) for part in parts}) != 1:
        raise ValueError("LongMemEval haystack fields have different lengths")
    fields = zip(*parts)
    for number, (session, date, turns) in enumerate(fields):
        recorded = lme_date(date)
        for turn_number, turn in enumerate(turns):
            documents.append(Document(
                f"s{number:03d}-t{turn_number:03d}", session, recorded,
                turn["content"], "I" if turn["role"] == "user" else "",
            ))
    return documents


def longmemeval_question(row, documents):
    # The oracle already selects evidence sessions. Within those sessions, turn
    # labels distinguish actual evidence from the rest of the supplied context.
    sessions = set(row["answer_session_ids"])
    marks = [turn.get("has_answer", False) for turns in row["haystack_sessions"] for turn in turns]
    evidence = [doc for doc, marked in zip(documents, marks)
                if marked and doc.session in sessions]
    category = row["question_type"]
    horizon = lme_date(row["question_date"])
    if category == "knowledge-update":
        latest = max((doc.recorded for doc in documents if doc.session in sessions), default=None)
        gold = frozenset(doc.id for doc in evidence if doc.recorded == latest)
        stale = frozenset(doc.id for doc in evidence if gold and doc.recorded != latest)
    else:
        gold = frozenset(doc.session for doc in evidence)
        stale = frozenset()
    return Question(category, row["question"], question_cutoff(row["question"], horizon), gold, stale)


def locomo_documents(row):
    documents, dialogs = [], {}
    section = row["conversation"]
    for session in sorted((key for key in section if SESSION.fullmatch(key)), key=lambda key: int(key[8:])):
        recorded = locomo_date(section[f"{session}_date_time"])
        prefix = f"s{int(session[8:]):03d}"
        summary = row["session_summary"][f"{session}_summary"]
        documents.append(Document(f"{prefix}-summary", session, recorded, summary))
        for turn in section[session]:
            dialogs[turn["dia_id"]] = session
        speakers = row["observation"][f"{session}_observation"]
        for number, speaker in enumerate(sorted(speakers)):
            for index, (body, _) in enumerate(speakers[speaker]):
                documents.append(Document(f"{prefix}-o{number}-{index:03d}", session, recorded, body, speaker))
    return documents, dialogs


def locomo_questions(row, dialogs, recorded):
    for qa in row["qa"]:
        category = LOCOMO.get(qa["category"])
        if category:
            evidence = {dialog for value in qa["evidence"] for dialog in DIALOG_ID.findall(value)}
            gold = frozenset(dialogs[dialog] for dialog in evidence if dialog in dialogs)
            text = qa["question"]
            yield Question(category, text, question_cutoff(text, recorded), gold)


def state_fact(doc):
    if not doc.speaker:
        return None
    for slot, verbs in SLOTS.items():
        # First-person possessives are already the subject. Named observations
        # need the dataset's speaker label to resolve the subject.
        subject = re.escape(doc.speaker) + r"\s+" if slot in ("residence", "employer") else ""
        if doc.speaker != "I" and not subject:
            continue
        match = re.fullmatch(rf"{subject}(?:{verbs})\s+{VALUE}", doc.body.strip(), re.I)
        if match and not COMPOUND.search(match["value"]):
            speaker = sha256(doc.speaker.casefold().encode()).hexdigest()[:12]
            return f"{slot}:{speaker}", match["value"].strip().casefold()
    return None


def governed_metadata(documents):
    metadata = {doc.id: {"valid_from": day(doc.recorded)} for doc in documents}
    slots = defaultdict(list)
    for doc in documents:
        fact = state_fact(doc)
        if fact:
            topic, value = fact
            metadata[doc.id]["topic_key"] = topic
            slots[topic].append((doc, value))
    for versions in slots.values():
        previous = []
        by_day = defaultdict(list)
        for doc, value in sorted(versions, key=lambda pair: (pair[0].recorded, pair[0].id)):
            by_day[doc.recorded.date()].append((doc, value))
        for date, observed in by_day.items():
            values = {value for _, value in observed}
            # Preserve peers when an observation day itself is ambiguous.
            if len(values) != 1:
                previous.extend(observed)
                continue
            successor, value = observed[-1]
            retained = []
            for old, old_value in previous:
                if old_value == value:
                    retained.append((old, old_value))
                    continue
                metadata[old.id].update(
                    status="superseded",
                    superseded_by=successor.id,
                    superseded_at=date.isoformat(),
                    valid_until=(date - timedelta(days=1)).isoformat(),
                )
                metadata[successor.id].setdefault("supersedes", []).append(old.id)
            previous = retained + observed
    return metadata


def vault_rankings(documents, queries, *, metadata=None):
    if not queries:
        return []
    with TemporaryDirectory(prefix="memory-public-benchmark-") as directory:
        mcp = load_mcp(Path(directory))
        with closing(mcp.connect_db()) as conn:
            mcp.init_db(conn)
            for doc in documents:
                write_note(mcp, "wiki/decisions", doc.id, "Conversation evidence", doc.body,
                           type="knowledge_node", **(metadata or {}).get(doc.id, {}))
                path = mcp.ROOT / "wiki/decisions" / f"{doc.id}.md"
                mcp.index_file(conn, path)
            conn.commit()
            rankings = []
            for text, cutoff in queries:
                args = {"query": text, "status": "active" if metadata is None else None, "limit": 100}
                if not mcp.safe_fts_query(text):
                    rankings.append([])
                    continue
                as_of = cutoff if metadata is not None else None
                result = mcp.search_candidates(conn, args, as_of=as_of)
                overrides, conflicts = {}, {}
                if metadata is not None:
                    overrides, conflicts = mcp.memory_conflicts.adjudicate(result["items"])
                # Keep production ordering and peer grouping. Process further pages
                # only to compute full-rank MRR for corpora larger than the CLI cap.
                remaining = result["items"]
                ranked = []
                while remaining:
                    page = mcp.finish_search({"items": remaining}, args, overrides, conflicts)["items"]
                    if not page:
                        break
                    emitted = {item["id"] for item in page}
                    ranked.extend(item["id"] for item in page)
                    remaining = [item for item in remaining if item["id"] not in emitted]
                rankings.append(ranked)
    return rankings


def score(question, ranking):
    found = next((rank for rank, ident in enumerate(ranking, 1) if ident in question.gold), None)
    metrics = {
        "hit_at_1": int(found == 1),
        "hit_at_5": int(found is not None and found <= 5),
        "mrr": 1 / found if found else 0,
    }
    if question.stale:
        metrics["stale_contamination_at_5"] = int(bool(question.stale.intersection(ranking[:5])))
    if question.category == "temporal":
        metrics["temporal_recall_at_5"] = len(question.gold.intersection(ranking[:5])) / len(question.gold)
    return metrics


def evaluate(groups):
    totals = defaultdict(lambda: {"questions": 0, "scored": 0, "stale_scored": 0,
                                  "baseline": defaultdict(list), "governed": defaultdict(list)})
    coverage = dict(documents=0, topic_tagged=0, superseded=0, scored_earlier_cutoffs=0)
    for documents, questions in groups:
        for question in questions:
            group = totals[question.category]
            group["questions"] += 1
            group["scored"] += bool(question.gold)
            group["stale_scored"] += bool(question.stale)
        scorable = [question for question in questions if question.gold]
        sessions = {doc.id: doc.session for doc in documents}
        queries = [(question.text, question.as_of) for question in scorable]
        metadata = governed_metadata(documents)
        latest = max(day(doc.recorded) for doc in documents)
        coverage["documents"] += len(documents)
        coverage["topic_tagged"] += sum("topic_key" in item for item in metadata.values())
        coverage["superseded"] += sum(item.get("status") == "superseded" for item in metadata.values())
        coverage["scored_earlier_cutoffs"] += sum(cutoff < latest for _, cutoff in queries)
        for variant, overlay in (("baseline", None), ("governed", metadata)):
            rankings = vault_rankings(documents, queries, metadata=overlay)
            for question, ranking in zip(scorable, rankings):
                if question.category != "knowledge-update":
                    ranking = list(dict.fromkeys(sessions[ident] for ident in ranking))
                series = totals[question.category][variant]
                for name, value in score(question, ranking).items():
                    series[name].append(value)
    for group in totals.values():
        for variant in ("baseline", "governed"):
            group[variant] = {key: mean(values) for key, values in group[variant].items()}
    return {"subsets": dict(totals), "governance_coverage": coverage}


def longmemeval_groups(rows):
    for row in rows:
        if row["question_type"] in LONGMEMEVAL:
            documents = longmemeval_documents(row)
            yield documents, [longmemeval_question(row, documents)]


def locomo_groups(rows):
    for row in rows:
        documents, dialogs = locomo_documents(row)
        recorded = max(doc.recorded for doc in documents)
        yield documents, list(locomo_questions(row, dialogs, recorded))


def synthetic_data():
    lme = [
        {
            "question_id": f"fixture-{number}",
            "question_type": category,
            "question": text,
            "answer": answer,
            "question_date": "2024/01/10 (Wed) 09:00",
            "haystack_dates": ["2024/01/02 (Tue) 09:00", "2024/01/08 (Mon) 09:00"],
            "haystack_session_ids": ["fixture-old", "fixture-new"],
            "haystack_sessions": [
                [{"role": "user", "content": "I live in Cedar Bay.", "has_answer": True}],
                [{"role": "user", "content": "I moved to Birch Point.", "has_answer": True}],
            ],
            "answer_session_ids": ["fixture-old", "fixture-new"],
        }
        for number, (category, text, answer) in enumerate((
            ("knowledge-update", "Where do I live now?", "Birch Point"),
            ("temporal-reasoning", "Where did I live as of 2024-01-03?", "Cedar Bay"),
        ))
    ]
    locomo = [{
        "sample_id": "fixture-dialog",
        "conversation": {
            "speaker_a": "Speaker A", "speaker_b": "Speaker B",
            "session_1_date_time": "9:00 am on 2 January, 2024",
            "session_1": [{"speaker": "Speaker A", "dia_id": "D1:1", "text": "I live in Cedar Bay."}],
            "session_2_date_time": "9:00 am on 8 January, 2024",
            "session_2": [{"speaker": "Speaker A", "dia_id": "D2:1", "text": "I moved to Birch Point."}],
        },
        "session_summary": {
            "session_1_summary": "The speakers discussed directions to a harbor.",
            "session_2_summary": "The speakers discussed a relocation.",
        },
        "observation": {
            "session_1_observation": {"Speaker A": [["Speaker A lives in Cedar Bay.", "D1:1"]]},
            "session_2_observation": {"Speaker A": [["Speaker A moved to Birch Point.", "D2:1"]]},
        },
        "qa": [
            {"category": 1, "question": "Who moved to Birch Point?", "answer": "Speaker A", "evidence": ["D2:1"]},
            {"category": 2, "question": "Which locations came up?", "answer": "Cedar Bay and Birch Point",
             "evidence": ["D1:1", "D2:1"]},
            {"category": 3, "question": "Where did Speaker A live as of 2024-01-03?", "answer": "Cedar Bay",
             "evidence": ["D1:1"]},
        ],
    }]
    lme[1]["answer_session_ids"] = ["fixture-old"]
    lme[1]["haystack_sessions"][1][0]["has_answer"] = False
    return lme, locomo


def run_benchmark(cache=CACHE, *, download=False, force=False):
    result = {"mode": "public" if download else "synthetic", "sha256": {}}
    if download:
        (lme, lme_sha), (locomo, locomo_sha) = [load_dataset(cache, name, force) for name in DATASETS]
        result["sha256"] = dict(zip(DATASETS, (lme_sha, locomo_sha)))
    else:
        lme, locomo = synthetic_data()
    result["longmemeval"] = {"rows": len(lme), **evaluate(longmemeval_groups(lme))}
    result["locomo"] = {"conversations": len(locomo), "qa_rows": sum(len(row["qa"]) for row in locomo),
                        **evaluate(locomo_groups(locomo))}
    return result


def render_markdown(result):
    lines = [f"Mode: {result['mode']}", ""]
    labels = {
        "hit_at_1": "Hit@1", "hit_at_5": "Hit@5", "mrr": "MRR",
        "stale_contamination_at_5": "Stale-Fact Contamination Rate@5",
        "temporal_recall_at_5": "Temporal Recall@5",
    }
    for dataset, title in (("longmemeval", "LongMemEval-Cleaned Oracle"), ("locomo", "LoCoMo")):
        lines.extend((f"### {title}", "", "| Subset | Metric | N | Baseline | Governed Hub |",
                      "|---|---|---:|---:|---:|"))
        categories = LONGMEMEVAL if dataset == "longmemeval" else LOCOMO.values()
        for category in categories:
            group = result[dataset]["subsets"].get(category)
            if not group:
                continue
            for metric, baseline in group["baseline"].items():
                label = labels[metric]
                count = group["scored"]
                if metric == "stale_contamination_at_5":
                    count = group["stale_scored"]
                if category == "knowledge-update" and metric in ("hit_at_1", "hit_at_5"):
                    label = "Latest-Fact " + label
                if category == "temporal-reasoning" and metric == "hit_at_5":
                    label = "Temporal Hit@5"
                governed = group["governed"][metric]
                lines.append(f"| {category} | {label} | {count} | {baseline:.6f} | {governed:.6f} |")
        lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true", help="Use the two real public datasets")
    parser.add_argument("--cache-dir", type=Path, default=CACHE)
    parser.add_argument("--force-download", action="store_true", help="Replace existing cached datasets")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="Print full-precision JSON")
    output.add_argument("--markdown", action="store_true", help="Print Markdown tables (default)")
    args = parser.parse_args(argv)
    if args.force_download and not args.download:
        parser.error("--force-download requires --download")
    result = run_benchmark(args.cache_dir, download=args.download, force=args.force_download)
    print(json.dumps(result, indent=2) if args.json else render_markdown(result).rstrip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
