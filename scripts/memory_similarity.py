"""Precision-first comparison of authored memory content."""

from collections import Counter
from math import fsum, log, sqrt
import re
import unicodedata


FRONTMATTER = re.compile(r"\A\s*---[ \t]*\n(?=[\w-]+[ \t]*:).*?^---[ \t]*(?:\n|$)", re.M | re.S)
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
FOOTERS = frozenset(("context & boundaries", "lineage", "provenance", "evidence", "review",
                     "review status", "review notes", "rejection", "source", "source url"))
WRAPPERS = frozenset(("summary", "detail", "key points", "knowledge node", "摘要", "详情"))
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
APPROVAL = re.compile(r"`?(?:bin/)?agent-memory-cli[ \t]+proposals[ \t]+(?:approve|reject)[ \t]+"
                      r"(?:prop_[\w-]+|<[^>\n]+>)(?:[ \t]+--reason[^`\n]*)?`?", re.I)
APPROVAL_LABEL = re.compile(r"^\s*(?:[-*]\s+)?(?:approve|reject|批准|拒绝|驳回)\s*[:：·]\s*$", re.I)
SOURCE_LINE = re.compile(r"^\s*(?:[-*]\s+)?(?:source(?: url)?|来源|原文链接)\s*[:：]", re.I)
LINK = re.compile(r"!?\[([^]\n]*)\]\([^)\n]*\)")
REFERENCE = re.compile(r"(?:https?|file)://[^\s<>`)]+|\b(?:prop|src)_[\w-]+|"
                       r"(?<!\w)(?:~/|(?:\.\.?/)+|/(?:Users|home)/)[^\s<>`，。)]+", re.I)
TOKENS = re.compile(r"[a-z][a-z0-9]*(?:[-._][a-z0-9]+)*|[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af]+")
STOP = frozenset(
    "a about after all also am an and any are as at be been before being but by can could did do does for "
    "from had has have how i if in into is it its later may me must my no not of on only or our please "
    "should so than that the their them then there these they this those to under until use used uses "
    "using was we were what when which while will with would you your detail summary provenance prop "
    "source sources task wiki inbox md 的是 以及 和相 相关 进行 使用 用于 根据 可以 需要 通过 对于 当前 "
    "同时 如果 是否 结果 问题 方式 内容 工作 之后 之前 其他 用户 实际 检查 独立 执行 数据 同步 补充 "
    "验收 作为 结合 记录 更新 主要 可能 条件 一次 一个".split()
)
GENERIC = frozenset("ai agent cli code project review process workflow model memory system".split())
CJK_GENERIC = re.compile(r"证据边界|核验|验证|流程|项目|系统|模型|审核|审阅|评审")
ENGLISH_PHRASE = re.compile(r"(?=\b([a-z][a-z0-9]*(?:[-._][a-z0-9]+)*) +"
                            r"([a-z][a-z0-9]*(?:[-._][a-z0-9]+)*)\b)")
MIN_SHARED_INFORMATION = 1.8
TITLE_THRESHOLD = .30
CONTENT_THRESHOLD = .23
ANCHORED_CONTENT_THRESHOLD = .06


def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


def known_project(value):
    project = str(value or "").strip()
    return "" if project.casefold() == "unknown" else project


def compatible_projects(left, right):
    a, b = known_project(left.get("project")), known_project(right.get("project"))
    return not (a and b and a != b)


def cleaned_text(text, title="", *, keep_refs=False):
    """Keep headings and prose that describe the subject, with link labels only."""
    text = FRONTMATTER.sub("", (text or "").replace("\r\n", "\n"), count=1)
    lines, fence = [], None
    title = normalize(title).strip()
    for line in text.splitlines():
        if marker := FENCE.match(line):
            run, tail = marker.groups()
            if fence is None:
                fence = run
            elif run.startswith(fence) and not tail.strip():
                fence = None
            continue
        if heading := HEADING.match(line):
            level, label = heading.groups()
            name = normalize(label).strip()
            if fence is None and len(level) <= 2 and name in FOOTERS:
                break
            if name == title or name in WRAPPERS:
                continue
            line = label
        if SOURCE_LINE.match(line):
            continue
        clean = APPROVAL.sub(" ", line)
        if APPROVAL_LABEL.match(clean):
            continue
        if not keep_refs:
            clean = REFERENCE.sub(" ", LINK.sub(r"\1", clean))
        if clean := clean.strip():
            lines.append(clean)
    return "\n".join(dict.fromkeys(lines))


def content_parts(item):
    title = str(item.get("title") or "")
    return (cleaned_text(title),
            cleaned_text(item.get("body"), title) or cleaned_text(item.get("summary"), title))


def focus_terms(item, title, body):
    authored = item.get("body") or ""
    summary = re.search(r"^#{1,6}[ \t]+(?:Summary|摘要)[ \t]*\n", authored, re.M | re.I)
    lead = (re.split(r"^#{1,6}[ \t]+(?:Detail|详情|Provenance|Review)[ \t]*$", authored[summary.end():],
                     maxsplit=1, flags=re.M | re.I)[0] if summary
            else item.get("summary") or body.split("\n", 1)[0])
    return terms(title + "\n" + cleaned_text(lead)[:420] + "\n" +
                 cleaned_text(str(item.get("applies_when") or ""))[:300])


def terms(text):
    text = CJK_GENERIC.sub(" ", normalize(text))
    features = set()
    for token in TOKENS.findall(text):
        if token.isascii():
            if len(token) >= 2 and token not in STOP:
                features.add(token)
        else:
            for size in (2, 3):
                for index in range(len(token) - size + 1):
                    term = token[index:index + size]
                    if term not in STOP and (size == 2 or not any(term[i:i + 2] in STOP for i in (0, 1))):
                        features.add(term)
    for left, right in ENGLISH_PHRASE.findall(text):
        if left != right and all(len(word) > 1 and word in features and word not in GENERIC for word in (left, right)):
            features.add(f"{left} {right}")
    return features


def informativeness(term):
    if term in GENERIC:
        return .25
    if " " in term:
        return 1.5
    return .55 if not term.isascii() and len(term) == 2 else 1.0


class ContentSimilarity:
    """Weighted cosine over binary terms, without metadata or FTS score floors."""

    def __init__(self, items, *, review=False):
        self.features = {}
        self.focus = {}
        frequency = Counter()
        for item in items:
            title, body = content_parts(item)
            heading = terms(title[:500])
            content = heading | terms(body[:2800])
            self.features[item["path"]] = (heading, content)
            if review:
                self.focus[item["path"]] = focus_terms(item, title, body)
            frequency.update(content | self.focus.get(item["path"], set()))
        self.weights = {term: informativeness(term) * (1 + .5 * log((1 + len(items)) / (1 + count)))
                        for term, count in frequency.items()}

    def cosine(self, left, right):
        shared = left & right
        # A single identifier or incidental Chinese word cannot qualify a pair.
        if fsum(map(informativeness, shared)) < MIN_SHARED_INFORMATION:
            return 0.0
        def mass(tokens):
            return fsum(self.weights[term] for term in tokens)
        return mass(shared) / sqrt(mass(left) * mass(right))

    def score(self, left_path, right_path):
        left_title, left_content = self.features[left_path]
        right_title, right_content = self.features[right_path]
        title = self.cosine(left_title, right_title)
        content = self.cosine(left_content, right_content)
        if title >= TITLE_THRESHOLD or content >= CONTENT_THRESHOLD:
            return max(title, content)
        if content >= ANCHORED_CONTENT_THRESHOLD:
            # A specific phrase on both cards can survive dilution in a long
            # body when it also anchors both titles (e.g. git commit / Git).
            shared_titles = left_title & right_title
            for phrase in (left_title | right_title) & left_content & right_content:
                if " " in phrase and shared_titles.intersection(phrase.split()):
                    return content
        return 0.0

    def review_score(self, left_path, right_path, *, pending=False, same_project=False):
        left_title, left_body = self.features[left_path]
        right_title, right_body = self.features[right_path]
        left_focus, right_focus = self.focus[left_path], self.focus[right_path]
        title = self.cosine(left_title, right_title)
        focus = self.cosine(left_focus, right_focus)
        body = self.cosine(left_body, right_body)
        anchor = max(self.cosine(left_title, right_focus), self.cosine(right_title, left_focus))
        # Same primary identifier plus independently shared substantive prose.
        named = {term for term in left_title & right_title
                 if term.isascii() and informativeness(term) >= 1 and len(term) >= 3}
        if pending:
            return max(title, focus, body) if (
                title >= .43 or (focus >= .23 and body >= .12)
                or (same_project and (title >= .18 or named) and body >= .055)
            ) else 0.0
        baseline = self.score(left_path, right_path)
        if (focus >= .12 and body >= .09 and (anchor >= .08 or body >= .17)
                or title >= .075 and focus >= .08 and body >= .12):
            return max(baseline, focus)
        return baseline
