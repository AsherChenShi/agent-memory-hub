"""Local, extractive summaries of article bodies and forwarded notes."""

from collections import Counter
import re


_HAN = r"\u3400-\u9fff"
_URL = re.compile(r"https?://[^\s<>()，。、“”]+")
_LIST = re.compile(r"^(?:[-*•]\s+|\d{1,2}(?:[.)]\s+|、\s*))")
_SENTENCE = re.compile(r"(?<=[。！？!?])\s*|(?<=\.)\s+")
_FENCE = re.compile(r"^(`{3,}|~{3,})")
_EXPLANATION = re.compile(
    r"是指|用于|分为|区别|取决于|可以|必须|避免|通过|原理|原则|步骤|条件|优点|缺点|关键|原因|"
    r"例如|因此|因为|导致|建议|先.{2,32}再|如果.{2,32}[就则]|"
    r"\b(?:because|therefore|means|requires?|should|must|allows?|provides?|prevents?|"
    r"first|example|consists of|used to|depends on)\b",
    re.IGNORECASE,
)
_BOILERPLATE = re.compile(
    r"^(?:目录|点击查看|本文转载自|扫码关注|欢迎关注|点赞收藏|相关阅读|参考资料|"
    r"跳转到|related (?:links|articles)|"
    r"skip to (?:main )?content|last updated|table of contents|copyright|read more|share this|"
    r"added in version|source code|see also)"
    r"(?=\s|[：:！!。]|$)|^(?:点击上方|关注公众号|长按识别|未经授权|(?:作者|来源|编辑)[：:])",
    re.IGNORECASE,
)
_COMMON_WORDS = set(
    "about also and can for from has have how into its may more one or that the their them "
    "then these this those use used was what when which who will with you your".split()
)


def _plain(line):
    line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)
    line = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)
    line = _URL.sub("", line)
    line = _LIST.sub("", re.sub(r"^[#>]+\s*", "", line))
    return re.sub(r"\s+", " ", line.replace("**", "").replace("`", "")).strip()


def _statements(body, title=""):
    fence = ""
    seen = set()
    for line in body.splitlines():
        line = line.strip()
        marker = _FENCE.match(line)
        if marker and not fence:
            fence = marker[0]
            continue
        if fence:
            if line.startswith(fence) and set(line) == {fence[0]}:
                fence = ""
            continue
        if ">>>" in line or line.endswith("¶") or line.startswith(("#", "|")):
            continue
        plain = _plain(line)
        if plain == title or _BOILERPLATE.search(plain):
            continue
        for sentence in _SENTENCE.split(plain):
            sentence = sentence.strip()
            if sentence and sentence.rstrip("。.!?！？") != title and sentence not in seen:
                seen.add(sentence)
                yield sentence


def _terms(text):
    terms = set(re.findall(r"[a-z][a-z0-9-]{2,}", text.lower())) - _COMMON_WORDS
    for word in re.findall(f"[{_HAN}]+", text):
        terms.update(word[i:i + 2] for i in range(len(word) - 1))
    return terms


def _substantive(sentence):
    return not sentence.endswith((":", "：")) and (
        len(re.findall(f"[{_HAN}]", sentence)) >= 12 or
        len(re.findall(r"\b[A-Za-z][A-Za-z'-]*\b", sentence)) >= 7
    )


def is_knowledge_text(body):
    """Recognize article-like messages with several distinct explanatory points."""
    sentences = [
        clause.strip()
        for sentence in _statements(body)
        for clause in sentence.split("；")
        if _substantive(clause.strip())
    ]
    content = " ".join(sentences)
    if len(re.findall(f"[{_HAN}]", content)) < 240 and len(content.split()) < 140:
        return False
    if len(sentences) < 4:
        return False
    explanations = sum(bool(_EXPLANATION.search(sentence)) for sentence in sentences)
    bullets = sum(bool(_LIST.match(line.lstrip())) for line in body.splitlines())
    return explanations >= 3 or (bullets >= 3 and explanations >= 1)


def _abbreviate(value, limit):
    if len(value) <= limit:
        return value
    prefix = value[:limit - 1]
    has_han = re.search(f"[{_HAN}]", prefix) is not None
    separators = ",:;，、：；。" if has_han else ",:;"
    cut = max(prefix.rfind(separator) for separator in separators)
    if cut >= limit // 2:
        prefix = prefix[:cut]
    elif not has_han and " " in prefix:
        prefix = prefix.rsplit(" ", 1)[0]
    return prefix.rstrip() + "…"


def summarize_capture(body, title=""):
    sentences = list(_statements(body, title))
    meaningful = [sentence for sentence in sentences if _substantive(sentence)]
    if not meaningful:
        return (_abbreviate(sentences[0], 180), []) if sentences else ("", [])

    terms = [_terms(sentence) for sentence in meaningful]
    counts = Counter(term for sentence_terms in terms for term in sentence_terms)
    title_terms = _terms(title)
    scores = [
        sum(min(counts[term] - 1, 4) + 2 * (term in title_terms) for term in sentence_terms)
        / max(len(sentence_terms), 1)
        + 0.45 * bool(_EXPLANATION.search(sentence))
        + 1.5 * len(sentence_terms & title_terms) / max(len(title_terms), 1)
        + 1.0 / (i + 1)
        - (0.4 if len(sentence) > 220 else 0)
        for i, (sentence, sentence_terms) in enumerate(zip(meaningful, terms))
    ]
    overview = max(range(len(scores)), key=scores.__getitem__)
    selected = [overview]
    remaining = sorted((i for i in range(len(scores)) if i != overview), key=scores.__getitem__, reverse=True)
    for i in remaining:
        if any(len(terms[i] & terms[j]) > 0.5 * min(len(terms[i]), len(terms[j])) for j in selected):
            continue
        selected.append(i)
        if len(selected) == 4:
            break
    return (_abbreviate(meaningful[overview], 180),
            [_abbreviate(meaningful[i], 115) for i in sorted(selected[1:])])


def text_capture_heading(body):
    first = next((line.strip() for line in body.splitlines() if line.strip()), "")
    heading = _plain(first)
    if 4 <= len(heading) <= 48 and not re.search(r"[。.!?！？;,，]", heading):
        return heading
    parts = _SENTENCE.split(heading, maxsplit=1)
    if len(parts) == 2 and parts[1]:
        lead = parts[0].rstrip("。.")
        if 4 <= len(lead) <= 20 and not re.search(r"[。.!?！？;,，]", lead):
            return lead
    return ""
