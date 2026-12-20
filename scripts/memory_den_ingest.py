"""Parse source anchors and publish replayable evidence manifests."""
import datetime as dt
import json
import re
import subprocess
import sys
from bisect import bisect_right
from collections import defaultdict, deque
from contextlib import closing
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path

import memory_den as den
from memory_episodes import (
    harvest_content,
    identifier,
    local_path,
    private_write,
    vault_lock,
)

TOKEN = re.compile(r"[A-Za-z]+|[0-9]{1,3}|[^\s]", re.UNICODE)
HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
SETEXT = re.compile(r"^ {0,3}(=+|-{2,})\s*$")
CLAUSE = re.compile(r"^\s*(?:第[零一二三四五六七八九十百千万0-9]+[章节条款]"
                    r"|(?:Article|Section|Clause)\s+[\dIVXLCDM]+(?:\.\d+)*\b"
                    r"|\d+(?:\.\d+)+(?=\s|[.、:：])|[一二三四五六七八九十]+[、．])", re.I)
PARAGRAPH = re.compile(r"\n[ \t\r]*\n|(?<=[.!?;。！？；])[ \t]+")
TARGET = 246
MAX_INPUT = 64 * 1024 * 1024


def _token_cost(token):
    if token.isascii() and token.isalpha():
        return max(1, (len(token) + 4) // 5)
    return 1 if token.isascii() else 2


def windows(text):
    """Keep paragraphs separate in long, lightly formatted sections."""
    paragraphs = list(re.finditer(r"\n[ \t\r]*\n+", text))
    if not paragraphs or len(text) < 3000 or len(paragraphs) > len(text) / 2400:
        yield from _windows(text)
        return
    previous = 0
    for stop, next_start in [(point.start(), point.end()) for point in paragraphs] + [(len(text), len(text))]:
        yield from ((left + previous, right + previous) for left, right in _windows(text[previous:stop]))
        previous = next_start


def _windows(text):
    """Use natural breaks near the budget and overlap long sentences."""
    tokens = list(TOKEN.finditer(text))
    if not tokens:
        return
    boundaries = [match.start() for match in PARAGRAPH.finditer(text)]
    offsets = [match.start() for match in tokens]
    left = 0
    while left < len(tokens):
        stop, weight = left, 0
        while stop < len(tokens) and weight < TARGET:
            weight += _token_cost(tokens[stop][0])
            stop += 1
        if stop == len(tokens):
            yield offsets[left], tokens[-1].end()
            break
        natural = bisect_right(boundaries, tokens[stop - 1].end()) - 1
        if natural >= 0:
            split = bisect_right(offsets, boundaries[natural])
            if left + (stop - left) * .82 <= split <= stop:
                stop = split
        yield offsets[left], tokens[stop - 1].end()
        # Preserve full quotes across a window boundary, including sentence fragments.
        left = max(left + 1, stop - min(42, (stop - left) // 5))


def _split_text(text, section, locator=None):
    for start, end in windows(text):
        yield {"section_path": section, "locator": locator or {}, "text": text[start:end]}


def _section(stack):
    return " / ".join(label for _, label in stack)


def _heading(stack, level, title):
    while stack and stack[-1][0] >= level:
        stack.pop()
    stack.append((level, title))


def parse_text(text, *, markdown=True):
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    headings = []
    start, clause, fence = 0, "", None

    def emit(stop):
        section = _section(headings)
        if clause:
            section = f"{section} / {clause}" if section else clause
        block = text[offsets[start]:offsets[stop]]
        for left, right in windows(block):
            first, last = offsets[start] + left, offsets[start] + right
            yield {"section_path": section, "text": text[first:last], "locator": {
                "line_start": bisect_right(offsets, first), "line_end": bisect_right(offsets, last - 1),
                "char_start": first, "char_end": last}}

    if markdown and lines and lines[0].strip() == "---":
        start = next((i + 1 for i, line in enumerate(lines[1:], 1) if line.strip() in {"---", "..."}), 0)
    index = start
    while index < len(lines):
        line = lines[index].rstrip("\r\n")
        if markdown and (marker := re.match(r"^\s{0,3}(`{3,}|~{3,})", line)):
            if fence is None:
                fence = marker[1]
            elif marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = None
            index += 1
            continue
        heading = HEADING.match(line) if fence is None else None
        setext = (SETEXT.match(lines[index + 1].rstrip("\r\n"))
                  if markdown and fence is None and index + 1 < len(lines) and line.strip() else None)
        label = CLAUSE.match(line) if fence is None else None
        if heading or setext or label:
            yield from emit(index)
            if heading or setext:
                level = len(heading[1]) if heading else (1 if setext[1][0] == "=" else 2)
                _heading(headings, level, heading[2].strip() if heading else line.strip())
                index += 1 if heading else 2
                start, clause = index, ""
                continue
            start, clause = index, label[0].strip()
        index += 1
    yield from emit(len(lines))


def parse_markdown_or_text(path):
    return list(parse_text(path.read_bytes().decode("utf-8-sig"), markdown=path.suffix.lower() != ".txt"))


class HTMLBlocks(HTMLParser):
    NOISE = frozenset(("nav", "footer", "script", "style", "aside", "head", "noscript", "template", "svg"))
    BLOCK = frozenset(("p", "li", "pre", "blockquote", "tr", "div", "article", "section", "main",
                       "h1", "h2", "h3", "h4", "h5", "h6"))

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.headings, self.parts, self.rows, self.skip = [], [], [], []
        self.tag, self.line = "", 1

    def flush(self):
        text = " ".join("".join(self.parts).split())
        if text:
            if self.tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                _heading(self.headings, int(self.tag[1]), text)
            else:
                self.rows.extend(_split_text(text, _section(self.headings), {
                    "line_start": self.line, "line_end": self.getpos()[0],
                    "block_no": len(self.rows) + 1}))
        self.parts.clear()
        self.tag = ""
        self.line = self.getpos()[0]

    def handle_starttag(self, tag, attrs):
        if tag in self.NOISE:
            self.skip.append(tag)
        elif not self.skip:
            if tag in self.BLOCK and self.tag != "tr":
                self.flush()
                self.tag = tag
            elif tag in {"td", "th"} and self.parts:
                self.parts.append(" | ")
            elif tag == "br":
                self.parts.append(" ")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
        elif tag == self.tag or (tag in self.BLOCK and self.tag != "tr"):
            self.flush()

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def parse_html_text(text):
    parser = HTMLBlocks()
    parser.feed(text)
    parser.close()
    parser.flush()
    return parser.rows


def parse_html(path):
    return parse_html_text(path.read_bytes().decode("utf-8-sig"))


QUARTZ_PDF = """
ObjC.import('Quartz');
function run(argv) {
    const document = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(argv[0]));
    if (!document || document.isNil() || document.isLocked) throw Error('PDF cannot be opened');
    const pages = [];
    for (let i = 0; i < document.pageCount; ++i) {
        pages.push(ObjC.unwrap(document.pageAtIndex(i).string) || '');
    }
    return JSON.stringify(pages);
}
"""


def _pdf_pages(path):
    try:
        from pypdf import PdfReader
    except ImportError:
        if sys.platform != "darwin":
            raise ValueError("Install pypdf or import OCR output via .spans.jsonl") from None
        try:
            result = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", QUARTZ_PDF, str(path)],
                                    capture_output=True, check=True, text=True, encoding="utf-8", timeout=60)
            return json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise ValueError("Quartz could not extract the PDF; use pypdf or .spans.jsonl") from None
    try:
        with path.open("rb") as handle:
            return [page.extract_text() or "" for page in PdfReader(handle).pages]
    except Exception as exc:
        raise ValueError("PDF text extraction failed; use .spans.jsonl if external OCR is needed") from exc


def parse_pdf(path):
    rows = []
    for number, text in enumerate(_pdf_pages(path), 1):
        locator = {"page_no": number}
        if text.strip():
            rows.extend(_split_text(text, "", locator))
        else:
            rows.append({"text": "", "locator": {**locator, "ocr_required": True}})
    return rows


def _text_field(value, name, limit):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError(f"invalid DEN {name}")
    return value


def source_record(project, sid, *, header, path, digest):
    den.project_name(project)
    identifier(sid)
    if header.get("project", project) != project or header.get("source_id", sid) != sid:
        raise ValueError("manifest source/project does not match its destination")
    visibility = header.get("visibility", "project-public")
    rank = header.get("authority_rank", 50)
    if visibility not in den.VISIBILITIES or type(rank) is not int:
        raise ValueError("invalid DEN visibility or authority rank")
    predecessor = header.get("supersedes_source_id")
    return {
        "source_id": sid, "project": project, "visibility": visibility, "authority_rank": rank,
        "title": _text_field(header.get("title", path.stem), "title", 2048),
        "source_path": _text_field(header.get("source_path", path.name), "source_path", 4096),
        "spans_path": (den.BASE / project / f"{sid}.spans.jsonl").as_posix(),
        "modality": _text_field(header.get("modality", "external"), "modality", 64),
        "content_hash": _text_field(header.get("content_hash", digest), "content_hash", 128),
        "effective_date": den.effective_date(header.get("effective_date")),
        "supersedes_source_id": identifier(predecessor) if predecessor is not None else None,
        "updated_at": _text_field(header.get("updated_at", ""), "updated_at", 64),
    }


def _topic(section, title):
    return "/".join(re.findall(r"[^\W_]+", (section or title).casefold(), flags=re.UNICODE))[:180]


def span_record(source, item, seq):
    if item.get("project", source["project"]) != source["project"] or item.get(
            "source_id", source["source_id"]) != source["source_id"]:
        raise ValueError("span belongs to a different source or project")
    position = item.get("locator", item.get("locator_json", {}))
    if isinstance(position, str):
        position = json.loads(position)
    if not isinstance(position, dict):
        raise ValueError("invalid span locator")
    raw_locator = {**position}
    for name in (*den.POSITIONS, "page", "line", "bbox", "ocr_required"):
        if item.get(name) is not None and raw_locator.setdefault(name, item[name]) != item[name]:
            raise ValueError("conflicting DEN span locators")
    locator = den.normalize_locator(raw_locator)
    text = den.clean_text(item["text"])
    if not text and locator.get("ocr_required") is not True:
        raise ValueError("empty evidence span")
    section = item.get("section_path", "")
    if isinstance(section, list) and all(isinstance(level, str) for level in section):
        section = " / ".join(section)
    section = _text_field(section, "section_path", 4096)
    topic = _text_field(item.get("topic_key", _topic(section, "")), "topic_key", 512)
    quote = den.compute_quote_hash(text)
    if item.get("quote_hash", quote) != quote:
        raise ValueError("DEN quote_hash does not match source text")
    return {
        "span_id": identifier(item.get("span_id") or den.stable_id("span", source["source_id"], seq)),
        "source_id": source["source_id"], "project": source["project"], "seq_no": seq,
        **{key: locator.get(key) for key in den.POSITIONS},
        "section_path": section, "text": text, "quote_hash": quote, "locator_json": den.json_text(locator),
        "topic_key": topic, "contextual_prefix": f"{source['title']} | {topic} | {section}",
    }


def validate_evidence(source, spans):
    # Harvest rules block recognizable credentials while allowing technical hashes and identifiers.
    harvest_content(source["title"] + "\n" + source["source_path"])
    for span in spans:
        harvest_content(span["contextual_prefix"] + "\n" + span["text"] + "\n" + span["locator_json"])


def import_spans_jsonl(path, *, project):
    path = Path(path)
    return den.load_manifest(path, project, path.read_text(encoding="utf-8"))


def prepare_document(project, identity, title, text, *, visibility="project-public", modality="txt", origin=None):
    """Prepare an already local document through the same parser used by file import."""
    sid = den.stable_id("src", den.project_name(project), identity)
    source = source_record(project, sid, header={"title": title, "visibility": visibility, "modality": modality,
                                                "source_path": origin or sid},
                           path=Path(sid), digest=sha256(text.encode()).hexdigest())
    spans = [span_record(source, row, seq) for seq, row in enumerate(parse_text(text, markdown=modality == "md"))]
    validate_evidence(source, spans)
    return source, spans


def _preserve_anchors(conn, source, spans):
    previous = conn.execute("SELECT span_id, seq_no, section_path, quote_hash FROM evidence_spans "
                            "WHERE source_id = ? ORDER BY seq_no", (source["source_id"],)).fetchall()
    by_quote, any_section, by_slot, used = defaultdict(deque), defaultdict(deque), {}, set()
    for ident, seq, section, quote in previous:
        by_quote[section, quote].append(ident)
        any_section[quote].append(ident)
        by_slot[section, seq] = ident
    pending = []
    for row in spans:
        matches = by_quote[row["section_path"], row["quote_hash"]]
        if matches:
            row["span_id"] = matches.popleft()
            used.add(row["span_id"])
        else:
            pending.append(row)
    remainder = []
    for row in pending:
        matches = any_section[row["quote_hash"]]
        while matches and matches[0] in used:
            matches.popleft()
        if matches:
            row["span_id"] = matches.popleft()
            used.add(row["span_id"])
        else:
            remainder.append(row)
    for row in remainder:
        ident = by_slot.get((row["section_path"], row["seq_no"]), row["span_id"])
        if ident in used:
            ident = den.stable_id("span", source["source_id"], row["seq_no"], row["quote_hash"])
        row["span_id"] = ident
        used.add(ident)


def can_access(mcp, source, agent, *, action="read"):
    view = {"project": source["project"], "scope": "project", "sensitivity": source["visibility"],
            "status": "active", "agent_visibility": "{}", "path": str(den.BASE / source["project"])}
    return mcp.authorize(view, agent, action) == "allow"


def ingest(mcp, path, *, project, agent="codex", effective_date=None, supersedes=None,
           visibility=None, title=None, authority_rank=None, source_id=None, local=False):
    den.project_name(project)
    mcp.require_agent_access(write=True)
    if not isinstance(agent, str) or mcp.agent_policy(agent).get("write_mode") in {None, "none"}:
        raise PermissionError("agent cannot import DEN sources")
    if not isinstance(path, (str, Path)):
        raise ValueError("DEN import requires a local file path")
    if visibility is not None and visibility not in den.VISIBILITIES:
        raise ValueError("invalid DEN visibility")
    actual_visibility = visibility or "project-public"
    if not local and not can_access(mcp, {"project": project, "visibility": actual_visibility},
                                    agent, action="write"):
        raise PermissionError("DEN source access denied")
    root = mcp.ROOT
    if local:
        path = Path(path).expanduser().resolve()
    else:
        path = local_path(root, Path(path))
        staging = den.BASE / project / "incoming"
        if not path.relative_to(root).is_relative_to(staging):
            raise PermissionError("MCP imports require a file staged in sources/den/<project>/incoming")
    if not path.is_file() or path.stat().st_size > MAX_INPUT:
        raise ValueError("DEN import requires a regular file of at most 64 MiB")
    suffix = path.suffix.lower()
    external = path.name.endswith(".spans.jsonl")
    if not external and suffix not in {".md", ".markdown", ".txt", ".html", ".htm", ".pdf"}:
        raise ValueError("unsupported source format; use MD, TXT, HTML, PDF or .spans.jsonl")
    raw = path.read_bytes()
    if len(raw) > MAX_INPUT:
        raise ValueError("DEN import exceeds 64 MiB")
    origin = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
    header = {"source_path": origin}
    if external:
        original, spans = den.load_manifest(path, project, raw.decode("utf-8"))
        sid = original["source_id"]
        if source_id and source_id != sid:
            raise ValueError("external manifest filename fixes its source ID")
        header = {**original, **header}
    else:
        # A trusted operator may explicitly reuse a source ID after moving the input file.
        sid = source_id or den.stable_id("src", project, str(path))
        header["modality"] = suffix[1:]
        if suffix == ".pdf":
            rows = parse_pdf(path)
            if path.read_bytes() != raw:
                raise ValueError("PDF source changed during extraction")
        elif suffix in {".html", ".htm"}:
            rows = parse_html_text(raw.decode("utf-8-sig"))
        else:
            rows = list(parse_text(raw.decode("utf-8-sig"), markdown=suffix != ".txt"))
    options = {"effective_date": effective_date, "supersedes_source_id": supersedes,
               "visibility": visibility, "title": title, "authority_rank": authority_rank}
    if external and visibility and den.VISIBILITIES.index(visibility) < den.VISIBILITIES.index(header["visibility"]):
        raise PermissionError("cannot lower the visibility of an imported manifest")
    header.update({key: value for key, value in options.items() if value is not None})
    header["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    source = source_record(project, sid, header=header, path=path, digest=sha256(raw).hexdigest())
    rows = spans if external else rows
    spans = [span_record(source, row, seq) for seq, row in enumerate(rows)]
    validate_evidence(source, spans)
    destination = local_path(root, source["spans_path"])

    def check_write(record):
        if not local and not can_access(mcp, record, agent, action="write"):
            raise PermissionError("DEN source access denied")

    with vault_lock(root), closing(mcp.connect_db()) as conn:
        check_write(source)
        den.sync_from_disk(conn, root, project=project)
        conn.row_factory = None
        existing = conn.execute("SELECT project, visibility FROM den_sources WHERE source_id = ?", (sid,)).fetchone()
        if existing:
            if existing[0] != project:
                raise ValueError("source ID belongs to a different project")
            check_write({"project": project, "visibility": existing[1]})
            if not local and den.VISIBILITIES.index(source["visibility"]) < den.VISIBILITIES.index(existing[1]):
                raise PermissionError("cannot lower source visibility from MCP")
        predecessor = source["supersedes_source_id"]
        if predecessor:
            old = conn.execute("SELECT project, visibility FROM den_sources WHERE source_id = ?", (predecessor,)).fetchone()
            if not old or old[0] != project:
                raise ValueError("superseded source must belong to the project")
            check_write({"project": old[0], "visibility": old[1]})
        if not external:
            _preserve_anchors(conn, source, spans)
        old_data = destination.read_bytes() if destination.exists() else None
        # Validate the complete new projection before publishing the atomic disk manifest.
        with den.transaction(conn):
            den.replace_source(conn, source, spans)
            den.apply_supersession(conn, sid, predecessor)
            data = den.manifest(source, spans).encode()
            try:
                private_write(destination, data)
                den._sync_project(conn, root, project)
            except BaseException:
                if old_data is None:
                    destination.unlink(missing_ok=True)
                else:
                    private_write(destination, old_data)
                raise
    needs_ocr = [row["page_no"] for row in spans if json.loads(row["locator_json"]).get("ocr_required")]
    return {"source_id": sid, "project": project, "spans": len(spans), "ocr_required": needs_ocr,
            **({"ocr_import": "Import OCR text via .spans.jsonl"} if needs_ocr else {})}
