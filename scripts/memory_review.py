"""Advisory, project-scoped recall and comparison. No approval decisions."""

import json
import posixpath
import re
import sqlite3
import unicodedata

from memory_episodes import clean_content
from memory_similarity import ContentSimilarity, cleaned_text, compatible_projects, known_project
from memory_topics import REVIEW_TOPICS, topic_hints

SCOPE_FIELDS = ("subject", "value", "version_axis", "version")
VERSION = r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){0,2}"
RANGE = re.compile(rf"\[({VERSION})?,\s*({VERSION})?\)")
TOKENS = re.compile(r"[a-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff]+")
MEMORY_LINK = re.compile(r"\]\(([^\s()#]+\.md)(?:#[^)]+)?\)")
# Vocabulary bridges for general engineering usage. They create candidates,
# never assert equivalence or determine whether a claim can be approved.
ALIASES = (
    ("回滚", "回退版本", "rollback", "roll back", "revert deployment"),
    ("重试", "再尝试", "retry", "re-attempt"),
    ("超时", "等待上限", "timeout", "time limit", "deadline"),
    ("构建", "打包", "build", "compile"),
    ("缓存", "高速暂存", "cache", "memoization"),
    ("限流", "请求节流", "rate limit", "throttle"),
    ("依赖锁定", "锁文件", "lockfile", "lock file"),
    ("日志", "运行记录", "logging", "log file"),
    ("离线", "断网", "offline", "network unavailable"),
    ("用例", "回归检查", "test suite", "regression tests"),
    ("并发", "同时执行", "concurrency", "parallel"),
    ("清理", "移除残留", "cleanup", "garbage collection"),
    ("只读", "禁止修改", "read only", "readonly"),
    ("环境变量", "env var", "environment variable"),
    ("重定向", "转跳", "redirect", "redirection"),
    ("签名校验", "验签", "signature verification", "verify signature"),
    ("依赖安装", "安装依赖", "install dependencies", "dependency installation"),
    ("全量", "完整重建", "full rebuild", "rebuild everything"),
    ("增量", "仅新增", "incremental", "delta only"),
    ("快照", "状态副本", "snapshot", "state capture"),
)


def _normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


_ALIAS_PATTERNS = tuple(
    re.compile("|".join(
        re.escape(term) if not term.isascii() else rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])"
        for term in group
    ))
    for group in ALIASES
)


def scope_schema(strict=False):
    return {
        "type": ["object", "null"],
        "additionalProperties": False,
        "properties": {key: {"type": ["string", "null"], "maxLength": 160} for key in SCOPE_FIELDS},
        "required": list(SCOPE_FIELDS) if strict else ["subject"],
        "description": (
            "Optional single-valued subject and exact observed value. Version axis names the "
            "versioned project or component; use numeric exact versions, half-open [min,max) "
            "ranges or * only for explicitly all versions. Omit unknown fields."
        ),
    }


def _version(value):
    if not re.fullmatch(VERSION, value):
        raise ValueError("version must be a numeric release with at most three components")
    parts = tuple(map(int, value.split(".")))
    return parts + (0,) * (3 - len(parts))


def _interval(expression):
    if expression == "*":
        return None, None, False
    if match := RANGE.fullmatch(expression):
        start = _version(match[1]) if match[1] else None
        end = _version(match[2]) if match[2] else None
        if (start is None and end is None) or (start is not None and end is not None and start >= end):
            raise ValueError("empty or inverted version range")
        return start, end, False
    point = _version(expression)
    return point, point, True


def validate_scope(value):
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) - set(SCOPE_FIELDS):
        raise ValueError("invalid review_scope fields")
    clean = {}
    for key, field in value.items():
        if field is None or field == "":
            continue
        if not isinstance(field, str) or len(field) > 160 or not field.strip() or len(field.splitlines()) != 1:
            raise ValueError("invalid review_scope field: " + key)
        clean[key] = clean_content(field.strip())
    if not clean or not clean.get("subject"):
        raise ValueError("review_scope requires a subject")
    if clean.get("version"):
        if not clean.get("version_axis"):
            raise ValueError("a version expression requires version_axis")
        _interval(clean["version"])
    return clean


def read_scope(value):
    # Older Markdown may have no structured data or a value from a newer schema.
    # A bad legacy value supplies no comparability and must not make a read fail.
    try:
        return validate_scope(value)
    except ValueError:
        return {}


def describe_scope(record):
    project = record.get("project") or ""
    return {
        "project": project or None,
        "scope": "project" if project else (
            "global" if record.get("scope") == "global" else "unknown"
        ),
        **read_scope(record.get("review_scope")),
    }


def scope_relation(left, right):
    if left["project"] and right["project"] and left["project"] != right["project"]:
        return "disjoint"
    if "unknown" in (left["scope"], right["scope"]):
        return "unknown"
    if not left.get("version") or not right.get("version"):
        return "unknown"
    if _normalize(left["version_axis"]) != _normalize(right["version_axis"]):
        return "unknown"
    a_start, a_end, a_point = _interval(left["version"])
    b_start, b_end, b_point = _interval(right["version"])
    if a_end is not None and b_start is not None and (
        a_end < b_start or (a_end == b_start and not a_point)
    ):
        return "disjoint"
    if b_end is not None and a_start is not None and (
        b_end < a_start or (b_end == a_start and not b_point)
    ):
        return "disjoint"
    return "overlap"


def relationship(left, right, same_subject):
    overlap = scope_relation(left, right)
    if not same_subject:
        return "related", overlap
    if overlap == "disjoint":
        return "different_scope", overlap
    if overlap == "unknown" or "value" not in left or "value" not in right:
        return "needs_review", overlap
    relation = "same_value" if left["value"] == right["value"] else "possible_conflict"
    return relation, overlap


def _features(text, length):
    text = _normalize(text[:length])
    words = set()
    grams = set()
    for token in TOKENS.findall(text):
        if token.isascii():
            if len(token) > 1 and token not in {"the", "for", "and", "with", "from", "use", "uses", "this"}:
                words.add(token)
        else:
            grams.update(token[index:index + 2] for index in range(len(token) - 1))
    aliases = {index for index, pattern in enumerate(_ALIAS_PATTERNS) if pattern.search(text)}
    return words, grams, aliases


def _agreement(left, right):
    return len(left & right) / len(left | right) if left and right else 0.0


def active_pool(conn, mcp, project, agent, remote_sensitivities=None, *, include_body=False):
    """Access filter before scoring; the result stays within the caller's project."""
    for row in conn.execute(
        """SELECT m.*, f.file_hash FROM memories m JOIN files f USING (path)
           WHERE m.status = 'active'
             AND ((? != '' AND m.project = ?) OR (m.scope = 'global' AND coalesce(m.project, '') = ''))
           ORDER BY m.updated_at DESC, m.path""", (project, project)
    ):
        if remote_sensitivities is not None and row["sensitivity"] not in remote_sensitivities:
            continue
        if mcp.authorize(row, agent) != "allow":
            continue
        evidence = json.loads(row["evidence_meta"] or "{}")
        yield {"id": row["id"], "path": row["path"], "title": row["title"],
               "type": row["type"], "project": row["project"], "scope": row["scope"],
               "summary": row["summary"], "review_scope": evidence.get("review_scope"),
               "file_hash": row["file_hash"],
               **({"body": row["body"]} if include_body else {}),
               **{key: evidence[key] for key in ("topic_key", "valid_from", "valid_until") if key in evidence}}


def proposal_pool(conn, mcp, project, agent):
    return [item for item in active_pool(conn, mcp, known_project(project), agent, include_body=True)
            if item["path"].startswith(("wiki/", "profile/", "agents/", "projects/"))]


def local_review_pool(conn, mcp, notes_by_path, agent):
    """Comparison in the local owner view, including reference-only notes."""
    for row in conn.execute("SELECT * FROM memories WHERE status IN ('active', 'proposed') ORDER BY path"):
        note = notes_by_path.get(row["path"])
        if note is None or row["sensitivity"] == "secret" or mcp.authorize(row, agent) == "deny":
            continue
        yield {**note.meta, **{key: row[key] for key in ("id", "path", "title", "type", "summary", "body", "status")}}


def review_links(item):
    parent = posixpath.dirname(item.get("path", ""))
    body = cleaned_text(item.get("body"), item.get("title") or "", keep_refs=True, ident=item.get("id"))
    return {posixpath.normpath(posixpath.join(parent, ref)) for ref in MEMORY_LINK.findall(body)}


def rank_similar(pool, source, *, limit=3, include_subject=False, review=False, pending=False):
    """Rank actual content matches, optionally including explicit comparison subjects."""
    if review:
        source = {**source, "project": known_project(source.get("project"))}
        pool = [{**item, "project": known_project(item.get("project"))} for item in pool]
    pool = [item for item in pool if item["id"] != source.get("id")
            and compatible_projects(source, item)]
    if not pool:
        return []
    query = {**source, "path": ""}
    compare = ContentSimilarity([query, *pool], review=review)
    links = review_links(source) if review and not pending else set()
    source_scope = describe_scope({**source, "project": known_project(source.get("project"))})
    subject = _normalize(source_scope.get("subject", ""))
    ranked = []
    for item in pool:
        same_project = bool(source.get("project") and source["project"] == item.get("project"))
        score = (compare.review_score("", item["path"], pending=pending, same_project=same_project) if review
                 else compare.score("", item["path"]))
        linked = item["path"] in links
        scope = describe_scope({**item, "project": known_project(item.get("project"))})
        same_subject = bool(subject and subject == _normalize(scope.get("subject", "")))
        relation, overlap = relationship(source_scope, scope, same_subject)
        subject_match = include_subject and same_subject and (not pending or overlap != "disjoint")
        if not (score or linked or subject_match):
            continue
        candidate = {key: item[key] for key in ("id", "path", "type", "title")}
        candidate.update(scope=scope, relation=relation, scope_overlap=overlap,
                         signals=[name for name, present in (("content", score), ("reference", linked),
                                                            ("subject", same_subject))
                                  if present])
        ranked.append((max(score, .5 if linked else 0), candidate))
    ranked.sort(key=lambda entry: (-entry[0], entry[1]["path"]))
    return [candidate for _, candidate in ranked[:limit]]


def fts_matches(conn, mcp, queries, eligible_ids):
    hits = set()
    for query in queries:
        terms = mcp.safe_fts_query(query)
        if terms:
            try:
                hits.update(row[0] for row in conn.execute(
                    "SELECT memory_id FROM memory_fts WHERE memory_fts MATCH ?", (terms,)
                ) if row[0] in eligible_ids)
            except sqlite3.OperationalError as exc:
                # FTS also interprets bare operators (e.g. OR) as syntax.
                if 'fts5: syntax error' not in str(exc):
                    raise
    return hits


def rank_candidates(conn, mcp, pool, queries, source=None, limit=10, *, expand=True, min_score=0,
                    provenance=None):
    source = describe_scope(source or {})
    # Bound work per call and keep different evidence events separate for ranking.
    queries = [query[:1600] for query in queries if query.strip()]
    inputs = [_features(query, 1600) for query in queries]
    titles = {_normalize(query).strip() for query in queries}
    hits = fts_matches(conn, mcp, queries, {item["id"] for item in pool}) if conn is not None else set()
    query_topics = {topic for query in queries for topic in topic_hints(query)} if expand else set()
    source_subject = _normalize(source.get("subject", ""))
    if expand and source_subject in REVIEW_TOPICS:
        query_topics.add(source_subject)
    ranked = []
    for item in pool:
        scope = describe_scope(item)
        item_subject = _normalize(scope.get("subject", ""))
        same_subject = bool(source_subject and source_subject == item_subject)
        exact_title = _normalize(item["title"] or "").strip() in titles
        words, grams, aliases = _features(" ".join((item["title"] or "", item["summary"] or "")), 900)
        text_score, signals = 0.0, []
        for query_words, query_grams, query_aliases in inputs:
            measures = {
                "terms": _agreement(query_words, words),
                "chinese_bigrams": _agreement(query_grams, grams),
                "alias": _agreement(query_aliases, aliases),
            }
            score = measures["terms"] + 1.2 * measures["chinese_bigrams"] + 1.4 * measures["alias"]
            if score > text_score:
                text_score, signals = score, [name for name, amount in measures.items() if amount]
        if item["id"] in hits:
            text_score += 0.12
            signals.append("fts5")
        if exact_title:
            text_score += 2
            signals.append("exact_title")
        if same_subject:
            text_score += 4
            signals.append("subject")
        shared_topics = set()
        if query_topics and not (source_subject and item_subject):
            candidate_text = "\n".join((item["title"] or "", item["summary"] or ""))[:900]
            candidate_topics = topic_hints(candidate_text)
            if item_subject in REVIEW_TOPICS:
                candidate_topics.add(item_subject)
            shared_topics = query_topics & candidate_topics
            if shared_topics:
                # A shared topic can admit a candidate with weak text overlap.
                # Preserve stronger lexical scores and do not infer agreement.
                text_score = max(text_score, 0.5)
                signals.append("topic")
        if not signals:
            continue
        relation, overlap = relationship(source, scope, same_subject)
        if overlap == "overlap":
            text_score += 0.15
        if text_score < min_score:
            continue
        candidate = {
            "id": item["id"], "path": item["path"], "type": item["type"],
            "title": item["title"], "scope": scope, "relation": relation,
            "scope_overlap": overlap, "signals": signals,
        }
        if shared_topics:
            candidate["topics"] = sorted(shared_topics)
        ranked.append((text_score, candidate))
    ranked.sort(key=lambda entry: (-entry[0], entry[1]["path"]))
    matches = [entry for _, entry in ranked[:limit]]
    if provenance is not None:
        for candidate in matches:
            candidate["distinct_root_evidence_count"] = len(provenance.resolve("memory:" + candidate["id"]))
    return matches
