"""Derived lexical text. Never edit the evidence or use body terms as output."""
import re
import memory_security as security


def authored(body, ident):
    """Recognize the Hub envelope, including the two commands for this exact ID.

    Input is the normalized Markdown stored in memories.body. A manually written
    Review, a code sample or a mismatched ID is not an approval envelope.
    Keep all conditions, non-duplicate summaries and any appended notes.
    """
    before, sep, tail = body.rpartition(security.GENERATED_REVIEW)
    if not sep:
        return body
    commands = (f"\n- Approve: `agent-memory-cli proposals approve {ident}`"
                f"\n- Reject:  `agent-memory-cli proposals reject {ident} --reason ...`")
    if not tail.startswith(commands) or tail[len(commands):len(commands)+1] not in ("", "\n"):
        return body
    note, provenance, source = before.rpartition(security.GENERATED_PROVENANCE)
    if not provenance:
        return before + tail[len(commands):]
    if not re.fullmatch(
            r"`[^`\n]+` from (?:a session task|the Task Workboard)\.\n- Task: .+", source, re.S):
        return body
    heading, summary_marker, rest = note.partition("\n## Summary\n")
    summary, detail_marker, detail = rest.partition("\n## Detail\n")
    if not (heading.startswith("# ") and "\n" not in heading and summary_marker and detail_marker
            and summary and detail):
        return body
    if summary != detail[:700] and not detail.startswith(summary + "\n## Context & Boundaries\n"):
        detail = summary + "\n" + detail
    return detail + tail[len(commands):]


# Split script boundaries first, so "SQLite并发" contains the English token too.
HAN = r"\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af"
RUNS = re.compile(fr"[{HAN}]+|[^\W_{HAN}]+")
CJK = re.compile(fr"[{HAN}]")


def tokens(text):
    for run in RUNS.findall(text):
        if not CJK.match(run) or len(run) <= 2:
            yield run
        else:
            if len(run) > 3:
                yield run  # exact phrase for legacy readers of the shared index
            for size in (3, 2):
                for start in range(len(run) - size + 1):
                    yield run[start:start + size]


def indexed(text):
    return " ".join(tokens(text)) if CJK.search(text) else text
