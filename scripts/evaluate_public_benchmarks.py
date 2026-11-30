#!/usr/bin/env python3
"""Compare SQLite BM25 with and without Hub governance on public retrieval data."""

import argparse
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import copyfileobj
from statistics import mean
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import urlopen

from evaluate_live_scenarios import ROOT, load_mcp, write_note
import memory_conflicts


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
SENTENCE_BOUNDARY = re.compile(r"(?<=[!?;])\s*|(?<=\.)\s+|\n+")
TRANSITION = re.compile(r"(?:\b(?:and|but|so)\s+)?\b(?:by the way|actually),\s*|\s+[-–—]\s+", re.I)
COORDINATION = re.compile(
    r"(?:,?\s+(?:and|but|so)\s+|,\s+)(?=(?:I\b|[Mm]y\b|[A-Z][a-z]+\s+(?:is|lives|works|moved|has)\b))",
)
HYPOTHETICAL = re.compile(r"^\s*(?:(?:and|but|so),?\s+)?(?:if|unless|suppose|imagine|what if)\b", re.I)
NONFACT = re.compile(
    r"\b(?:if|unless|used to|back when|at the time|no longer|not|never|"
    r"hop(?:e|ing) to|wish(?:ed)?|want(?:ed)? to|plan(?:ning)? to|going to|"
    r"think(?:ing)? (?:of|about)|consider(?:ing)?|might|maybe|would|could)\b|n't\b",
    re.I,
)
RELATIONS = {"mother": "mom", "father": "dad", "mom": "mom", "dad": "dad",
             "husband": "husband", "wife": "wife", "partner": "partner",
             "brother": "brother", "sister": "sister", "son": "son", "daughter": "daughter",
             "grandmother": "grandmother", "grandfather": "grandfather"}
RELATION = re.compile(rf"(?i:my ({'|'.join((*RELATIONS, 'friend', 'colleague', 'coworker', 'neighbor', 'neighbour'))})\b)"
                      r"(?: ([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)*))?(?:'s)?\s+")
NAMED_PERSON = re.compile(r"([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)*)(?:'s)?\s+")
MODIFIERS = re.compile(r"\b(?:actually|also|currently|now|recently|just|already|finally)\s+", re.I)
VALUE_TAIL = re.compile(
    r",\s+(?:which|where|with|and|but|so|since)\b|\s+(?:because|but|although|"
    r"since|while|which|for the past|as of|these days|last (?:week|month|year|weekend)|"
    r"this (?:week|month|year|weekend)|\d+ (?:days?|weeks?|months?|years?) ago)\b",
    re.I,
)
NUMBER_WORDS = dict(zip(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split(), range(21),
))
NUMBER = rf"(?:[0-9]+(?:,[0-9]{{3}})*|{'|'.join(NUMBER_WORDS)})"
NUMBER_WORDS.update(once=1, twice=2)
MONEY = r"\$\s*(?P<value>(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?)(?![.,][0-9])\b"
DURATION = (r"(?:\d{1,3}:\d{2}(?::\d{2})?|"
            r"(?:\d+(?:\.\d+)?\s*(?:hours?|hrs?|minutes?|mins?|seconds?|secs?)"
            r"(?:\s+and\s+|\s+)?){1,3})")
EVENT = r"(?:\d+(?:\.\d+)?\s*(?:k(?:m)?|miles?)\b|half[- ]marathon\b|marathon\b)"
COUNT_END = r"(?=\s+(?:right now|so far|to date|in total|recently|since|last (?:week|month|year))\b|[,!;.]|$)"
COUNT_CONTEXT = re.compile(
    r"\b(?:tried|visited|recommend|suggest)\s+(?:any |some )?(?:good |new |different )?"
    r"(?P<category>[\w '-]{1,48}?)(?=\s+(?:in|near|around|lately|recently)\b|[?.!,;]|$)", re.I,
)
READING_CONTEXT = re.compile(
    r'\b(?:am|is|have been|has been|finished) reading\s+(?:about\s+[^"]*?\s+in\s+)?"([^"]{1,80})"', re.I,
)
READING_PAGE = re.compile(r"(?:am|is) (?:on|at) page\s+([0-9]+)\b", re.I)
ADOPTION = r"(?:(?:am|is|(?:have|has) been|been|started) )?(?:using|switched to|adopted|uses?)\s+"

# These patterns run on the predicate after subject resolution. Qualifiers
# keep unrelated activities, counts, events and tool purposes in separate slots.
STATE_RULES = tuple((slot, re.compile(pattern, re.I), normalizer) for slot, pattern, normalizer in (
    ("residence", r"(?:lives? in|(?:(?:have|has) been|am|is) living in|(?:have |has )?(?:moved|relocated)"
                  r" (?:back )?to)\s+(?P<value>.+)", "text"),
    ("employer", r"(?:works?|(?:am|is|been) working|(?:have |has )?started working) (?:at|for)"
                 r"\s+(?P<value>.+)", "text"),
    ("job-title", r"(?:(?:current |new )?(?:job title|role) is(?: as)?|(?:was |got |been |have been |has been )?"
                  r"promoted to|(?:am|is) working as|works? as)\s+(?P<value>.+)", "text"),
    ("project-name", r"(?:current |active |new )?project(?: name)? is\s+(?P<value>.+)", "text"),
    ("project-name", r"(?:am|is) working on (?:my |the )?(?:current |main )?project"
                     r"(?: called| named)?[ :,]+\s*(?P<value>.+)", "text"),
    ("favorite", r"(?:favorite|favourite)\s+(?P<qualifier>[\w -]{1,40}?)\s+is\s+(?P<value>.+)", "text"),
    ("frequency", rf"(?:(?:(?:have|has) been|am|is|been) )?(?:do|doing|practi[cs](?:e|ing)|"
                  rf"play(?:ing)?|tak(?:e|ing)|attend(?:ing)?)\s+(?P<qualifier>[\w '-]{{1,40}}?)"
                  rf"(?:,\s+which is)?\s+(?P<value>{NUMBER}|once|twice)"
                  r"(?: times?)? (?:a|per|each) week\b", "count"),
    ("cumulative-count", rf"(?:(?:have|has) )?(?P<verb>tried|visited|added)\s+(?:out\s+)?(?P<value>{NUMBER})"
                         rf"\s+(?:different |new )?(?P<qualifier>[\w '-]{{1,48}}?){COUNT_END}", "count"),
    ("current-count", rf"(?:have(?: got)?|has(?: got)?|owns?|reached|(?:am|is) at)\s+"
                      rf"(?:a total of\s+)?(?P<value>{NUMBER})\s+(?P<qualifier>[\w '-]{{1,48}}?){COUNT_END}", "count"),
    ("team-size", rf"(?:lead|leads|manage|manages) a team of\s+(?P<value>{NUMBER})"
                  r"\s+(?P<qualifier>[\w -]{1,40}?)(?=\s+(?:in|as|at)\b|[,.!;]|$)", "count"),
    ("loan-preapproval", rf"(?:(?:have|has) )?(?:am |is |was |got |been |(?:have |has )been )?"
                         rf"pre[- ]?approved\s+(?:for\s+)?(?:(?:a |an |the )?"
                         r"(?:(?P<qualifier>auto|car|personal|student) )?(?:mortgage|loan)"
                         rf"\s*(?:of |for |up to |at )?)?{MONEY}", "money"),
    ("budget", rf"(?:current )?(?:(?P<qualifier>[\w -]{{1,30}}) )?budget "
               rf"(?:is|was set at|of)\s+{MONEY}", "money"),
    ("adopted-tool", ADOPTION + r"(?:an? |the |this )?(?:new |same )?"
                     r"(?P<qualifier>[\w -]{0,35}?\b(?:app|tool|method|software))"
                     r"(?:\s+called\s+|,\s+)(?P<value>[\w][\w '&-]*?)"
                     r"(?=,|\s+(?:to|for|on)\s|$)", "text"),
    ("adopted-tool", ADOPTION + r"(?P<value>[\w][\w '&-]{0,40}?)"
                     r"\s+as (?:my |our |the |an? )?(?P<qualifier>[\w -]{0,35}?"
                     r"\b(?:app|tool|method|software))\b", "text"),
    ("adopted-tool", ADOPTION + r"(?P<value>[\w][\w '&-]{0,40}?)"
                     r"\s+for (?P<qualifier>[\w -]{1,35}?)(?=\s+(?:now|these days)\b|[,;.!]|$)", "text"),
))
PERFORMANCE = re.compile(
    r"\b(?P<kind>personal (?:best|record)|(?:target|goal) time)\b"
    r"(?P<detail>[^;!?]{0,100})", re.I,
)
MUTATION_CUE = re.compile(
    r"\b(?:no longer|instead of|switched (?:to|from)|replaced|changed (?:(?:it|them|one) )?(?:to|from)|"
    r"updated (?:to|from)|moved (?:to|from)|relocated|increased (?:to|from)|"
    r"decreased (?:to|from)|(?:now|currently) (?:have|use|take|pay|own|live|work|do|[a-z]+ing))\b", re.I,
)
IMPLICIT_MUTATION_CUE = re.compile(
    r"\b(?:now|recently|actually|lately|just|finally|already|ended up|decided to|started|finished|"
    r"bought|got|switched|changed|moved)\b", re.I,
)
SCALAR = re.compile(rf"(?<!\w)(?:\d+(?:[,:.]\d+)*|{'|'.join(NUMBER_WORDS)})(?!\w)", re.I)
TURN_ID = re.compile(r"s\d+-t\d+")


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


def locomo_documents(row, *, include_dialogs=False):
    documents, dialogs = [], {}
    section = row["conversation"]
    for session in sorted((key for key in section if SESSION.fullmatch(key)), key=lambda key: int(key[8:])):
        recorded = locomo_date(section[f"{session}_date_time"])
        prefix = f"s{int(session[8:]):03d}"
        summary = row["session_summary"][f"{session}_summary"]
        documents.append(Document(f"{prefix}-summary", session, recorded, summary))
        for index, turn in enumerate(section[session]):
            dialogs[turn["dia_id"]] = session
            if include_dialogs:
                speaker = turn["speaker"]
                documents.append(Document(
                    f"{prefix}-d-{index:03d}", session, recorded, f"{speaker}: {turn['text']}", speaker,
                ))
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


def state_subject(clause, speaker):
    clause = re.sub(r"^(?:(?:and|but|so|yes|oh|well|anyway)[, ]+\s*)+", "", clause, flags=re.I)
    clause = re.sub(r"^speaking of [\w '-]+,\s*", "", clause, flags=re.I)
    clause = re.sub(r"\bI'm\b", "I am", clause, flags=re.I)
    clause = re.sub(r"\bI've\b", "I have", clause, flags=re.I)
    clause = re.sub(r"^I am (?:happy|excited|pleased) to (?:say|report) that\s+", "", clause, flags=re.I)
    if match := RELATION.match(clause):
        relation, name = match.groups()
        if name or relation.casefold() in RELATIONS:
            owner = "name:" + name.casefold() if name else "relation:" + RELATIONS[relation.casefold()]
            return owner, clause[match.end():]
        return None, ""
    if match := re.match(rf"(?:I|my|{re.escape(speaker)})(?:'s)?\s+", clause, re.I):
        return "self", clause[match.end():]
    if (match := NAMED_PERSON.match(clause)) and match[1].casefold() not in {
        "he", "she", "they", "we", "it", "you", "who", "what", "where", "when", "how",
    }:
        return "name:" + match[1].casefold(), clause[match.end():]
    return None, ""


def text_value(value):
    value = VALUE_TAIL.split(value, maxsplit=1)[0].strip(" \"'.,!-")
    value = re.sub(r"^(?:the|an?)\s+", "", value, flags=re.I)
    value = re.sub(r"\s+(?:right now|again|now|today|yesterday)$", "", value, flags=re.I)
    # A list of alternatives or an unnamed replacement is not a single value.
    if not 0 < len(value) <= 80 or re.search(
        r"\bor\b|^(?:same|another|something|somewhere|it|them|this|that)\b", value, re.I,
    ):
        return ""
    return " ".join(value.casefold().split())


def count_category(value):
    if not re.fullmatch(r"(?:[\w'-]+ ){0,4}[\w'-]+", value) or re.search(
        r"\b(?:and|or|at|on|in|with|for|to|before|after|left|until|days?|weeks?|months?|years?)\b", value,
    ):
        return ""
    if value in {"one", "ones", "them", "another", "of them"}:
        return ""
    # Handle common singular/plural variants without a lexical dependency.
    return re.sub(r"(?<![sxu])s$", "", value)


def duration_seconds(value):
    if ":" in value:
        seconds = 0
        for unit in value.split(":"):
            seconds = seconds * 60 + int(unit)
        return str(seconds)
    units = re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", value, re.I)
    total = sum(Decimal(amount) * {"h": 3600, "m": 60, "s": 1}[unit.lower()] for amount, unit in units)
    return format(total.normalize(), "f")


def predicate_facts(predicate, count_context="", reading_title=""):
    predicate = MODIFIERS.sub("", predicate)
    if nested := re.search(r"\b(?:where|that) I ((?:lead|manage) a team of\b.*)", predicate, re.I):
        predicate = nested[1]
    for slot, pattern, normalizer in STATE_RULES:
        match = pattern.match(predicate)
        if not match:
            continue
        fields = match.groupdict()
        value = fields["value"]
        qualifier = text_value(fields.get("qualifier") or "")
        if normalizer == "count":
            number = value.replace(",", "")
            value = str(int(number)) if number.isdecimal() else str(NUMBER_WORDS[number.casefold()])
            if slot in ("current-count", "cumulative-count", "team-size"):
                if slot == "cumulative-count" and qualifier in {"one", "ones", "them", "of them"}:
                    qualifier = count_context
                qualifier = count_category(qualifier)
                if not qualifier:
                    continue
                if slot == "cumulative-count":
                    qualifier = fields["verb"].casefold() + ":" + qualifier
        elif normalizer == "money":
            value = format(Decimal(value.replace(",", "")).normalize(), "f")
        else:
            value = text_value(value)
        if value:
            yield slot, qualifier, value
    if reading_title and (page := READING_PAGE.match(predicate)):
        yield "reading-page", reading_title, str(int(page[1]))
    if match := PERFORMANCE.search(predicate):
        # Prefer the nearby event, including when the event precedes the time.
        event = re.search(EVENT, match["detail"], re.I)
        if not event:
            event = next(reversed(list(re.finditer(EVENT, predicate[:match.start()], re.I))), None)
        time = re.search(DURATION, match["detail"], re.I)
        if event and time:
            qualifier = re.sub(r"[\s-]+", "", event[0].casefold())
            qualifier = re.sub(r"km$", "k", qualifier)
            kind = "personal-best" if match["kind"].lower().startswith("personal") else "target-time"
            yield kind, qualifier, duration_seconds(time[0])


def state_facts(doc):
    """Extract state from one attributed document with no access to scoring data."""
    if not doc.speaker:
        return frozenset()
    facts = set()
    count_context = reading_title = ""
    for sentence in SENTENCE_BOUNDARY.split(doc.body.replace("’", "'")):
        if sentence.rstrip().endswith("?"):
            # A nearby explicit category can resolve "ones" in an assertion.
            # The question itself never emits a fact.
            if match := COUNT_CONTEXT.search(sentence):
                count_context = match["category"].casefold()
            continue
        for part in TRANSITION.split(sentence):
            if HYPOTHETICAL.match(part):
                continue
            for clause in COORDINATION.split(part):
                clause = clause.strip(" ,.!;\t")
                if NONFACT.search(clause):
                    continue
                owner, predicate = state_subject(clause, doc.speaker)
                if owner is None:
                    continue
                if owner == "self" and (match := READING_CONTEXT.search(predicate)):
                    reading_title = text_value(match[1])
                for slot, qualifier, value in predicate_facts(
                    predicate, count_context if owner == "self" else "", reading_title if owner == "self" else "",
                ):
                    identity = "\0".join((doc.speaker.casefold(), owner, qualifier))
                    topic = f"{slot}:{sha256(identity.encode()).hexdigest()[:16]}"
                    facts.add((topic, value))
    return frozenset(facts)


def has_turn_stream(documents):
    return any(TURN_ID.fullmatch(doc.id) for doc in documents)


def session_context_summary(documents, *, include_topics=True):
    """Build a source-only search summary from the local conversational context."""
    if not has_turn_stream(documents):
        return {}
    sessions = defaultdict(list)
    for doc in documents:
        sessions[doc.session].append(doc)
    summaries = {}
    for turns in sessions.values():
        turns.sort(key=lambda doc: (doc.recorded, doc.id))
        speaker_topics = defaultdict(dict)
        for doc in turns:
            if doc.speaker:
                speaker_topics[doc.speaker].update(dict.fromkeys(memory_conflicts.content_words(doc.body)))
        for pos, doc in enumerate(turns):
            neighbors = []
            if pos >= 1:
                neighbors.append(turns[pos - 1].body)
            if pos >= 2 and turns[pos - 2].speaker == doc.speaker:
                neighbors.append(turns[pos - 2].body)
            if doc.speaker == "I" and pos + 1 < len(turns) and not turns[pos + 1].speaker:
                neighbors.append(turns[pos + 1].body[:160])
            words = list(dict.fromkeys(memory_conflicts.content_words(" ".join(neighbors))))[:24]
            if include_topics:
                topics = list(speaker_topics.get(doc.speaker, ()))[:32]
                stems = (memory_conflicts.stem_lite(word) for word in (*words, *topics))
                words = dict.fromkeys((*words, *topics, *stems))
            summaries[doc.id] = " ".join(words)
    return summaries


def scalar_values(text):
    return {str(NUMBER_WORDS.get(value, value.replace(",", "")))
            for value in (match[0].casefold() for match in SCALAR.finditer(text))}


def consolidate_session_mutations(documents, metadata):
    speaker_docs = [doc for doc in documents if doc.speaker == "I"]
    if len({doc.session for doc in speaker_docs}) < 2:
        return
    summaries = session_context_summary(documents)
    speaker_docs.sort(key=lambda doc: (doc.recorded, doc.id))
    assertions = [" ".join(memory_conflicts.assertion_sentences(doc.body)) for doc in speaker_docs]
    bodies = [memory_conflicts.content_stems(text) for text in assertions]
    full = [body | memory_conflicts.content_stems(summaries.get(doc.id, ""))
            for doc, body in zip(speaker_docs, bodies)]
    idf = memory_conflicts.corpus_idf(full)
    scalars = [scalar_values(text) for text in assertions]
    cues = [bool(MUTATION_CUE.search(text)) for text in assertions]
    implicit = [bool(IMPLICIT_MUTATION_CUE.search(text)) for text in assertions]
    concrete = [memory_conflicts.informative_assertion([text]) for text in assertions]

    def weight(stems):
        return sum(idf[stem] for stem in sorted(stems))

    body_weights = [weight(stems) for stems in bodies]
    full_weights = [weight(stems) for stems in full]
    for idx, old in enumerate(speaker_docs):
        entry = metadata[old.id]
        if not assertions[idx] or entry.get("status") == "superseded" or "topic_keys" in entry:
            continue
        best, successor = 0.0, None
        for later in range(idx + 1, len(speaker_docs)):
            new = speaker_docs[later]
            if not assertions[later] or new.recorded.date() <= old.recorded.date() or new.session == old.session:
                continue
            shared_full = full[idx] & full[later]
            shared_body = bodies[idx] & bodies[later]
            shared_weight = weight(shared_full)
            mutation = (cues[later] and len(shared_full) >= 2
                        and shared_weight >= 0.22 * min(full_weights[idx], full_weights[later]))
            scalar_changed = (scalars[idx] and scalars[later] and scalars[idx] != scalars[later])
            scalar_match = (scalar_changed and len(shared_body) >= 2
                            and weight(shared_body) >= 0.28 * min(body_weights[idx], body_weights[later]))
            implicit_match = (implicit[later] and concrete[idx] and concrete[later] and len(shared_full) >= 3
                              and shared_weight >= 0.28 * min(full_weights[idx], full_weights[later]))
            if (mutation or scalar_match or implicit_match) and shared_weight > best:
                best, successor = shared_weight, new
        if successor is not None:
            record_supersession(metadata, old.id, successor.id, successor.recorded.date())


def record_supersession(metadata, ident, successor, date):
    metadata[ident].update(
        status="superseded",
        superseded_by=successor,
        superseded_at=date.isoformat(),
        valid_until=(date - timedelta(days=1)).isoformat(),
    )
    metadata[successor]["approved_at"] = date.isoformat()
    metadata[successor].setdefault("supersedes", []).append(ident)


def governed_metadata(documents):
    metadata = {doc.id: {"valid_from": day(doc.recorded)} for doc in documents}
    slots = defaultdict(list)
    document_facts = {}
    for doc in documents:
        facts = state_facts(doc)
        if not facts:
            continue
        document_facts[doc.id] = facts
        topics = sorted({topic for topic, _ in facts})
        if len(topics) == 1:
            metadata[doc.id]["topic_key"] = topics[0]
        else:
            metadata[doc.id]["topic_keys"] = topics
        for topic, value in sorted(facts):
            slots[topic].append((doc, value))
    replacements = defaultdict(dict)
    for topic, versions in slots.items():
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
            value = next(iter(values))
            retained = []
            for old, old_value in previous:
                successor = next((doc for doc, _ in reversed(observed) if doc.session != old.session), None)
                if old_value == value or successor is None:
                    retained.append((old, old_value))
                    continue
                replacements[old.id][topic, old_value] = (date, successor.id)
            previous = retained + observed
    # A turn stays retrievable while any of its recognized states is current.
    for ident, retired in replacements.items():
        if retired.keys() != document_facts[ident]:
            continue
        date, successor = max(retired.values())
        record_supersession(metadata, ident, successor, date)
    consolidate_session_mutations(documents, metadata)
    return metadata


def locomo_representation(ident):
    if ident.endswith("-summary"):
        return "summary"
    return "dialogue" if "-d-" in ident else "observation"


def rank_sessions(items, text, passage_stems, idf, cutoff):
    """Combine the best passage, cross-representation support and additional facets."""
    sequence = [memory_conflicts.stem_lite(word) for word in memory_conflicts.content_words(text)]
    query = set(sequence)
    query_pairs = memory_conflicts.stem_pairs(sequence)

    def weight(stems):
        return sum(idf.get(stem, 1.0) for stem in sorted(stems))

    query_weight = weight(query) or 1.0
    max_bm = max((-(item.get("_bm25_score") or 0.0) for item in items), default=0.0) or 1.0
    window = memory_conflicts.calendar_window(text, cutoff)
    sessions = defaultdict(list)
    for item in items:
        ident = item["id"]
        stems, pairs = passage_stems[ident]
        facets = query & stems
        coverage = weight(facets) / query_weight
        ordered = len(query_pairs & pairs) / max(1, len(query_pairs))
        bm = -(item.get("_bm25_score") or 0.0) / max_bm
        strength = 0.51 * bm + 0.42 * coverage + 0.07 * ordered
        sessions[item["session_id"]].append((strength, ident, facets, item["valid_from"]))

    def session_score(passages):
        passages.sort(key=lambda passage: (-passage[0], passage[1]))
        peak, representative, facets, observed = passages[0]
        best_by_representation = {}
        for strength, ident, _, _ in passages:
            best_by_representation.setdefault(locomo_representation(ident), strength)
        corroboration = max((strength for kind, strength in best_by_representation.items()
                             if kind != locomo_representation(representative)), default=0.0)
        other_facets = set().union(*(passage[2] for passage in passages[:5])) - facets
        score = peak + 0.15 * corroboration + 0.17 * weight(other_facets) / query_weight
        return score + memory_conflicts.calendar_bonus(observed, window), representative

    return [ident for _, ident in sorted(map(session_score, sessions.values()),
                                         key=lambda result: (-result[0], result[1]))]


def vault_rankings(documents, queries, *, metadata=None, aggregate_sessions=False):
    if not documents or not queries:
        return [[] for _ in queries]
    latest_doc_day = max(day(doc.recorded) for doc in documents)
    turn_stream = metadata is not None and has_turn_stream(documents)
    summaries = session_context_summary(documents) if turn_stream else {}
    lexical_context = session_context_summary(documents, include_topics=False) if turn_stream else {}
    passage_stems = {}
    cutoff_idf = {}
    if aggregate_sessions:
        for doc in documents:
            stems = [memory_conflicts.stem_lite(word) for word in memory_conflicts.content_words(doc.body)]
            passage_stems[doc.id] = set(stems), memory_conflicts.stem_pairs(stems)
    expand_stems = metadata is not None
    with TemporaryDirectory(prefix="memory-public-benchmark-") as directory:
        mcp = load_mcp(Path(directory))
        # This private, short-lived vault has no concurrent policy writers.
        # Reuse its resolved emergency state while authorizing indexed rows.
        mcp.emergency_state = lru_cache(maxsize=1)(mcp.emergency_state)
        with closing(mcp.connect_db()) as conn:
            mcp.init_db(conn)
            for doc in documents:
                fields = {key: value for key, value in (metadata or {}).get(doc.id, {}).items()
                          if key != "topic_keys"}
                if metadata is None:
                    fields["summary"] = "Conversation evidence"
                elif turn_stream:
                    fields.update(authority_level="trusted_source" if doc.speaker else "inferred",
                                  session_id=doc.session, summary=lexical_context[doc.id])
                elif aggregate_sessions:
                    fields.update(session_id=doc.session, summary=doc.recorded.strftime("%d %B %Y %Y-%m-%d"))
                write_note(mcp, "wiki/decisions", doc.id, "Conversation evidence", doc.body,
                           type="knowledge_node", **fields)
                path = mcp.ROOT / "wiki/decisions" / f"{doc.id}.md"
                mcp.index_file(conn, path, expand_stems=expand_stems)
            conn.commit()
            rankings = []
            for text, cutoff in queries:
                args = {"query": text, "status": "active" if metadata is None else None, "limit": 100}
                if not mcp.safe_fts_query(text, expand_stems=expand_stems):
                    rankings.append([])
                    continue
                as_of = cutoff if metadata is not None else None
                explicit_as_of = bool(AS_OF.search(text)) or cutoff < latest_doc_day
                span = turn_stream and not explicit_as_of and memory_conflicts.is_historical_or_multi_query(text)
                result = mcp.search_candidates(conn, args, as_of=as_of, include_superseded=span,
                                               expand_stems=expand_stems)
                if aggregate_sessions:
                    if cutoff not in cutoff_idf:
                        cutoff_idf[cutoff] = memory_conflicts.corpus_idf([
                            passage_stems[doc.id][0] for doc in documents if day(doc.recorded) <= cutoff
                        ])
                    rankings.append(rank_sessions(result["items"], text, passage_stems, cutoff_idf[cutoff], cutoff))
                    continue
                overrides, conflicts = {}, {}
                if metadata is not None:
                    overrides, conflicts = mcp.memory_conflicts.adjudicate(result["items"])
                if turn_stream:
                    for item in result["items"]:
                        item["summary"] = summaries[item["id"]]
                    result["items"], shadowed = memory_conflicts.rank_and_shadow_episodic(
                        result["items"], text, explicit_as_of=explicit_as_of, reference_date=cutoff,
                    )
                    overrides.update(shadowed)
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
    for documents, governed_documents, questions in groups:
        for question in questions:
            group = totals[question.category]
            group["questions"] += 1
            group["scored"] += bool(question.gold)
            group["stale_scored"] += bool(question.stale)
        scorable = [question for question in questions if question.gold]
        sessions = {doc.id: doc.session for doc in governed_documents}
        queries = [(question.text, question.as_of) for question in scorable]
        aggregate_sessions = governed_documents is not documents
        metadata = governed_metadata(governed_documents)
        latest = max(day(doc.recorded) for doc in documents)
        coverage["documents"] += len(governed_documents)
        coverage["topic_tagged"] += sum("topic_key" in item or "topic_keys" in item for item in metadata.values())
        coverage["superseded"] += sum(item.get("status") == "superseded" for item in metadata.values())
        coverage["scored_earlier_cutoffs"] += sum(cutoff < latest for _, cutoff in queries)
        for variant, source, overlay in (("baseline", documents, None), ("governed", governed_documents, metadata)):
            rankings = vault_rankings(source, queries, metadata=overlay,
                                      aggregate_sessions=aggregate_sessions and overlay is not None)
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
            yield documents, documents, [longmemeval_question(row, documents)]


def locomo_groups(rows):
    for row in rows:
        documents, dialogs = locomo_documents(row)
        recorded = max(doc.recorded for doc in documents)
        governed, _ = locomo_documents(row, include_dialogs=True)
        yield documents, governed, list(locomo_questions(row, dialogs, recorded))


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
