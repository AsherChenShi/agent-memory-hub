"""List formal memory approvals for one Beijing-time reporting interval."""
import argparse
import datetime as dt
from html import escape
import json
import os
from pathlib import Path
import re
import runpy
import tempfile
from zoneinfo import ZoneInfo


ZONE = ZoneInfo("Asia/Shanghai")
APPROVALS = {"create", "merge", "supersede"}
PROPOSAL_ID = re.compile(r"prop_\d{8}T\d{6}_[0-9a-f]+")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
VISIBLE = {"public", "project-public", "local-private"}


def local_time(value):
    stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=ZONE)).astimezone(ZONE)


def event_time(metadata, journal_time=None, committed_at=None):
    if committed_at:
        return local_time(committed_at), "committed_at"
    approved = metadata["approved_at"]
    if not DAY.fullmatch(approved):
        return local_time(approved), "approved_at"
    approval_day = dt.date.fromisoformat(approved)
    if journal_time and journal_time.date() == approval_day:
        created = metadata.get("created_at")
        if not created or local_time(created) <= journal_time:
            return journal_time, "journal_mtime"
    # A date-only entry could have been approved after the day's cutoff.
    next_midnight = dt.datetime.combine(approval_day + dt.timedelta(days=1), dt.time.min, ZONE)
    return next_midnight, "date_only"


def read_file(path):
    if path.is_symlink():
        raise OSError("unexpected symlink")
    return path.read_text(encoding="utf-8")


def collect(root, parse):
    errors, canonical, events, prepared = {}, {}, {}, set()

    def issue(code):
        errors[code] = errors.get(code, 0) + 1

    wiki = root / "wiki"
    if not wiki.is_dir():
        issue("正式记忆库目录不可读")
    for path in sorted(wiki.rglob("prop_*.md")):
        try:
            meta, _ = parse(read_file(path))
            if not meta or meta.get("id") != path.stem:
                raise ValueError()
            canonical[path.stem] = meta
        except (OSError, ValueError):
            issue("正式记忆记录无法核对")

    journals = root / "inbox" / "transactions"
    for path in sorted(journals.glob("prop_*.json")):
        try:
            if path.is_symlink():
                raise OSError()
            with path.open(encoding="utf-8") as file:
                entry = json.load(file)
                mtime = dt.datetime.fromtimestamp(os.fstat(file.fileno()).st_mtime, ZONE)
            if entry.get("operation") not in APPROVALS or entry.get("state") not in {"committed", "prepared"}:
                continue
            for destination, change in entry["files"].items():
                item_path = Path(destination)
                if (not item_path.parts or item_path.parts[0] != "wiki" or ".." in item_path.parts
                        or change.get("before") is not None or not isinstance(change.get("after"), str)):
                    continue
                meta, _ = parse(change["after"])
                ident = meta.get("id")
                if (not isinstance(ident, str) or not PROPOSAL_ID.fullmatch(ident)
                        or item_path.stem != ident or meta.get("status") != "active"):
                    raise ValueError()
                if entry["state"] == "prepared":
                    prepared.add(ident)
                    issue("正式入库审批尚在进行")
                    continue
                when, timing = event_time(meta, mtime, entry.get("committed_at"))
                events[ident] = (when, timing, meta)
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            issue("审批事务无法核对")

    for ident, meta in canonical.items():
        if ident in events or ident in prepared or not meta.get("approved_at"):
            continue
        if meta.get("status") not in {"active", "superseded", "recalled", "stale"}:
            continue
        try:
            plan = meta.get("change_plan") or {}
            if isinstance(plan, str):
                plan = json.loads(plan)
            if plan.get("operation") == "retract":
                continue
            when, timing = event_time(meta)
            events[ident] = (when, timing, meta)
        except (AttributeError, TypeError, ValueError):
            issue("正式记忆入库日期无法核对")
    return events, canonical, errors


def window(root, hub, start, end):
    events, canonical, errors = collect(root, hub["split_frontmatter"])
    public, local, restricted = [], [], 0
    deferred = 0
    for ident, (when, timing, meta) in sorted(events.items(), key=lambda pair: (pair[1][0], pair[0])):
        if not start < when <= end:
            continue
        deferred += timing == "date_only"
        current = canonical.get(ident, meta)
        levels = {meta.get("sensitivity"), current.get("sensitivity")}
        if not levels <= VISIBLE:
            restricted += 1
            continue
        title = current.get("title") or meta.get("title") or ""
        title = re.sub(r"https?://\S+", "[链接]", title, flags=re.IGNORECASE)
        title = " ".join(title.split())
        if not title or hub["secret_scan_text"](title):
            restricted += 1
            continue
        row = {"id": ident, "title": title,
               "approved": meta["approved_at"] if timing == "date_only" else when.isoformat(timespec="seconds"),
               "precision": timing}
        in_scope = all(item.get("sensitivity") == "public" or
                       (item.get("sensitivity") == "project-public" and item.get("project") == "agent-memory")
                       for item in (meta, current))
        (public if in_scope else local).append(row)
    return {"start": start.isoformat(), "end": end.isoformat(),
            "count": len(public) + len(local) + restricted, "public": public,
            "local": local, "restricted": restricted, "date_only": deferred, "coverage": errors}


def local_report(rows, end, directory):
    def save(target):
        body = []
        for row in rows:
            stamp = escape(row["approved"])
            if row["precision"] == "date_only":
                stamp += "（仅有审批日期）"
            body.append(f'<li><strong>{escape(row["title"])}</strong><br><code>{escape(row["id"])}</code> · {stamp}</li>')
        html = (
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            '<title>Agent Memory 正式入库记忆</title>'
            '<style>body{max-width:46rem;margin:3rem auto;padding:0 1rem;font:16px/1.6 system-ui}'
            'li{margin:1rem 0} code{overflow-wrap:anywhere}</style>'
            f'<main><h1>正式入库记忆</h1><p>北京时间 {end:%Y-%m-%d %H:%M} 截止</p>'
            f'<ul>{"".join(body)}</ul></main></html>'
        )
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target, delete=False) as handle:
            handle.write(html)
            temporary = Path(handle.name)
        output = target / f"agent-memory-正式入库-{end:%Y-%m-%d}.html"
        try:
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
        if output.stat().st_mode & 0o077:
            raise OSError("report permissions must be private")
        return str(output)

    try:
        return save(directory), False
    except OSError:
        return save(Path(tempfile.mkdtemp(prefix="agent-memory-approval-"))), True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--after", required=True, type=local_time)
    parser.add_argument("--through", required=True, type=local_time)
    parser.add_argument("--report-directory", required=True, type=Path)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    if args.after >= args.through:
        parser.error("--through must be later than --after")
    root = args.root.resolve()
    hub = runpy.run_path(str(root / "bin" / "agent-memory-mcp"))
    result = window(root, hub, args.after, args.through)
    private = result.pop("local")
    result["local_count"] = len(private)
    if private:
        try:
            result["local_report"], result["temporary_report"] = local_report(private, args.through, args.report_directory)
        except OSError:
            result["coverage"]["本地标题清单无法保存"] = len(private)
    print(json.dumps(result, ensure_ascii=False))
    return 1 if result["coverage"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
