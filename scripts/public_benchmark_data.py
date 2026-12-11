"""Pinned public data, deterministic samples, and source text for retrieval benchmarks."""
import ast
import csv
import io
import json
import random
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache/public_benchmarks"
HF_DATASETS = "https://huggingface.co/datasets"
GITHUB_RAW = "https://raw.githubusercontent.com"
MULTIHOP = f"{HF_DATASETS}/yixuantt/MultiHopRAG/resolve/" "71ac0d0bd1f951d2d6b70311f7d2ae404e1ffa82"
NOLIMA = f"{HF_DATASETS}/amodaresi/NoLiMa/resolve/" "378115b1f136b6ba78f90f78682bc55f70ec3ddd"
RAMDOCS = f"{GITHUB_RAW}/HanNight/RAMDocs/" "d44454c9ebb0bf513d8236a03decc9fb58704cad"
FRAMES = f"{HF_DATASETS}/google/frames-benchmark/resolve/" "58d9fb6330f3ab1316d1eca12e5e8ef23dcc22ef"
FRAMES_ARTICLES = (f"{HF_DATASETS}/khoaguin/frames-wikipedia-2024-09-19/resolve/"
                   "6ada7fb7acfe0f1125b17337d1783b1f51ffd975")
NOLIMA_TOKENS = 32000
FRAMES_POOL = 280


@dataclass(frozen=True)
class Source:
    id: str
    title: str
    text: str
    aliases: tuple = ()


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        partial = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)


def fetch(url, timeout=25):
    request = Request(url, headers={"User-Agent": "AgentMemoryResearch/1.0 (public benchmark replication)"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=timeout) as response:
                return response.read()
        except (URLError, TimeoutError) as exc:
            if attempt == 2 or (isinstance(exc, HTTPError) and exc.code in {400, 403, 404}):
                raise
            time.sleep(2 ** attempt)


class Downloads:
    def __init__(self, path=CACHE, offline=False, *, excluded=None):
        self.path = path
        self.offline = offline
        self.manifest = {}
        self.excluded = excluded or {}

    def eligible(self, benchmark, rows, key):
        blocked = self.excluded.get(benchmark, ())
        return [row for row in rows if key(row) not in blocked] if blocked else rows

    def data(self, filename, url):
        target = self.path / filename
        if not target.is_file():
            if self.offline:
                raise FileNotFoundError(target)
            atomic_write(target, fetch(url))
        raw = target.read_bytes()
        self.manifest[filename] = {"url": url, "sha256": sha256(raw).hexdigest(), "bytes": len(raw)}
        return raw.decode("utf-8")


def stratified(rows, strata, limit, seed):
    """Seeded round-robin over nonempty strata, with no replacement."""
    rng = random.Random(seed)
    groups = defaultdict(list)
    for row in rows:
        groups[strata(row)].append(row)
    keys = sorted(groups)
    rng.shuffle(keys)
    queues = []
    for key in keys:
        rng.shuffle(groups[key])
        queues.append(deque(groups[key]))
    result = []
    while queues and (limit == 0 or len(result) < limit):
        queue = queues.pop(0)
        result.append(queue.popleft())
        if queue:
            queues.append(queue)
    return result


def compact(text):
    # Matches the official retrieval evaluator's literal criterion.
    return text.replace(" ", "").replace("\n", "")


def multihop_data(downloads, limit, seed):
    articles = json.loads(downloads.data("multihop-corpus.json", f"{MULTIHOP}/corpus.json"))
    rows = json.loads(downloads.data("multihop-questions.json", f"{MULTIHOP}/MultiHopRAG.json"))
    sources = {row["url"]: Source(row["url"], row["title"], row["body"]) for row in articles}
    eligible = [(str(i), row) for i, row in enumerate(rows) if row["question_type"] != "null_query"]
    missing = sorted({e["url"] for _, row in eligible for e in row["evidence_list"]} - sources.keys())
    if missing:
        raise ValueError(f"MultiHop-RAG has {len(missing)} unmapped source URLs")
    sample = downloads.eligible("MultiHop-RAG", eligible, lambda row: row[0])
    return sources, stratified(sample, lambda item: item[1]["question_type"], limit, seed), len(rows)


def instantiate(template, character, args):
    values = {"CHAR": character, **{str(i): value for i, value in enumerate(args, 1)}}
    return re.sub(r"\{([^{}]+)\}", lambda match: str(values[match[1]]), template)


def nolima_data(downloads, limit, seed):
    needles = json.loads(downloads.data("nolima-needles.json", f"{NOLIMA}/needlesets/needle_set.json"))
    rows = []
    # Evaluate both directions when provided by the original needle set.
    for entry in needles:
        for test_id, test in sorted(entry["tests"].items()):
            for hop, question in sorted(entry["questions"].items()):
                ident = f"{entry['id']}/{test_id}/{hop}"
                rng = random.Random(f"{seed}/{ident}")
                character = rng.choice(entry["character_set"])
                args = test["input_args"]
                rows.append({
                    "id": ident, "type": entry["reasoning_type"], "hop": hop,
                    "book": rng.randint(1, 5), "depth": rng.choice((0, 20, 40, 60, 80, 100)),
                    "question": instantiate(question, character, args),
                    "needle": instantiate(entry["needle"], character, args),
                    "character": character,
                })
    eligible = downloads.eligible("NoLiMa-32K", rows, lambda row: row["id"])
    sample = stratified(eligible, lambda row: (row["hop"], row["type"], row["depth"] // 40), limit, seed)
    books = {i: downloads.data(f"nolima-book-{i}.txt", f"{NOLIMA}/haystack/rand_shuffle/rand_book_{i}.txt")
             for i in sorted({row["book"] for row in sample})}
    return books, sample, len(rows)


def ramdocs_data(downloads, limit, seed):
    raw = downloads.data("ramdocs.jsonl", f"{RAMDOCS}/RAMDocs_test.jsonl")
    rows = [(str(i), json.loads(line)) for i, line in enumerate(raw.splitlines()) if line.strip()]

    def stratify(item):
        row = item[1]
        return len(row["disambig_entity"]), any(doc["type"] == "misinfo" for doc in row["documents"])

    return stratified(downloads.eligible("RAMDocs", rows, lambda row: row[0]), stratify, limit, seed), len(rows)


def wiki_title(url):
    parts = urlsplit(url.strip())
    if parts.hostname not in {"en.wikipedia.org", "en.m.wikipedia.org"}:
        return ""
    query = parse_qs(parts.query)
    if parts.path.startswith("/wiki/"):
        title = unquote(parts.path.removeprefix("/wiki/"))
    elif parts.path == "/w/index.php":
        title = (query.get("search") or query.get("title") or [""])[0]
    else:
        return ""
    return " ".join(title.replace("_", " ").split())


def frames_rows(downloads, limit, seed):
    rows = list(csv.DictReader(io.StringIO(downloads.data("frames.tsv", f"{FRAMES}/test.tsv")), delimiter="\t"))
    parsed = []
    for row in rows:
        links = ast.literal_eval(row["wiki_links"])
        titles = tuple(dict.fromkeys(map(wiki_title, links)))
        parsed.append((row.get("") or str(len(parsed)), row["Prompt"], titles, row["reasoning_types"]))
    eligible = [row for row in parsed if "" not in row[2] and 2 <= len(row[2]) <= 15]
    # Balance hop-count and reasoning-type strata to make both hop bins measurable.
    held = downloads.eligible("FRAMES", eligible, lambda row: row[0])
    sample = stratified(held, lambda row: (len(row[2]) >= 3, row[3].split(" | ")[0]), limit, seed)
    return sample, eligible, len(rows)


def frames_data(downloads, limit, seed):
    sample, eligible, population = frames_rows(downloads, limit, seed)
    raw = downloads.data("frames-wikipedia-questions.jsonl", f"{FRAMES_ARTICLES}/questions.jsonl")
    crosswalk = {str(row["index"]): row for row in map(json.loads, raw.splitlines())}
    raw = downloads.data("frames-wikipedia-articles.jsonl", f"{FRAMES_ARTICLES}/articles.jsonl")
    articles = {row["key"]: row for row in map(json.loads, raw.splitlines()) if row["text"].strip()}
    sources, revisions, rows = {}, {}, []

    def gold_for(ident, question):
        entry = crosswalk[ident]
        if sha256(question.encode()).hexdigest() != entry["prompt_sha256"]:
            raise ValueError(f"FRAMES snapshot prompt mismatch on row {ident}")
        return entry

    def include(key):
        if key in sources or key not in articles:
            return
        row = articles[key]
        aliases = tuple(dict.fromkeys(filter(None, map(wiki_title, row["links"]))))
        sources[key] = Source(key, row["title"], row["text"], aliases)
        revisions[key] = {"id": row["page_id"], "revision": row["revision_id"], "title": row["title"],
                          "links": row["links"], "url": f"https://{row['wiki']}/?oldid={row['revision_id']}",
                          "text_sha256": sha256(row["text"].encode()).hexdigest()}

    for ident, question, _, reasoning in sample:
        entry = gold_for(ident, question)
        for key in entry["articles"]:
            include(key)
        gold = set(entry["articles"])
        missing = {key for key in gold if key not in sources}
        missing.update(f"missing:{entry['wiki']}/{entry['title']}" for entry in entry["missing_articles"])
        rows.append((ident, question, gold | missing, reasoning, sorted(missing)))
    sample_article_count = len(sources)
    # Add other questions' pages to the same corpus, irrespective of the query.
    for ident, question, _, _ in stratified(eligible, lambda row: len(row[2]) >= 3, 0, seed + 1):
        if len(sources) >= FRAMES_POOL:
            break
        for key in gold_for(ident, question)["articles"]:
            include(key)
            if len(sources) >= FRAMES_POOL:
                break
    if len(sources) < FRAMES_POOL:
        raise RuntimeError(f"FRAMES corpus has {len(sources)} pages, needs at least {FRAMES_POOL}")
    return sources, rows, {"population": population, "eligible": len(eligible), "pages": revisions,
                           "additional_distractor_pages": len(sources) - sample_article_count}
