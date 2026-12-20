"""Reauthorize original evidence and render self-contained evidence bundles."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
from html import escape
from io import BytesIO
import json
from pathlib import Path
import re
from textwrap import wrap
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import memory_den as den
import memory_den_query as query
from memory_den_ingest import can_access
from memory_episodes import identifier, local_path, private_write, vault_lock

FORMATS = {"md", "html", "pptx"}
EXPORTS = Path("reports/den-exports")


def _span(conn, mcp, ident, agent, *, project=None):
    identifier(ident)
    rows = query._records(conn, "SELECT d.*, s.span_id, s.seq_no, s.section_path, s.text, s.quote_hash, "
                          "s.locator_json, s.page_no FROM evidence_spans s JOIN den_sources d USING(source_id) "
                          "WHERE s.span_id = ? AND s.project = d.project", (ident,))
    if not rows or (project is not None and rows[0]["project"] != project) or not can_access(mcp, rows[0], agent):
        raise LookupError("DEN evidence is unavailable")
    return rows[0]


def _anchor(row):
    return {"span_id": row["span_id"], "source_id": row["source_id"], "title": row["title"],
            "section_path": row["section_path"], "locator": json.loads(row["locator_json"]),
            "text": row["text"], "quote_hash": row["quote_hash"],
            "hash_valid": den.compute_quote_hash(row["text"]) == row["quote_hash"]}


def span_detail(conn, mcp, ident, *, agent):
    row = _span(conn, mcp, ident, agent)
    payload = _anchor(row)
    neighbors = query._records(conn, """
        SELECT span_id, seq_no, locator_json, text FROM evidence_spans
        WHERE source_id = ? AND project = ? AND section_path = ? AND page_no IS ?
          AND seq_no IN (?, ?) ORDER BY seq_no""",
        (row["source_id"], row["project"], row["section_path"], row["page_no"],
         row["seq_no"] - 1, row["seq_no"] + 1))
    before = after = ""
    position = payload["locator"]
    for other in neighbors:
        # Shared source authorization covers both neighboring spans; no cross-page/section preview.
        coords = json.loads(other["locator_json"])
        text = other["text"]
        if other["seq_no"] < row["seq_no"]:
            overlap = max(0, coords.get("char_end", 0) - position.get("char_start", coords.get("char_end", 0)))
            before = (text[:-overlap] if overlap else text)[-400:]
        else:
            overlap = max(0, position.get("char_end", 0) - coords.get("char_start", position.get("char_end", 0)))
            after = text[overlap:overlap + 400]
    payload["context"] = {"before": before + "\n\n" if before else "", "highlight": payload["text"],
                          "after": "\n\n" + after if after else ""}
    return payload


def card_evidence(conn, mcp, memory_id, *, agent):
    identifier(memory_id)
    cards = query._records(conn, "SELECT * FROM memories WHERE id = ? AND status = 'active'", (memory_id,))
    if len(cards) != 1 or mcp.authorize(cards[0], agent, "read") != "allow":
        raise LookupError("DEN card evidence is unavailable")
    claims = query._records(conn, """SELECT c.*, x.dirty_flag, x.dirty_reason, x.card_revision
        FROM den_card_claims x JOIN memory_claims c USING(claim_id) WHERE x.memory_id = ?
        AND c.project = ? ORDER BY c.claim_id""", (memory_id, cards[0]["project"]))
    revision = sha256(local_path(mcp.ROOT, cards[0]["path"]).read_bytes()).hexdigest()
    visible = []
    counts = Counter()
    for claim in claims:
        pins = list(conn.execute("SELECT span_id, quote_hash_at_compile FROM den_claim_spans WHERE claim_id = ?",
                                 (claim["claim_id"],)))
        status = claim["support_status"]
        if claim["card_revision"] != revision:
            claim.update(dirty_flag=True, dirty_reason="card changed or missing revision")
        refs = []
        if not pins:
            visibility = (json.loads(claim["compiler_meta_json"] or "{}")).get("visibility")
            if status == "stale_dirty" and can_access(mcp, {"project": claim["project"], "visibility": visibility}, agent):
                counts[status] += 1
                visible.append({"claim_id": claim["claim_id"], "statement": "", "support_status": status,
                                "dirty_flag": True, "dirty_reason": claim["dirty_reason"], "span_refs": []})
            continue
        try:
            for sid, pin in pins:
                anchor = _anchor(_span(conn, mcp, sid, agent, project=claim["project"]))
                refs.append({key: anchor[key] for key in ("span_id", "title", "locator", "quote_hash", "hash_valid")}
                            | {"pin_matches": pin == anchor["quote_hash"]})
        except LookupError:
            continue
        if claim["dirty_flag"] or any(not ref["hash_valid"] or not ref["pin_matches"] for ref in refs):
            status = "stale_dirty"
        counts[status] += 1
        visible.append({"claim_id": claim["claim_id"], "statement": claim["statement"], "support_status": status,
                        "dirty_flag": status == "stale_dirty", "dirty_reason": claim["dirty_reason"],
                        "span_refs": refs})
    return {"memory_id": memory_id, "health": dict(counts), "claims": visible}


def checked_bundle(conn, mcp, result, *, project, agent):
    if result.get("project") != project:
        raise ValueError("DEN bundle project mismatch")
    pins = [ref for item in result["items"] for ref in item["span_refs"]]
    pins.extend(ref for item in result["verified_conclusions"] for ref in item["span_refs"])
    pins.extend(ref for chain in result["hop_traces"] for step in chain for ref in step["span_refs"])
    anchors = {}
    for ref in pins:
        ident = ref["span_id"]
        if ident not in anchors:
            anchors[ident] = _anchor(_span(conn, mcp, ident, agent, project=project))
        anchor = anchors[ident]
        if not anchor["hash_valid"] or anchor["quote_hash"] != ref["quote_hash"]:
            raise ValueError("DEN export quote hash changed")
    statuses = Counter()
    for cid, status in conn.execute("""
        SELECT DISTINCT c.claim_id, c.support_status FROM memory_claims c JOIN den_claim_spans USING(claim_id)
        WHERE c.project = ? AND span_id IN (SELECT value FROM json_each(?))""",
        (project, den.json_text(list(anchors)))):
        refs = [row[0] for row in conn.execute("SELECT span_id FROM den_claim_spans WHERE claim_id = ?", (cid,))]
        try:
            for ident in refs:
                _span(conn, mcp, ident, agent, project=project)
        except LookupError:
            continue
        statuses[status] += 1
    return {"question": result["question"], "project": project, "as_of": result["as_of"],
            "anchors": anchors, "claims": result["verified_conclusions"], "traces": result["hop_traces"],
            "coverage": dict(statuses)}


def position(locator):
    parts = []
    if "page_no" in locator:
        parts.append(f"第 {locator['page_no']} 页")
    if "line_start" in locator:
        parts.append(f"第 {locator['line_start']}–{locator.get('line_end', locator['line_start'])} 行")
    if "time_start_ms" in locator:
        parts.append(f"{locator['time_start_ms']}–{locator.get('time_end_ms', locator['time_start_ms'])} ms")
    if "bbox" in locator:
        parts.append("坐标 " + ", ".join(map(str, locator["bbox"])))
    return " · ".join(parts) or "分段锚点"


def _coverage(bundle):
    health = bundle["coverage"]
    return (f"证据覆盖 {len(bundle['anchors'])} 个授权锚点，截至 {bundle['as_of']}。"
            f"脏标 {health.get('stale_dirty', 0)} 条，冲突待审 {health.get('contested', 0)} 条，"
            f"未验证 {health.get('unverified', 0)} 条。"
            "本次检索范围之外的材料未纳入报告。")


def _md_text(value):
    return re.sub(r"([\\`*_{}\[\]()<>#|])", r"\\\1", value)


def markdown(bundle):
    def refs(row):
        return " ".join(f"[^{ref['span_id']}]" for ref in row["span_refs"])

    lines = ["# DEN 证据包", "", _md_text(bundle["question"]), "", _coverage(bundle), "", "## 已验证结论", ""]
    lines += [f"- {_md_text(row['statement'])} {refs(row)}" for row in bundle["claims"]]
    if bundle["traces"]:
        lines += ["", "## 跳转链路", ""]
        for chain in bundle["traces"]:
            lines.append("- " + " → ".join(f"{step['from']} · {step['predicate']} · {step['to']} {refs(step)}" for step in chain))
    lines += ["", "## 证据原文", ""]
    for sid, row in bundle["anchors"].items():
        lines += [f"- {_md_text(row['title'])} {refs({'span_refs': [row]})}", ""]
        text = _md_text(row["text"]).replace("\n", "\n    ")
        lines += [f"[^{sid}]: {_md_text(row['title'])} · {position(row['locator'])} · SHA-256 校验通过 `{row['quote_hash']}`",
                  f"    {text}", ""]
    return "\n".join(lines).encode()


def html(bundle):
    def links(row):
        return " ".join(f'<a href="#{ref["span_id"]}">查看原文 {i + 1}</a>' for i, ref in enumerate(row["span_refs"]))

    source = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
              '<meta name="viewport" content="width=device-width,initial-scale=1">'
              '<title>DEN 证据包</title><style>'
              'body{max-width:68rem;margin:auto;padding:1rem;font:1rem/1.6 system-ui;color:#1d2626}'
              'article{border:1px solid #dce2df;padding:1rem;margin:1rem 0;border-radius:8px}'
              'article:target{border-color:#245953}mark{background:transparent;color:inherit}'
              'article:target mark{background:#fff0b5}blockquote{white-space:pre-wrap;overflow-wrap:anywhere}'
              'a{color:#245953}</style><body><main><h1>DEN 证据包</h1>',
              f"<p>{escape(bundle['question'])}</p><p>{escape(_coverage(bundle))}</p><h2>已验证结论</h2><ul>"]
    source += [f"<li>{escape(row['statement'])} {links(row)}</li>" for row in bundle["claims"]]
    source.append("</ul>")
    for i, chain in enumerate(bundle["traces"], 1):
        source.append(f"<details><summary>链路 {i}（{len(chain)} 步）</summary><ol>")
        source += [f"<li>{escape(step['from'])} → {escape(step['predicate'])} → {escape(step['to'])} {links(step)}</li>"
                   for step in chain]
        source.append("</ol></details>")
    source.append("<h2>证据原文</h2>")
    for sid, row in bundle["anchors"].items():
        source.append(f'<article id="{sid}" tabindex="-1"><h3>{escape(row["title"])}</h3>'
                      f'<p>{escape(position(row["locator"]))} · SHA-256 校验通过</p>'
                      f'<blockquote><mark>{escape(row["text"])}</mark></blockquote></article>')
    source.append("</main></body></html>")
    return "\n".join(source).encode()


A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
XML_UNSAFE = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
for prefix, namespace in (("a", A), ("p", P), ("r", R)):
    ET.register_namespace(prefix, namespace)


def _q(ns, tag):
    return f"{{{ns}}}{tag}"


def _add(parent, ns, tag, **attrs):
    return ET.SubElement(parent, _q(ns, tag), {name: str(value) for name, value in attrs.items()})


def _xml(element):
    return ET.tostring(element, encoding="utf-8", xml_declaration=True)


def _shape(tree, index, text, y, height, size):
    shape = _add(tree, P, "sp")
    nonvisual = _add(shape, P, "nvSpPr")
    _add(nonvisual, P, "cNvPr", id=index, name=f"Text {index}")
    _add(nonvisual, P, "cNvSpPr", txBox=1)
    _add(nonvisual, P, "nvPr")
    props = _add(shape, P, "spPr")
    transform = _add(props, A, "xfrm")
    _add(transform, A, "off", x=500000, y=y)
    _add(transform, A, "ext", cx=11192000, cy=height)
    _add(_add(props, A, "prstGeom", prst="rect"), A, "avLst")
    body = _add(shape, P, "txBody")
    _add(body, A, "bodyPr", wrap="square")
    _add(body, A, "lstStyle")
    for line in text.splitlines() or [""]:
        run = _add(_add(body, A, "p"), A, "r")
        _add(run, A, "rPr", lang="zh-CN", sz=size)
        _add(run, A, "t").text = XML_UNSAFE.sub("", line)


def _slide_root(kind, **attrs):
    root = ET.Element(_q(P, kind), attrs)
    tree = _add(_add(root, P, "cSld"), P, "spTree")
    group = _add(tree, P, "nvGrpSpPr")
    _add(group, P, "cNvPr", id=1, name="")
    _add(group, P, "cNvGrpSpPr")
    _add(group, P, "nvPr")
    _add(tree, P, "grpSpPr")
    return root, tree


def _relationships(*entries):
    root = ET.Element(_q(REL, "Relationships"))
    for ident, category, target in entries:
        _add(root, REL, "Relationship", Id=f"rId{ident}", Type=f"{R}/{category}", Target=target)
    return _xml(root)


def _theme():
    theme = ET.Element(_q(A, "theme"), {"name": "DEN"})
    elements = _add(theme, A, "themeElements")
    colors = _add(elements, A, "clrScheme", name="DEN")
    palette = dict(dk1="1D2626", lt1="FFFFFF", dk2="526062", lt2="EEF0ED", accent1="245953",
                   accent2="775017", accent3="205F42", accent4="8B3540", accent5="546B7C",
                   accent6="74526B", hlink="245953", folHlink="74526B")
    for name, value in palette.items():
        _add(_add(colors, A, name), A, "srgbClr", val=value)
    fonts = _add(elements, A, "fontScheme", name="DEN")
    for role in ("majorFont", "minorFont"):
        font = _add(fonts, A, role)
        for tag, typeface in (("latin", "Aptos"), ("ea", "Microsoft YaHei"), ("cs", "")):
            _add(font, A, tag, typeface=typeface)
    schemes = _add(elements, A, "fmtScheme", name="DEN")
    for name, kind in (("fillStyleLst", "solidFill"), ("lnStyleLst", "ln"),
                       ("effectStyleLst", "effectStyle"), ("bgFillStyleLst", "solidFill")):
        section = _add(schemes, A, name)
        for _ in range(3):
            entry = _add(section, A, kind)
            if kind == "effectStyle":
                _add(entry, A, "effectLst")
                continue
            if kind == "ln":
                entry = _add(entry, A, "solidFill")
            _add(entry, A, "schemeClr", val="phClr")
    return _xml(theme)


def pptx(bundle):
    slides = []
    for row in bundle["claims"]:
        lines = wrap(row["statement"], width=62)
        for start in range(0, len(lines), 12):
            slides.append(("已验证结论", "\n".join(lines[start:start + 12]),
                           " · ".join(ref["span_id"] for ref in row["span_refs"])))
    for row in bundle["anchors"].values():
        body = "\n".join(wrap(row["text"], width=62)[:11])
        slides.append((row["title"], body, f'{position(row["locator"])} · {row["span_id"]}'))
    slides.append(("证据覆盖、脏标与冲突待审", "\n".join(wrap(_coverage(bundle), width=52)),
                   f"DEN · {bundle['project']} · {bundle['as_of']}"))
    paths = {
        "ppt/presentation.xml": "presentation.main",
        "ppt/slideMasters/slideMaster1.xml": "slideMaster",
        "ppt/slideLayouts/slideLayout1.xml": "slideLayout",
        **{f"ppt/slides/slide{i}.xml": "slide" for i in range(1, len(slides) + 1)},
    }
    types = ET.Element(_q(CT, "Types"))
    _add(types, CT, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    _add(types, CT, "Default", Extension="xml", ContentType="application/xml")
    for path, kind in paths.items():
        _add(types, CT, "Override", PartName="/" + path,
             ContentType=f"application/vnd.openxmlformats-officedocument.presentationml.{kind}+xml")
    _add(types, CT, "Override", PartName="/ppt/theme/theme1.xml",
         ContentType="application/vnd.openxmlformats-officedocument.theme+xml")
    presentation = ET.Element(_q(P, "presentation"))
    master_id = _add(_add(presentation, P, "sldMasterIdLst"), P, "sldMasterId", id=2147483648)
    master_id.set(_q(R, "id"), "rId1")
    ids = _add(presentation, P, "sldIdLst")
    for i in range(1, len(slides) + 1):
        _add(ids, P, "sldId", id=255 + i).set(_q(R, "id"), f"rId{i + 1}")
    _add(presentation, P, "sldSz", cx=12192000, cy=6858000)
    _add(presentation, P, "notesSz", cx=6858000, cy=9144000)
    master, _ = _slide_root("sldMaster")
    _add(master, P, "clrMap", bg1="lt1", tx1="dk1", bg2="lt2", tx2="dk2",
         **{name: name for name in ("accent1", "accent2", "accent3", "accent4", "accent5", "accent6", "hlink", "folHlink")})
    _add(_add(master, P, "sldLayoutIdLst"), P, "sldLayoutId", id=2147483649).set(_q(R, "id"), "rId1")
    text_styles = _add(master, P, "txStyles")
    for name in ("titleStyle", "bodyStyle", "otherStyle"):
        _add(text_styles, P, name)
    layout, _ = _slide_root("sldLayout", type="blank", preserve="1")
    _add(_add(layout, P, "clrMapOvr"), A, "masterClrMapping")
    files = {
        "[Content_Types].xml": _xml(types),
        "_rels/.rels": _relationships((1, "officeDocument", "ppt/presentation.xml")),
        "ppt/presentation.xml": _xml(presentation),
        "ppt/_rels/presentation.xml.rels": _relationships((1, "slideMaster", "slideMasters/slideMaster1.xml"),
            *((i + 1, "slide", f"slides/slide{i}.xml") for i in range(1, len(slides) + 1))),
        "ppt/slideMasters/slideMaster1.xml": _xml(master),
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": _relationships(
            (1, "slideLayout", "../slideLayouts/slideLayout1.xml"), (2, "theme", "../theme/theme1.xml")),
        "ppt/slideLayouts/slideLayout1.xml": _xml(layout),
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": _relationships((1, "slideMaster", "../slideMasters/slideMaster1.xml")),
        "ppt/theme/theme1.xml": _theme(),
    }
    for i, (title, body, footer) in enumerate(slides, 1):
        root, tree = _slide_root("sld")
        _shape(tree, 2, title[:105], 300000, 950000, 2450)
        _shape(tree, 3, body, 1400000, 4500000, 1700)
        _shape(tree, 4, footer, 6000000, 750000, 1050)
        _add(_add(root, P, "clrMapOvr"), A, "masterClrMapping")
        files[f"ppt/slides/slide{i}.xml"] = _xml(root)
        files[f"ppt/slides/_rels/slide{i}.xml.rels"] = _relationships((1, "slideLayout", "../slideLayouts/slideLayout1.xml"))
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as package:
        for path, xml in files.items():
            package.writestr(ZipInfo(path), xml, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def export(mcp, *, project, agent, question, format, out=None, local=False):
    if format not in FORMATS:
        raise ValueError("DEN export format must be md, html or pptx")
    mcp.require_agent_access(write=True)
    if mcp.agent_policy(agent, allow_fallback=False).get("write_mode") in (None, "none"):
        raise PermissionError("agent cannot write DEN exports")
    root = mcp.ROOT
    with vault_lock(root), closing(mcp.connect_db()) as conn:
        den.sync_from_disk(conn, root, project=project)
        result = query.query(conn, mcp, question, project=project, agent=agent)
        bundle = checked_bundle(conn, mcp, result, project=project, agent=agent)
        content = {"md": markdown, "html": html, "pptx": pptx}[format](bundle)
        content_hash = sha256(content).hexdigest()
        default = EXPORTS / f"{den.stable_id('evidence', project, question, content_hash)}.{format}"
        if local and out:
            target = Path(out).expanduser().absolute()
        else:
            target = local_path(root, Path(out) if out else default)
            if not target.relative_to(root).is_relative_to(EXPORTS):
                raise PermissionError("MCP DEN exports must stay in reports/den-exports")
        if target.suffix.lower() != "." + format:
            raise ValueError("DEN export file extension must match format")
        if target.is_symlink():
            raise ValueError("DEN export destination cannot be a symbolic link")
        if target.exists():
            if target.read_bytes() != content:
                raise FileExistsError("DEN export destination already exists")
        else:
            private_write(target, content, overwrite=False)
    return {"path": str(target) if local else target.relative_to(root).as_posix(),
            "format": format, "anchors": len(bundle["anchors"]), "sha256": content_hash}
