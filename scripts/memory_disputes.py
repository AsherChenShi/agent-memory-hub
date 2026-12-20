"""Extract candidate windows from authorized source text. No attribution of truth."""
from collections import Counter
from difflib import SequenceMatcher
import re
import unicodedata

from memory_den_claims import (
    ATTRIBUTE, CN_ATTRIBUTE, CN_PREDICATES, PATTERNS, PARTY, SPORT, DATE, DAY,
    admin_parts, compare_admin_regions, named_identifier, normalize_label, normalize_value,
    place_admin_contexts, quote_windows,
)

HINTS = {
    "party": PARTY, "sport": rf"(?:{SPORT}|\b(?:player|played|league|team|championship|nfl|nba|mlb)\b)",
    "feast_day": DAY,
    "artist": r"\b(?:album|recorded|performer|artist|band|single|review|cd|track|lp|release|discography)\b",
    "population": r"(?:\d[\d,]*\s+(?:people|inhabitants)|population|census)",
    "location": r"\b(?:located|situated|based|in)\b",
    "birth_date": rf"(?:\bborn\b|birth|{DATE}\s*[-–])",
    "death_date": rf"(?:\bdied\b|death|[-–]\s*{DATE})",
}
PLACE_FACT_PREDICATES = frozenset({"population", "founded"})
LOCATION_PREDICATES = frozenset({"location", "birthplace"})
LOCATION_QUERY = re.compile(r"\bwhere\b[^?]*\b(?:located|situated|based|born)\b", re.I)
TOKENS = re.compile(r"[\u3400-\u9fff]|[^\W_\u3400-\u9fff]+")
SPACE = re.compile(r"\s+")
NOISE = re.compile(r"\[\s*\d+\s*\]|\[\s*edit\s*\]", re.I)
CENSUS = re.compile(r"\b((?:19|20)\d\d)\s+(?:United States\s+)?census|census\s+of\s+((?:19|20)\d\d)", re.I)
PERIOD = re.compile(r"\b(?:FY\s*)?\d{4}\s*[- ]?Q[1-4]\b|\bQ[1-4]\s+\d{4}\b|\d{4}年(?:第?[一二三四1-4]季度)?", re.I)


def normalize(text):
    text = unicodedata.normalize("NFKC", text)
    return SPACE.sub(" ", NOISE.sub(" ", text)).strip()


def sections(rows, predicates, terms, words):
    """Keep actual span IDs and original offsets even for a late answer."""
    options = []
    fallback = []
    for row in rows:
        text = row["text"]
        for match in re.finditer(r".+?(?:[。！？\n]|[.!?](?=\s|$)|$)", text):
            sentence = match[0].strip()
            if not sentence:
                continue
            start = match.start() + match[0].find(sentence)
            hits = []
            for predicate in sorted(predicates):
                hits.extend((m.start(), 4) for m in PATTERNS[predicate].finditer(sentence))
                if predicate in HINTS:
                    hits.extend((m.start(), 2) for m in re.finditer(HINTS[predicate], sentence, re.I))
            for pos, weight in sorted(hits, key=lambda item: -item[1])[:6]:
                offset = max(0, min(pos - 100, len(sentence) - 240))
                quote = sentence[offset:offset + 240]
                score = weight + 2 * len(terms & set(words(quote)))
                options.append((score, row["span_id"], start + offset, quote))
            if not hits and predicates and terms:
                overlap = len(terms & set(words(sentence)))
                if overlap >= 2:
                    quote = sentence[:240]
                    fallback.append((overlap, row["span_id"], start, quote))
    if not options:
        if not fallback:
            return None
        _, span, offset, quote = max(fallback, key=lambda row: row[0])
        return dict(span_id=span, snippet=quote, offset=offset)
    _, span, offset, quote = max(options, key=lambda row: row[0])
    return dict(span_id=span, snippet=quote, offset=offset)


def aligned_windows(rows, terms, words):
    """Keep a few distinct, question-anchored clauses for a second comparison."""
    matches = {}
    for row in rows:
        for offset, quote in quote_windows(row["text"]):
            if len(quote) > 220:
                continue
            overlap = frozenset(terms.intersection(words(quote)))
            if len(overlap) < 2:
                continue
            # If several clauses have the same anchors, do not assume an alignment.
            if overlap in matches:
                matches[overlap] = None
            elif len(matches) < 5:
                matches[overlap] = dict(span_id=row["span_id"], snippet=quote, offset=offset)
    return {key: match for key, match in matches.items() if match}


def different_periods(left, right):
    def dates(text):
        return {"".join(m.groups(default="")) for m in CENSUS.finditer(normalize(text))}
    a,b = dates(left),dates(right)
    def quarters(text):
        result = set()
        for match in PERIOD.finditer(normalize(text)):
            token = match[0].upper().translate(str.maketrans("一二三四", "1234"))
            year = re.search(r"\d{4}", token)[0]
            q = re.search(r"Q([1-4])|([1-4])季度", token)
            result.add((year, (q[1] or q[2]) if q else None))
        return result
    x, y = quarters(left), quarters(right)
    overlap = any(i == j and (not p or not q or p == q) for i, p in x for j, q in y)
    return bool((a and b and not a & b) or (x and y and not overlap))


def substitutions(a, b):
    """Return short opposed values surrounded by long matching token runs."""
    left, right = (TOKENS.findall(normalize(s).casefold())[:320] for s in (a,b))
    if min(len(left),len(right)) < 12:
        return []
    matches = SequenceMatcher(None,left,right,autojunk=False).get_matching_blocks()
    changed = []
    for first, second in zip(matches, matches[1:]):
        if min(first.size,second.size) < 3 or first.size+second.size < 13:
            continue
        l = left[first.a+first.size:second.a]
        r = right[first.b+first.size:second.b]
        if not (1 <= len(l) <= 6 and 1 <= len(r) <= 6):
            continue
        if any(t in l+r for t in ("and","or","the","a","to","in","of","for","with")):
            continue
        before = left[max(first.a,first.a+first.size-14):first.a+first.size]
        after = left[second.a:second.a+min(second.size,9)]
        changed.append((" ".join(before+l+after)," ".join(before+r+after)))
    return changed


def anchored_values(text, predicates):
    values={}
    for key in predicates:
        hits=set()
        for match in PATTERNS[key].finditer(normalize(text)):
            value = match["value"] or match.groupdict().get("alternate")
            if value:
                normalized = normalize_value(value,key)
                hits.add(str(normalized).casefold())
        if len(hits)==1:
            values[key]=hits.pop()
    return values


def _admin_parts(region):
    return admin_parts(region)


def _disjoint_admin_hierarchy(left_parts, right_parts):
    return compare_admin_regions(left_parts, right_parts) == "disjoint"


def _attribute_subjects(text, predicates):
    subjects = set()
    for sentence in re.split(r"(?<=[.!?。！？])\s+|\n+", text or ""):
        cleaned = SPACE.sub(" ", sentence).strip(" .。")
        if not cleaned:
            continue
        if match := ATTRIBUTE.fullmatch(cleaned):
            if not predicates or match["predicate"].casefold() in predicates:
                if label := normalize_label(match["subject"]):
                    subjects.add(label)
        elif match := CN_ATTRIBUTE.fullmatch(cleaned):
            pred = CN_PREDICATES[match["predicate"]]
            if not predicates or pred in predicates:
                if label := normalize_label(match["subject"]):
                    subjects.add(label)
    return subjects


def _place_relevant(place_key, left_norm, right_norm, predicates, query, attr_subjects):
    if query:
        q_norm = " " + normalize_label(query) + " "
        if f" {place_key} " in q_norm:
            return True
        q_tokens = set(q_norm.split())
        if any(len(tok) >= 4 and tok in q_tokens for tok in place_key.split()):
            return True
        return False
    if predicates & PLACE_FACT_PREDICATES:
        return True
    if predicates:
        return place_key in attr_subjects
    left_lead = normalize_label((left_norm.split(".", 1)[0])[:160])
    right_lead = normalize_label((right_norm.split(".", 1)[0])[:160])
    return place_key in left_lead and place_key in right_lead


def separate_context(left, right, predicates, *, query=None):
    """Do not use an answer date or answer location itself as proof of different identities."""
    predicates = set(predicates or ())
    left_norm, right_norm = normalize(left), normalize(right)
    def bindings(text):
        normalized = f" {normalize_label(query or '')} "
        return {pair for _, quote in quote_windows(text) if (pair := named_identifier(quote))
                and (not query or f" {pair[0]} " in normalized)}
    left_ids, right_ids = bindings(left_norm), bindings(right_norm)
    if len(left_ids) == len(right_ids) == 1:
        (a, x), (b, y) = next(iter(left_ids)), next(iter(right_ids))
        if a == b:
            return x != y

    asks_location = bool(predicates & LOCATION_PREDICATES) or bool(query and LOCATION_QUERY.search(query))
    if not asks_location:
        left_places = {}
        for name, region in place_admin_contexts(left_norm):
            if (key := normalize_label(name)) and (parts := _admin_parts(region)):
                left_places.setdefault(key, []).append(parts)
        if left_places:
            attr_subjects = _attribute_subjects(left_norm, predicates) | _attribute_subjects(right_norm, predicates)
            for name, region in place_admin_contexts(right_norm):
                if (key := normalize_label(name)) in left_places and (parts := _admin_parts(region)):
                    if not _place_relevant(key, left_norm, right_norm, predicates, query, attr_subjects):
                        continue
                    relations = [compare_admin_regions(existing, parts) for existing in left_places[key]]
                    if "same" not in relations and any(rel in {"disjoint", "partial"} for rel in relations):
                        return True
    if "population" in predicates:
        def places(text):
            return {m[1].casefold() for m in re.finditer(
                r"(?i)\b(?:is (?:an? )?(?:civil |unincorporated |incorporated )?|as (?:an? )?|this |the |in the )"
                r"(village|province|township|municipality|borough|commune)\b", text)}
        x, y = places(left_norm), places(right_norm)
        if x and y and x.isdisjoint(y):
            return True
    if not predicates & {"death_date","birth_date","birthplace","sport","party"}:
        return False
    def years(text):
        return {int(x) for x in re.findall(r"\b(1[2-9]\d{2}|20[0-2]\d)\b",text)
                if int(x)<2020}
    a,b = years(left), years(right)
    if min(len(a),len(b))>=2 and (min(a)>max(b)+45 or min(b)>max(a)+45):
        return True
    # Two complete, non-overlapping life spans describe distinct people.
    def lives(text):
        return [(int(m[1]),int(m[2])) for m in re.finditer(
            r"\(\s*[^()]{0,32}?\b(1[0-9]{3}|20[0-2]\d)\s*[–—-]\s*[^()]{0,25}?\b(1[0-9]{3}|20[0-2]\d)\s*\)",text)]
    a,b=lives(left),lives(right)
    return len(a)==len(b)==1 and (a[0][1]<b[0][0] or b[0][1]<a[0][0])


def weak_variants(spans, sources, predicates):
    """Only down-rank a single variant corroborated against by distinct contexts."""
    if not predicates or len(sources)>64:
        return set()
    docs = {k:[] for k in sources}
    for row in spans.values():
        docs[row["source_id"]].append(row["text"])
    data = {}
    for sid,parts in docs.items():
        text = normalize(" ".join(parts)[:4000])
        data[sid]=(text, anchored_values(text,predicates), set(TOKENS.findall(text.casefold())))
    weak=set()
    for sid, (text,vals,tokens) in data.items():
        for key,value in vals.items():
            peers={}
            aligned=set()
            for other,(body,other_vals,other_tokens) in data.items():
                if (key not in other_vals or sources[other]["visibility"] != sources[sid]["visibility"]
                        or sources[other].get("supersedes_source_id") or sources[sid].get("supersedes_source_id")
                        or different_periods(text,body) or separate_context(text,body,predicates)
                        or len(tokens & other_tokens)<6):
                    continue
                peers[frozenset(other_tokens)]=other_vals[key]
                if value!=other_vals[key] and substitutions(text,body):
                    aligned.add(other_vals[key])
            tally=Counter(peers.values())
            if tally[value]==1 and any(tally[v]>=2 for v in aligned):
                weak.add(sid)
    return weak
