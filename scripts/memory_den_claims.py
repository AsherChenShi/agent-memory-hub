"""Conservative offline extraction of evidence-backed fact slots."""
import re
from collections import Counter

import memory_den as den
import memory_semantics as semantics

MONTH = (r"January|February|March|April|May|June|July|August|September|October|November|December")
YEAR = r"(?:1[0-9]{3}|20[0-9]{2}|[1-9][0-9]{2})"
DATE = rf"(?:\d{{1,2}}\s+(?:{MONTH})\s+{YEAR}|(?:{MONTH})\s+\d{{1,2}},?\s+{YEAR}|{YEAR}-\d{{2}}-\d{{2}}|{YEAR})"
DAY = rf"(?:\d{{1,2}}\s+(?:{MONTH})|(?:{MONTH})\s+\d{{1,2}})"
NAME = r"[A-Z][\w’'\-]*(?:\s+(?:[A-Z][\w’'\-]*|of|the|de|and|van|von)){0,7}"
PLACE = rf"{NAME}(?:\s*,\s*{NAME}){{0,3}}"
NUMBER = r"[+-]?\d+(?:,\d{3})*(?:\.\d+)?"
PARTY = (r"(?:Republican|Democratic|Democrat|Liberal-Progressives?|Conservative|Labour|Labor|"
         r"(?:[A-Z][a-z-]+\s+){1,4}Party)")
SPORT = (r"American football|Australian rules football|association football|ice hockey|rugby league|rugby union|"
         r"baseball|basketball|bodybuilding|cricket|darts|football|powerlifting|snooker|soccer|tennis")
RULES = {
    "birth_date": rf"(?:date of birth|\bborn)\s*[:=]?\s*(?:on\s+)?(?P<value>{DATE})\b",
    "death_date": rf"(?:date of death|\bdeath\s*:?\s*|\bdied(?:\s+[^.!?]{{1,65}}?)?\s+on|\bdied)\s*(?P<value>{DATE})\b",
    "birthplace": rf"(?:place of birth\s*:?|\bborn\s+(?:in|at)|\bborn\s+in\s+{YEAR}\s+in)\s*(?P<value>{PLACE})",
    "population": rf"(?:\bpopulation\b(?!\s+(?:density|growth|share))[^.!?;]{{0,45}}?\b(?:of|was|is|at|total)|"
                  rf"\bcensus\b[^.!?;]{{0,42}}?\bthere were|\bpopulation\s*[:=]?)\s+"
                  rf"(?:around\s+|about\s+|approximately\s+)?(?P<value>{NUMBER})\b",
    "location": rf"(?:\b(?:based|located|situated|headquartered)\s+in|\b(?:township|village|"
                rf"city|town|school|district)\s+in|\blocation\s*[:=])\s+(?P<value>{PLACE})",
    "party": rf"(?:\bmember of (?:the\s+)?|\baffiliated with (?:the\s+)?|\b(?:as|was|is|elected as)\s+(?:an?\s+)?|"
             rf"\bparty\s*[:=]\s*|\bdefeated\s+[^.!?]{{2,75}}?\s+in the\s+|\b(?:GOP|Democratic)\s+(?:Sen\.?|Senator)\s+)"
             rf"(?P<value>{PARTY})\b",
    "director": rf"(?:\bdirected by|\bdirector\s*[:=])\s+(?P<value>{NAME})",
    "artist": rf"(?:\balbum (?:by|from|released by)\s+(?:(?:American|British|Canadian|English)\s+)?"
              rf"(?:(?:[a-z-]+\s+){{1,3}}(?:band|duo|singer|artist|musician)\s+)?|"
              rf"\b(?:artist|performer)\s*[:=]\s*)(?P<value>{NAME})",
    "sport": rf"(?:\b(?:former|professional|played|plays|is|was)\s+(?:an?\s+)?|\bsport\s*[:=]\s*)"
             rf"(?P<value>{SPORT})\b",
    "feast_day": rf"(?:\b(?:feast(?: day)?|memorial)\s*[:=]?\s*(?:is |was |is celebrated on )?|\b)"
                 rf"(?P<value>{DAY})(?=\s+as (?:his|her|the) feast day)|"
                 rf"\b(?:feast(?: day)?|memorial)\s*[:=]?\s*(?:is celebrated on |is |was )?(?P<alternate>{DAY})",
    "founded": rf"\b(?:founded|established|incorporated|built)\s+(?:as [^.!?]{{1,35}}?\s+)?"
               rf"(?:in |on |around |about )?(?P<value>{DATE})\b",
}
PATTERNS = {key: re.compile(expr, re.I if key in {"birth_date", "death_date", "population", "sport",
                                                 "feast_day", "founded"} else 0)
            for key, expr in RULES.items()}
# Keep capital-sensitive proper-name captures while allowing sentence-initial labels.
for key in ("birthplace", "location", "director", "artist", "party"):
    before, marker, after = RULES[key].partition("(?P<value>")
    PATTERNS[key] = re.compile(f"(?i:{before}){marker}{after}")
ATTRIBUTE = re.compile(
    r"^(?P<subject>[^:=\n.!?]{2,90}?)(?:'s|’s)?\s+"
    r"(?P<predicate>limit|capacity|quota|budget|rate|retention|status|deadline|policy|version|population)"
    r"\s*(?:is|was|equals|=|:|为|是)\s*(?P<neg>not\s+|no\s+)?(?P<value>[^.;!?\n]{1,75})$", re.I)
CN_ATTRIBUTE = re.compile(
    rf"(?P<subject>[\w· -]{{2,38}}?)(?:的)?(?P<predicate>容量|配额|预算|上限|人口|保留期)"
    rf"(?:为|是|[:：=])(?P<neg>不|非)?(?P<value>{NUMBER})\s*(?P<unit>[%％\u4e00-\u9fff]{{0,6}})$")
CN_PREDICATES = {"容量": "capacity", "配额": "quota", "预算": "budget", "上限": "limit",
                 "人口": "population", "保留期": "retention"}
CN_EVENT = re.compile(r"(?P<subject>[\w· -]{2,38}?)(?:于|在)(?P<year>[12]\d{3})年(?:成立|创建|竣工)$")
TABLE = re.compile(r"(?:^|\s)(?P<year>(?:18|19|20)\d\d)\s+(?P<value>\d[\d,]*)\s+[−+\-]?\d+(?:\.\d+)?\s*%")
LEAD = re.compile(rf"^\s*(?:[“\"']\s*)?(?P<name>{NAME})(?:\s*\(\s*(?P<qualifier>[^)]{{1,90}})\))?"
                  rf"\s*,?\s+(?:(?:\([^)]*\)\s+)?(?:is|was|were|has|had|died|played|began)\b)", re.M)
QUALIFIED_LEAD = re.compile(rf"^\s*(?P<name>{NAME})\s*\(\s*(?P<qualifier>[^)]{{1,75}})\s*\)")
QUALIFIED_TITLE = re.compile(rf"(?P<name>{NAME})\s*\(\s*(?P<qualifier>[^()\n]{{2,70}})\s*\)")
NAMED_ROLE = re.compile(rf"\b(?:Sen\.?|Senator|Representative|Mayor|Justice|Judge|Saint|Rabbi)\s+(?P<name>{NAME})")
COPY_TITLE = re.compile(r"\b(?:redirected from|subject named as)\s+([^).;]{3,90}?)\s*(?=\)|retrieved|stated|$)", re.I)
NAME_FIELDS = re.compile(r"\bgiven name\s+([A-Z][a-z'-]+)\b.{0,180}?\bfamily name\s+([A-Z][a-z'-]+)\b", re.S)
FULL_NAME = re.compile(rf"\bFull name\s+({NAME}?)(?=\s+(?:Known as|Born|Date of birth|Birth\b))")
BIOGRAPHY_RANGE = re.compile(rf"\(\s*,?\s*({DATE})\s*[–—]\s*(?:after\s+)?(?:{DATE})\s*\)", re.I)
CHRONOLOGY = re.compile(rf"\b({DATE})\s+({DATE})\b", re.I)
INLINE_LEAD = re.compile(rf"(?P<name>{NAME})(?:\s*,\s*{NAME}){{0,2}}\s+(?:is|was)\s+(?:an?|one of)\b")
ATTRIBUTION = re.compile(rf"\b(?P<value>GOP|Democratic|Republican)\s+(?:Sen\.|Senator|Rep\.|Representative)\s+(?P<name>{NAME})")
ELECTION = re.compile(rf"\b(?P<name>{NAME})\s+defeated\s+[^.;]{{2,65}}?\s+in the\s+(?P<value>{PARTY})\s+primary")
PAREN_ALBUM = re.compile(rf"(?P<name>{NAME})\s*\(\s*(?P<value>{NAME})\s+album\s*\)")
NAMED_DEATH = re.compile(rf"\b(?P<name>{NAME})\s*,?\s+died(?:\s+[^.!?]{{1,65}}?)?\s+on\s+(?P<value>{DATE})\b")
OFFICE = re.compile(r"\b(?:count|comte|duke|duc|earl|baron)\s+(?:of|de|du)\s+([A-Z][\w'-]+)\b", re.I)
SHORT_NAME_ACTION = re.compile(r"\b([A-Z][a-z'’-]{3,})\s+(?:was born|married|was elected)\b")
ABBREVIATION = re.compile(r"\b(?:Sen|Rep|Dr|Mr|Mrs|Ms|St|Jr|Sr|U\.S)\.$")
LEAD_ALIAS = re.compile(rf"^({NAME}?)\s+(?:{NAME})\s+[\"“]([A-Z][\w'-]+)[\"”]\s+([A-Z][\w'-]+)")
NAMED_SUBJECT = re.compile(rf"^\s*(?P<name>{NAME})\s+(?:(?:is|was|were|has|had)\s+)?(?P<neg>not\s+)?"
                           rf"(?P<verb>located|based|situated|founded|established|built|incorporated|died|born|recorded|directed)\b")
SPACE = re.compile(r"\s+")
QID = re.compile(r"\b(?:Wikidata\s*:?\s*|/entity/)(Q\d+)\b", re.I)
BOILERPLATE = {"from wikipedia", "according to", "in addition", "article talk", "the united states",
               "in the", "the", "as", "in", "his", "her", "he", "she", "it", "they", "official website"}
MULTI_VALUE = {"director", "sport"}
PLACE_KIND = (
    r"(?:unincorporated\s+community|census-designated\s+place(?:\s*\(\s*CDP\s*\))?|"
    r"village|township|city|town|county|parish|borough|municipality|commune|"
    r"province|district|subdistrict|hamlet|settlement|locality|CDP)"
)
PLACE_MODIFIER = r"(?:(?:civil|charter|unincorporated|incorporated|statutory|rural|urban|municipal|historic|former|small)\s+){0,2}"
ADMIN_PART = (
    r"(?:(?:[A-Z]\.){2,3}|St\.|[A-Z][\w’'\-]*)"
    r"(?:\s+(?:(?:of|the|de|la|del|du|and|van|von|des|sur|en)\s+)?(?:(?:[A-Z]\.){2,3}|St\.|[A-Z][\w’'\-]*)){0,5}"
)
ADMIN_REGION = rf"{ADMIN_PART}(?:\s*,\s*{ADMIN_PART}){{0,3}}"
ADMIN_LEAD_PREFIX = (
    r"(?:the\s+(?:U\.S\.\s+)?(?:[Ss]tate|[Pp]rovince|[Tt]erritory|[Rr]egion)\s+of\s+|"
    r"(?:north|south|east|west|northern|southern|eastern|western|central|upper|lower)\s+)"
)
PLACE_ADMIN = re.compile(
    rf"^\s*(?:[“\"']\s*)?(?P<name>{ADMIN_PART})(?:\s*\(\s*[^()]{{1,75}}\s*\))?"
    rf"(?i:\s+(?:is|was)\s+(?:an?|the)\s+{PLACE_MODIFIER}{PLACE_KIND}\s+(?:(?:located|situated)\s+)?in\s+)"
    rf"(?:{ADMIN_LEAD_PREFIX})?(?P<region>{ADMIN_REGION})"
    rf"(?=\s*(?:[,.;:!?。！？\n]|$|\s+(?:and|or|that|which|where|whose|with|near|at|as|on|by|from|for|to|of|having|had|has|is|was|were)\b))"
)
PLACE_GENERIC_PREFIXES = frozenset({"this", "that", "these", "those", "such", "there", "here"})
ADMIN_COUNTRY_SUFFIXES = frozenset({
    "united states", "u s", "u s a", "usa", "canada", "united kingdom", "u k", "uk",
    "england", "scotland", "wales", "northern ireland", "ireland", "france", "germany",
    "australia", "new zealand", "chile", "india", "china", "japan", "brazil", "mexico",
    "spain", "italy", "poland", "russia", "sweden", "norway", "netherlands", "belgium",
})


def admin_parts(region):
    """Keep the entire hierarchy, including explicit country evidence."""
    return tuple(part for chunk in (region or "").split(",") if (part := normalize_label(chunk)))


def compare_admin_regions(left_parts, right_parts):
    """Compare normalized admin hierarchies: 'same', 'partial' (one omits finer level), or 'disjoint'."""
    if isinstance(left_parts, str):
        left_parts = admin_parts(left_parts)
    if isinstance(right_parts, str):
        right_parts = admin_parts(right_parts)
    if not left_parts or not right_parts:
        return "unknown"
    if left_parts == right_parts:
        return "same"
    shorter, longer = (left_parts, right_parts) if len(left_parts) <= len(right_parts) else (right_parts, left_parts)
    if longer[-1] in ADMIN_COUNTRY_SUFFIXES and longer[:-1] == shorter:
        return "same"
    if longer[-len(shorter):] == shorter:
        return "partial"
    if any(longer[idx:idx + len(shorter)] == shorter for idx in range(len(longer) - len(shorter) + 1)):
        return "partial"
    return "disjoint"


def normalize_label(value):
    return semantics.identity(re.sub(r"[\W_]+", " ", value)).strip()


def _date_value(raw):
    pieces = raw.replace(",", "").split()
    month = next((idx + 1 for idx, name in enumerate(MONTH.split("|")) if name.casefold() in raw.casefold()), None)
    if month:
        nums = [int(piece) for piece in pieces if piece.isdigit()]
        parts = [day for day in nums if day < 32], [year for year in nums if year >= 100]
        if parts[0]:
            return f"{parts[1][0]:04}-{month:02}-{parts[0][0]:02}" if parts[1] else f"{month:02}-{parts[0][0]:02}"
    return raw


def normalize_value(raw, predicate):
    raw = SPACE.sub(" ", raw).strip(' ,:.”"')
    if predicate in {"birth_date", "death_date", "feast_day", "founded"}:
        return _date_value(raw)
    if predicate == "party" and raw.casefold() == "democrat":
        return "democratic"
    if predicate == "location":
        return ", ".join(admin_parts(raw)).removeprefix("the ")
    if m := re.fullmatch(rf"({NUMBER})(?:\s+([a-zA-Z%％\u4e00-\u9fff]+))?", raw):
        value = m[1].replace(",", "")
        return {"value": float(value) if "." in value else int(value),
                "unit": (m[2] or "").casefold(), "exclusive": True}
    return normalize_label(raw).removeprefix("the ")


def _title_candidate(title):
    title = title.strip().lstrip("# ")
    if not title or title in {"Document excerpt", "Book excerpt"}:
        return None
    match = re.fullmatch(r"([^(:\n]{2,100}?)\s*\(\s*([^)]+?)\s*\)", title)
    return (match[1].strip(), match[2].strip()) if match else (title, "")


def place_admin_contexts(text):
    """Extract strict (place_name, administrative_region) pairs from place definitions."""
    results = []
    for sentence in _quotes(text or ""):
        match = PLACE_ADMIN.match(sentence)
        if not match:
            continue
        name = SPACE.sub(" ", match["name"]).strip(" ,")
        region = SPACE.sub(" ", match["region"]).strip(" ,")
        norm_name = normalize_label(name)
        norm_region = normalize_label(region)
        if not norm_name or not norm_region or norm_name in BOILERPLATE:
            continue
        first_word = norm_name.split()[0]
        if first_word in PLACE_GENERIC_PREFIXES or (
                first_word == "the" and re.fullmatch(rf"the\s+{PLACE_KIND}", norm_name, re.I)):
            continue
        if re.fullmatch(MONTH, norm_region, re.I):
            continue
        results.append((name, region))
    return results


def _candidate(text, title, known):
    if known:
        return known
    if m := COPY_TITLE.search(text):
        return _subject(m[1], "")
    if m := FULL_NAME.search(text):
        if alias := re.search(rf"\bKnown as\s+({NAME}?)(?=\s+(?:Born|Date of birth|Birth\b))", text):
            return _subject(alias[1], "")
        return _subject(m[1], "")
    if m := NAME_FIELDS.search(text):
        return _subject(f"{m[1]} {m[2]}", "")
    if (m := LEAD_ALIAS.match(text)) and normalize_label(m[1]) == normalize_label(f"{m[2]} {m[3]}"):
        return _subject(m[1], "")
    if m := QUALIFIED_LEAD.match(text):
        return _subject(m["name"], m["qualifier"])
    if m := LEAD.search(text[:900]):
        if normalize_label(m["name"]) not in BOILERPLATE:
            qualifier = m["qualifier"] or ""
            if not qualifier:
                target = normalize_label(m["name"])
                qualifier = next(
                    (region for place, region in place_admin_contexts(text[:900])
                     if normalize_label(place) == target),
                    "",
                )
            return _subject(m["name"], qualifier)
    if m := NAMED_ROLE.search(text):
        return _subject(m["name"], "")
    if m := INLINE_LEAD.search(text[:260]):
        return _subject(m["name"], "")
    if m := SHORT_NAME_ACTION.search(text[:580]):
        return _subject(m[1], "")
    if title and len(title[0].split()) <= 8:
        return title
    return None


def _subject(name, qualifier):
    words = name.split()
    for width in range(len(words) // 2, 0, -1):
        if words[-2 * width:-width] == words[-width:]:
            words = words[:-width]
            break
    qualifier = qualifier.strip(" ,")
    if re.match(r"(?:born|died|also spelled)\b|\d{1,2}\s|\d{4}\s*[–—-]", qualifier, re.I):
        qualifier = ""
    return " ".join(words), qualifier


def _entity(project, visibility, name, qualifier, text, *, explicit_id=None):
    name = name.strip(" ,")
    canonical = semantics.ALIASES.get(semantics.identity(name), name)
    qual = ", ".join(admin_parts(qualifier))
    qualifiers = {"qualifier": qual} if qual else {}
    if explicit_id:
        qualifiers["external_id"] = explicit_id.upper()
    kind = "unknown"
    combined = (qual + " " + text[:260]).casefold()
    for candidate, marker in (
        ("place", r"\b(?:township|village|city|province|municipality|school)\b"),
        ("creative_work", r"\b(?:album|film|movie|song)\b"),
        ("person", r"\b(?:born|politician|footballer|cricketer|linebacker|judge|singer|died)\b"),
        ("organization", r"\b(?:company|corporation|association|university|inc\.)\b"),
    ):
        if re.search(marker, combined):
            kind = candidate
            break
    core = semantics.entity_key({"name": canonical, "type": kind})
    eid = den.stable_id("entity", project, visibility, explicit_id or core, "" if explicit_id else qual)
    return {"entity_id": eid, "canonical_name": canonical, "entity_type": kind,
            "aliases_json": sorted({name, canonical}), "identifiers_json": qualifiers}


def _quotes(text):
    for _, sentence in quote_windows(text):
        yield sentence


def quote_windows(text):
    """Yield the original start and literal quote, without whitespace normalization."""
    for match in re.finditer(r"[^\n]+", text):
        line = match[0]
        start = 0
        boundaries = []
        for stop in re.finditer(r'(?<=[!?。！？])\s*|(?<=\.)\s+(?=[A-Z“"])', line):
            if ABBREVIATION.search(line[max(0, stop.start() - 6):stop.start()]):
                continue
            boundaries.append(stop.span())
        for stop, following in [*boundaries, (len(line), len(line))]:
            sentence = line[start:stop]
            offset = match.start() + start + len(sentence) - len(sentence.lstrip())
            start = following
            sentence = sentence.strip()
            if 4 <= len(sentence) <= 1200:
                yield offset, sentence
            elif len(sentence) > 1200:
                yield from ((offset + pos, sentence[pos:pos + 1000]) for pos in range(0, len(sentence), 850))


def _scope(quote, predicate):
    if predicate == "population":
        match = re.search(rf"\b({YEAR})\s+(?:United States\s+|official\s+)?(?:census|estimate)\b|"
                          rf"\bcensus(?:\s+\[\d+\])?\s+of\s+({YEAR})\b|\bin\s+({YEAR})\b", quote, re.I)
        if match:
            return {"census_year": next(year for year in match.groups() if year)}
    return {}


def named_identifier(quote):
    """Bind an explicit identifier only to its adjacent named subject."""
    label = QUALIFIED_LEAD.match(quote)
    if label and (match := QID.search(label["qualifier"])):
        return normalize_label(label["name"]), match[1].upper()
    return None


def extract(spans, sources):
    """Return raw slot candidates carrying verbatim support from the original span."""
    output = []
    spans = list(spans)
    contexts, descriptions = {}, {}
    for span in spans:
        sid = span["source_id"]
        descriptions.setdefault(sid, []).append(span["text"])
    for sid, sections in descriptions.items():
        raw = "\n".join(sections[:3])
        known = next(((name, "") for _, _, name, _ in semantics.mentions(raw[:200])), None)
        contexts[sid] = _candidate(raw, _title_candidate(sources[sid]["title"]), known)
    candidates = {}
    for sid, lead in contexts.items():
        if lead:
            candidates.setdefault(sources[sid]["visibility"], set()).add(lead)
    for span in spans:
        sid = span["source_id"]
        raw = span["text"]
        lead = contexts[sid] or _match_subject(raw, candidates.get(sources[sid]["visibility"], ()))
        span_places = {}
        for place_name, place_region in place_admin_contexts(raw):
            norm_place = normalize_label(place_name)
            if norm_place:
                span_places.setdefault(norm_place, place_region)
        active_subject = lead
        binding = None

        def add(name, qualifier, predicate, value, *, polarity=1, scope=None):
            external = binding[1] if binding and binding[0] == normalize_label(name) else None
            output.append({"span_id": span["span_id"], "statement": quote, "offset": offset, "name": name,
                           "qualifier": qualifier, "explicit_id": external, "predicate": predicate,
                           "value": normalize_value(value, predicate), "polarity": polarity,
                           "scope": _scope(quote, predicate) if scope is None else scope})

        for offset, quote in quote_windows(raw):
            cleaned = SPACE.sub(" ", quote)
            # Anaphoric facts can inherit an ID until the next named subject.
            if QUALIFIED_LEAD.match(cleaned) or LEAD.match(cleaned) or NAMED_SUBJECT.match(cleaned):
                binding = named_identifier(cleaned)
            if match := CN_ATTRIBUTE.fullmatch(cleaned.strip(" .。")):
                predicate = CN_PREDICATES[match["predicate"]]
                value = match["value"] + " " + match["unit"]
                subj_name = match["subject"]
                subj_qual = span_places.get(normalize_label(subj_name), "") if predicate == "population" else ""
                add(subj_name, subj_qual, predicate, value, polarity=-1 if match["neg"] else 1)
                continue
            if match := CN_EVENT.fullmatch(cleaned.strip(" .。")):
                subj_name = match["subject"]
                subj_qual = span_places.get(normalize_label(subj_name), "")
                add(subj_name, subj_qual, "founded", match["year"])
                continue
            match = ATTRIBUTE.fullmatch(cleaned.strip(" .。"))
            if match and len(match["subject"].split()) <= 5 and normalize_label(match["subject"]) not in BOILERPLATE:
                subj_name = match["subject"].strip()
                predicate = match["predicate"].casefold()
                subj_qual = span_places.get(normalize_label(subj_name), "") if predicate == "population" else ""
                add(subj_name, subj_qual, predicate, match["value"], polarity=-1 if match["neg"] else 1)
                continue
            place_match = PLACE_ADMIN.match(cleaned)
            place_subject = None
            if place_match:
                p_name = SPACE.sub(" ", place_match["name"]).strip(" ,")
                p_region = SPACE.sub(" ", place_match["region"]).strip(" ,")
                norm_p = normalize_label(p_name)
                if (norm_p and normalize_label(p_region) and norm_p not in BOILERPLATE
                        and norm_p.split()[0] not in PLACE_GENERIC_PREFIXES
                        and not (norm_p.split()[0] == "the" and re.fullmatch(rf"the\s+{PLACE_KIND}", norm_p, re.I))
                        and not re.fullmatch(MONTH, normalize_label(p_region), re.I)):
                    place_subject = _subject(p_name, p_region)
                    span_places[norm_p] = p_region
            local = NAMED_SUBJECT.match(cleaned)
            if place_subject:
                name, qualifier = place_subject
                active_subject = place_subject
            elif local and normalize_label(local["name"]) not in BOILERPLATE:
                name, qualifier = _subject(local["name"], "")
                norm_local = normalize_label(name)
                if active_subject and normalize_label(active_subject[0]).endswith(" " + norm_local):
                    name, qualifier = active_subject
                elif active_subject and normalize_label(active_subject[0]) == norm_local:
                    name, qualifier = active_subject
                elif lead and normalize_label(lead[0]).endswith(" " + norm_local):
                    name, qualifier = lead
                elif lead and normalize_label(lead[0]) == norm_local:
                    name, qualifier = lead
                elif norm_local in span_places:
                    qualifier = span_places[norm_local]
                active_subject = (name, qualifier)
            elif (label := LEAD.match(cleaned)) and normalize_label(label["name"]) not in BOILERPLATE:
                cand_name, cand_qual = _subject(label["name"], label["qualifier"] or "")
                norm_cand = normalize_label(cand_name)
                if not cand_qual and norm_cand in span_places:
                    cand_qual = span_places[norm_cand]
                if active_subject and normalize_label(active_subject[0]) == norm_cand:
                    name, qualifier = active_subject[0], cand_qual or active_subject[1]
                else:
                    name, qualifier = cand_name, cand_qual
                active_subject = (name, qualifier)
            elif active_subject:
                name, qualifier = active_subject
            else:
                name, qualifier = "", ""
            if not name and (label := QUALIFIED_TITLE.search(cleaned)) and normalize_label(label["name"]) not in BOILERPLATE:
                name, qualifier = _subject(label["name"], label["qualifier"])
            if name and (birth := BIOGRAPHY_RANGE.search(cleaned)) and cleaned[:birth.start()].casefold().find(
                    name.casefold()) >= 0:
                add(name, qualifier, "birth_date", birth[1])
            if name and (life := CHRONOLOGY.search(cleaned)) and all(len(g.split()) >= 3 for g in life.groups()):
                if _date_value(life[1]) < _date_value(life[2]):
                    add(name, qualifier, "death_date", life[2])
            explicit_slots = set()
            for predicate, pattern in (("party", ATTRIBUTION), ("party", ELECTION), ("death_date", NAMED_DEATH),
                                       ("artist", PAREN_ALBUM)):
                for explicit in pattern.finditer(cleaned):
                    subject, qual = _subject(explicit["name"], "")
                    value = explicit["value"]
                    if pattern is PAREN_ALBUM:
                        qual = value + " album"
                    if pattern is NAMED_DEATH:
                        prior = cleaned[:explicit.start() + len(subject)]
                        if office := next((m for m in OFFICE.finditer(prior) if m.end() == len(prior)), None):
                            subject = office[0]
                    add(subject, qual, predicate, "Republican" if value == "GOP" else value)
                    explicit_slots.add(predicate)
            for predicate, pattern in PATTERNS.items():
                if predicate in explicit_slots:
                    continue
                for match in pattern.finditer(cleaned):
                    value = match["value"] or match.groupdict().get("alternate")
                    if value and len(value) <= 100 and normalize_label(value):
                        if predicate == "population" and re.search(r"\bcollective population\b", cleaned, re.I):
                            continue
                        if predicate == "population" and re.search(
                                r"\b(?:this|the) (?:administrative |civil )?(?:district|subdistrict|county|province|nahiyah)"
                                r"\s+(?:had|has|recorded|reported)\b", cleaned[:match.start()], re.I) and not (
                                re.search(r"\b(?:district|county|province)\b", name, re.I)):
                            continue
                        polarity = -1 if local and local["neg"] else 1
                        add(name, qualifier, predicate, value, polarity=polarity)
            if "census" in raw.casefold() and len(list(TABLE.finditer(cleaned))) >= 2:
                for match in TABLE.finditer(cleaned):
                    add(name, qualifier, "population", match["value"], scope={"census_year": match["year"]})
    return _resolve_fragments(output, spans, sources)


def _match_subject(text, candidates):
    normalized = " " + normalize_label(text) + " "
    best = []
    for name, qualifier in candidates:
        term = normalize_label(name)
        if len(term) < 4 or f" {term} " not in normalized:
            continue
        if qualifier and normalize_label(qualifier) in normalized:
            weight = len(term) + 80
        else:
            weight = len(term)
        best.append((weight, name, qualifier))
    best.sort(reverse=True)
    if best and (len(best) == 1 or best[0][0] > best[1][0]):
        return best[0][1:]
    return None


def _resolve_fragments(facts, spans, sources):
    span_index = {span["span_id"]: span for span in spans}
    descriptions = {}
    for span in spans:
        descriptions.setdefault(span["source_id"], []).append(span["text"])
    raw = {sid: normalize_label(" ".join(texts)) for sid, texts in descriptions.items()}
    by_slot = {}
    for fact in facts:
        span = span_index[fact["span_id"]]
        level = sources[span["source_id"]]["visibility"]
        by_slot.setdefault((level, fact["predicate"]), []).append(fact)
    for (_, predicate), peers in by_slot.items():
        exemplars = [fact for fact in peers if fact["name"]]
        for fact in peers:
            if fact["name"]:
                continue
            sid = span_index[fact["span_id"]]["source_id"]
            if candidate := _match_subject(raw[sid], {(x["name"], x["qualifier"]) for x in exemplars}):
                fact["name"], fact["qualifier"] = candidate
                continue
            # Fragments lacking a title may overlap an independently anchored
            # assertion, as with excerpts of one table or sentence.
            quote = normalize_label(re.sub(r"\d+", "#", fact["statement"]))
            words = quote.split()
            shingles = set(zip(words, words[1:], words[2:]))
            if len(shingles) < 4:
                continue
            matches = {}
            for other in exemplars:
                other_words = normalize_label(re.sub(r"\d+", "#", other["statement"])).split()
                target = set(zip(other_words, other_words[1:], other_words[2:]))
                common = len(shingles & target)
                if common >= 4 and common / max(1, min(len(shingles), len(target))) >= .60:
                    key = other["name"], other["qualifier"]
                    matches[key] = max(common, matches.get(key, 0))
            if len(matches) == 1:
                fact["name"], fact["qualifier"] = next(iter(matches))
        if predicate == "population":
            _resolve_population_tables(peers, span_index, raw)
    return [fact for fact in facts if fact["name"]]


def _resolve_population_tables(peers, spans, raw):
    tables = {}
    for row in peers:
        if not row["scope"].get("census_year"):
            continue
        sid = spans[row["span_id"]]["source_id"]
        if len(TABLE.findall(row["statement"])) >= 2:
            tables.setdefault(sid, []).append(row)
    # Identical demographic table context identifies the series even when
    # cropped excerpts lack a locality heading. Keep the entity anonymous.
    for sid, rows in tables.items():
        if all(row["name"] for row in rows):
            continue
        series = {(row["scope"]["census_year"], den.json_text(row["value"])) for row in rows}
        for other, other_rows in tables.items():
            if other <= sid or not series or len(set(raw[sid].split()) & set(raw[other].split())) < 15:
                continue
            comparison = {(row["scope"]["census_year"], den.json_text(row["value"])) for row in other_rows}
            shared = series & comparison
            if len(shared) < 5 or len(shared) / min(len(series), len(comparison)) < .70:
                continue
            names = {(row["name"], row["qualifier"]) for row in rows + other_rows if row["name"]}
            if len(names) > 1:
                continue
            subject = next(iter(names), ("Demographic series " + den.stable_id("series", sorted(shared)), ""))
            for row in rows + other_rows:
                if not row["name"]:
                    row["name"], row["qualifier"] = subject


def subject_entities(facts, spans, sources, project):
    """Reconcile unqualified aliases only when local evidence gives one candidate."""
    proposals = {}
    by_name = {}
    for i, fact in enumerate(facts):
        span = spans[fact["span_id"]]
        binding = named_identifier(fact["statement"])
        external = binding[1] if binding and binding[0] == normalize_label(fact["name"]) else None
        visibility = sources[span["source_id"]]["visibility"]
        entity = _entity(project, visibility, fact["name"], fact["qualifier"], span["text"],
                         explicit_id=fact.get("explicit_id", external))
        proposals[i] = entity
        by_name.setdefault((visibility, normalize_label(entity["canonical_name"])), []).append((i, entity))
    by_level = {}
    for key, peers in by_name.items():
        by_level.setdefault(key[0], []).extend(peers)
    for peers in by_level.values():
        aliases = {}
        for i, entity in peers:
            text = spans[facts[i]["span_id"]]["text"]
            cited = {m[1].strip(" ,") for m in COPY_TITLE.finditer(text) if "subject named as" in m[0].casefold()}
            if len(cited) < 2:
                continue
            roots = {tuple(normalize_label(label).split()[:2]) for label in cited}
            if len(roots) != 1 or len(next(iter(roots))) != 2:
                continue
            root = " ".join(next(iter(roots)))
            owner = dict(entity, aliases_json=sorted(set(entity["aliases_json"]) | cited | {root}))
            for label in cited | {root}:
                aliases.setdefault(normalize_label(label), []).append(owner)
            offices = {normalize_label(m[1]) for label in cited for m in OFFICE.finditer(label)}
            for place in offices:
                for rank in ("comte de ", "count of ", "duc de ", "duke of ", "earl of ", "baron of "):
                    prefix = rank.split()[0]
                    if any(re.search(rf"\b{prefix}\b", label, re.I) for label in cited) or (
                            prefix in {"comte", "count"} and any(re.search(r"\b(?:comte|count)\b", label, re.I) for label in cited)):
                        aliases.setdefault(rank + place, []).append(owner)
        for i, entity in peers:
            matches = {candidate["entity_id"]: candidate
                       for candidate in aliases.get(normalize_label(entity["canonical_name"]), ())
                       if not entity["identifiers_json"] or entity["identifiers_json"] == candidate["identifiers_json"]}
            if len(matches) == 1:
                proposals[i] = next(iter(matches.values()))
        full_names = {}
        for _, entity in peers:
            label = normalize_label(entity["canonical_name"])
            for token in label.split():
                full_names.setdefault(token, set()).add(label)
        for i, entity in peers:
            label = normalize_label(entity["canonical_name"])
            matching = full_names.get(label, ())
            if (" " in label or len(matching) != 2 or entity["identifiers_json"]
                    or proposals[i]["entity_id"] != entity["entity_id"]):
                continue
            full = next((value for value in matching if value != label and value.endswith(" " + label)), "")
            candidates = {other["entity_id"]: other for _, other in peers
                          if normalize_label(other["canonical_name"]) == full and not other["identifiers_json"]}
            if len(candidates) == 1 and len(label) >= 4:
                context = normalize_label(spans[facts[i]["span_id"]]["text"])
                if full in context or facts[i]["predicate"] == "party":
                    proposals[i] = next(iter(candidates.values()))
    for peers in by_name.values():
        typed = Counter(entity["entity_type"] for _, entity in peers if entity["entity_type"] != "unknown")
        # A missing suffix is compatible with one explicit completion. Never
        # bridge two different countries through an underspecified third source.
        completions = {}
        for _, other in peers:
            ids = other["identifiers_json"]
            parts = admin_parts(ids.get("qualifier"))
            if (other["entity_type"] == "place" and "external_id" not in ids and
                    len(parts) > 1 and parts[-1] in ADMIN_COUNTRY_SUFFIXES):
                completions.setdefault(parts[:-1], {})[other["entity_id"]] = other
        for i, entity in peers:
            ids = entity["identifiers_json"]
            matches = completions.get(admin_parts(ids.get("qualifier")), {})
            if entity["entity_type"] == "place" and "external_id" not in ids and len(matches) == 1:
                proposals[i] = next(iter(matches.values()))
                continue
            if entity["identifiers_json"] or proposals[i]["entity_id"] != entity["entity_id"]:
                continue
            candidates = {other["entity_id"]: other for _, other in peers
                          if (other["identifiers_json"] or other["entity_type"] != "unknown")
                          and entity["entity_type"] in ("unknown", other["entity_type"])}
            if len(candidates) == 1 and (entity["entity_type"] != "unknown" or len(typed) <= 1):
                proposals[i] = next(iter(candidates.values()))
    return proposals
