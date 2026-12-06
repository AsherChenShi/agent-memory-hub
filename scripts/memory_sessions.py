"""Local session checkpoint streams and legacy snapshot recall."""

from dataclasses import dataclass
from datetime import datetime, timezone
import memory_runtime_lock as fcntl
import hashlib
import json
from pathlib import Path
import re

from memory_episodes import local_path, private_write


DEFAULT_MAX_BYTES = 2400
DIRECTORY = "reports/sessions"
HEADER = "# Session checkpoints\n\n"
ENTRY_PREFIX = "<!-- session checkpoint "
ENTRY_MARKER = re.compile(r"^" + re.escape(ENTRY_PREFIX) + r"(\{[^\n]*\}) -->\n", re.MULTILINE)
THREE_LINES = (("decided", "Decided"), ("rejected", "Rejected"), ("next_files", "Next files"))


@dataclass
class Entry:
    meta: dict
    body: str
    serialized: str


def project_for(args, detect_project):
    if args.project is not None:
        return args.project.strip()
    return (detect_project(args.cwd) or "") if args.cwd is not None else ""


def stream_slug(project, scope):
    kind, key = ("project", project) if project else ("scope", scope)
    slug = re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")[:50] or "default"
    digest = hashlib.sha256(f"{kind}:{key}".encode("utf-8")).hexdigest()[:16]
    return f"{slug}-{digest}"


def make_entry(args, ts, project, scope):
    agent = (args.agent or "").strip()
    stamp = ts.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    meta = {
        "id": f"session_{stamp}", "created_at": ts.isoformat(timespec="microseconds"),
        "project": project, "scope": scope, "agent": agent,
    }
    if not project and args.cwd is not None:
        meta["cwd"] = str(Path(args.cwd).expanduser().resolve())
    threads, next_steps = args.thread or [], args.next or []
    compact = [" ".join((getattr(args, field) or "").splitlines()).strip() for field, _ in THREE_LINES]
    lines = [f"# Session checkpoint — {ts:%Y-%m-%d %H:%M:%S %z}", ""]
    if scope:
        lines.extend([f"**Scope:** {scope}", ""])
    if agent:
        lines.extend([f"**Agent:** {agent}", ""])
    if any(compact):
        lines.extend([f"- {label}: {value or '(none)'}"
                      for (_, label), value in zip(THREE_LINES, compact)])
        lines.append("")
    if threads or next_steps or not any(compact):
        lines.extend(["## Open threads", *[f"- {item}" for item in threads or ["(none)"]], "",
                      "## Next steps", *[f"- {item}" for item in next_steps or ["(none)"]], ""])
    if args.note:
        lines.extend(["## Notes", "", args.note])
    body = "\n".join(lines).rstrip()
    # Keep a literal marker in user-authored Markdown from becoming a new entry.
    body = re.sub(r"^" + re.escape(ENTRY_PREFIX), "&lt;" + ENTRY_PREFIX[1:], body, flags=re.MULTILINE)
    metadata = json.dumps(meta, ensure_ascii=False).replace("--", r"\u002d\u002d").replace(">", r"\u003e")
    return Entry(meta, body, f"{ENTRY_PREFIX}{metadata} -->\n{body}\n\n")


def rolling_entries(text):
    markers = list(ENTRY_MARKER.finditer(text))
    if not markers or text[:markers[0].start()] != HEADER:
        raise ValueError("invalid rolling checkpoint format")
    for i, marker in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(text)
        yield Entry(json.loads(marker[1]), text[marker.end():end].strip(), text[marker.start():end])


def keep_newest(entries, max_bytes):
    kept, size = [], 0
    for text in reversed(entries):
        length = len(text.encode("utf-8"))
        if kept and size + length > max_bytes:
            break
        kept.append(text)
        size += length
    return "".join(reversed(kept)), size


def checkpoint(root, args, detect_project):
    content = [*(args.thread or []), *(args.next or []), args.note,
               *(getattr(args, field) for field, _ in THREE_LINES)]
    if not any(value and value.strip() for value in content):
        raise ValueError("add checkpoint content with --thread, --next, --note, --decided, --rejected, or --next-files")
    project, scope = project_for(args, detect_project), (args.scope or "").strip()
    slug = stream_slug(project, scope)
    path = local_path(root, f"{DIRECTORY}/rolling_{slug}.md")
    lock = local_path(root, f"{DIRECTORY}/.checkpoint.lock")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with lock.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        ts = datetime.now().astimezone()
        entry = make_entry(args, ts, project, scope)
        previous = path.read_bytes().decode("utf-8") if path.exists() else ""
        existing = previous.removeprefix(HEADER)
        combined = existing + entry.serialized
        combined_size = len(combined.encode("utf-8"))
        over_budget = combined_size > args.max_bytes
        archive = None
        if previous and (args.replace or over_budget):
            stamp = entry.meta["id"].removeprefix("session_")
            archive = local_path(root, f"{DIRECTORY}/archive_{slug}_{stamp}.md")
            private_write(archive, previous, overwrite=False)
        if args.replace:
            active = entry.serialized
            size = len(active.encode("utf-8"))
        elif over_budget:
            entries = [item.serialized for item in rolling_entries(previous)] if previous else []
            active, size = keep_newest([*entries, entry.serialized], args.max_bytes)
        else:
            active, size = combined, combined_size
        # Publish atomically. An ordinary append preserves every earlier byte;
        # rotation publishes only after the full previous state is archived.
        private_write(path, HEADER + active)

    result = {
        **entry.meta, "path": path.relative_to(root).as_posix(),
        "open_threads": len(args.thread or []), "next_steps": len(args.next or []),
        "rotated": archive is not None, "entries_bytes": size, "max_bytes": args.max_bytes,
    }
    if archive:
        result["archive_path"] = archive.relative_to(root).as_posix()
    if (over_budget and not args.replace) or size > args.max_bytes:
        budget = f"{args.max_bytes:,}-byte"
        if args.max_bytes == DEFAULT_MAX_BYTES:
            budget += " (~800 Chinese characters)"
        hint = f"Reached the {budget} checkpoint budget."
        if size > args.max_bytes:
            hint += " The newest entry alone exceeds the budget and was kept in full."
        result["hint"] = hint
    return result


def resume(root, args, mcp):
    filters = {}
    if args.project is not None or args.cwd is not None:
        filters["project"] = project_for(args, mcp.detect_project)
        if args.project is None and not filters["project"]:
            filters["cwd"] = str(Path(args.cwd).expanduser().resolve())
    if args.scope is not None:
        filters["scope"] = args.scope.strip()
    if args.agent is not None:
        filters["agent"] = args.agent.strip()

    def matches(entry):
        return all((entry.meta.get(key) or "") == value for key, value in filters.items())

    directory = local_path(root, DIRECTORY)
    latest = None
    for path in directory.glob("*.md"):
        if path.is_symlink() or not path.is_file():
            continue
        if path.name.startswith("rolling_"):
            entries = rolling_entries(path.read_bytes().decode("utf-8"))
        elif path.name.startswith("session_"):
            meta, body = mcp.split_frontmatter(path.read_text(encoding="utf-8"))
            entries = [Entry(meta, body.strip(), "")]
        else:
            continue
        kept = [entry for entry in entries if matches(entry)]
        if not kept:
            continue
        entry = kept[-1]
        try:
            timestamp = datetime.fromisoformat(entry.meta["created_at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            timestamp = path.stat().st_mtime
        order = (timestamp, path.name)
        if latest is None or order > latest[0]:
            latest = (order, {
                "id": entry.meta.get("id"), "created_at": entry.meta.get("created_at"),
                "scope": entry.meta.get("scope"), "project": entry.meta.get("project") or "",
                "agent": entry.meta.get("agent") or "", "path": path.relative_to(root).as_posix(),
                "body": "\n\n".join(item.body for item in kept),
            })
    return latest[1] if latest else None
