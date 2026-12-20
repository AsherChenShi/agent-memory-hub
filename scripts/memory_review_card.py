"""Structure owner-facing review content without altering stored Markdown."""
import re

from memory_coauthor import sections, proposal_parts, change_plan
from memory_trace import references

CLI_FOOTER = re.compile(
    r"^\s*[-*]\s+(?:Approve|Reject|批准|拒绝|驳回)\s*[:：·]\s*"
    r"`(?:bin/)?agent-memory-cli proposals (?:approve|reject) [^`\n]+`\s*$", re.I
)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
SOURCE_REF = re.compile(
    r"https?://[^\s<>`\]）。，；！？]+|file://[^\s<>`\]）。，；！？]+"
    r"|(?<![\w/:])(?:[.~]?/)?(?:[\w.@+-]+/)+[\w.@+-]+\.[a-zA-Z0-9]{1,10}"
)


def clean_body(text, title, *, trim_footer=False):
    result = []
    fence = None
    for line in text.splitlines():
        if marker := FENCE.match(line):
            run, tail = marker.groups()
            if fence is None:
                fence = run
            elif run.startswith(fence) and not tail.strip():
                fence = None
        if fence is None and line.startswith("# ") and line[2:].strip() == title:
            continue
        result.append((line, fence is None))
    if trim_footer:
        while result and (not result[-1][0].strip() or result[-1][1] and CLI_FOOTER.match(result[-1][0])):
            result.pop()
    return "\n".join(line for line, _ in result).strip()


def proposal_sections(meta, body):
    title = str(meta.get("title") or meta.get("id") or "")
    cleaned = clean_body(body, title, trim_footer=True)
    ordered = list(sections(cleaned))
    summary_at = next(((start, end) for name, start, end in ordered if name == "Summary"), None)
    summary = ""
    if summary_at:
        start, end = summary_at
        boundary = next((position for _, position, _ in ordered if position > start), len(cleaned))
        summary = cleaned[end:boundary].strip()
    detail, _ = proposal_parts(body, meta)
    if detail is None:
        detail_at = next((end for name, _, end in ordered if name == "Detail"), None)
        if detail_at is not None:
            end = next((start for name, start, _ in ordered if start >= detail_at
                        and name in ("Provenance", "Review")), len(cleaned))
            detail = cleaned[detail_at:end]
        else:
            end = next((start for name, start, _ in ordered if name in ("Provenance", "Review")), len(cleaned))
            detail = cleaned[:end]
            if summary_at:
                detail = cleaned[:summary_at[0]] + cleaned[boundary:end]
    return {"summary": summary or str(meta.get("summary") or ""),
            "detail": clean_body(detail, title, trim_footer=True)}


def source_references(meta, body):
    def values(value):
        if isinstance(value, dict):
            ref = next((value.get(key) for key in ("path", "url", "ref", "id")
                        if isinstance(value.get(key), str)), None)
            if ref:
                yield ref
            else:
                for item in value.values():
                    yield from values(item)
        elif isinstance(value, list):
            for item in value:
                yield from values(item)
        elif isinstance(value, str) and value.strip():
            yield value.strip()

    def candidates():
        for key in ("sources", "source_path", "source_url", "evidence_refs"):
            yield from values(meta.get(key))
        for match in SOURCE_REF.finditer(body):
            yield match.group().rstrip(".,;!?)")

    return list(dict.fromkeys(candidates()))[:60]


def replacement_refs(meta):
    refs = references(meta.get("supersedes"))
    try:
        for ident, pin in (change_plan(meta).get("targets") or {}).items():
            refs.append(pin.get("path") or ident)
    except (TypeError, ValueError, AttributeError):
        pass
    return list(dict.fromkeys(refs))


def note_review(meta, body):
    parts = proposal_sections(meta, body)
    return {
        **parts,
        "source_refs": source_references(meta, parts["summary"] + "\n" + parts["detail"]),
        "replacement_refs": replacement_refs(meta),
        "verification": meta.get("verification_kind") or meta.get("verification") or "legacy_unchecked",
    }
