"""Private context-pack audit log and local traceback queries."""
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import memory_runtime_lock as fcntl
from graphlib import CycleError, TopologicalSorter
import hashlib
import json
import os
import sqlite3
import stat
import subprocess

from memory_episodes import safe_path

TERMINAL_STATUSES = {"superseded", "recalled", "rejected"}


@contextmanager
def open_pack_log(root, *, append=False, filename="packs.ndjson"):
    directory = root / "logs"
    if append:
        directory.mkdir(mode=0o700, exist_ok=True)
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND if append else os.O_RDONLY
    if os.name == "nt":
        path = directory / filename
        if path.resolve() != root.resolve() / "logs" / filename:
            raise ValueError("pack audit log cannot use symbolic links")
        fd = os.open(path, flags | os.O_BINARY, 0o600)
    else:
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(filename, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
    with os.fdopen(fd, "a+b" if append else "rb") as log:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("pack audit log must be a regular file with one link")
        fcntl.flock(fd, fcntl.LOCK_EX if append else fcntl.LOCK_SH)
        if append and hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        yield log


def append_pack(root, entry, *, filename="packs.ndjson"):
    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    with open_pack_log(root, append=True, filename=filename) as log:
        size = log.seek(0, os.SEEK_END)
        if size:
            log.seek(-1, os.SEEK_END)
            if log.read(1) != b"\n":
                log.write(b"\n")  # Isolate an interrupted final write.
        log.write(line)
        log.flush()
        os.fsync(log.fileno())


def pack_records(root):
    try:
        with open_pack_log(root) as log:
            for line in log:
                try:
                    entry = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(entry, dict) and isinstance(entry.get("pack_id"), str):
                    yield entry
    except FileNotFoundError:
        return


def references(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [ref for ref in value if isinstance(ref, str)]
    return []


def recall_counts(root):
    counts = Counter()
    seen = set()
    for entry in pack_records(root):
        pack_id = entry["pack_id"]
        if pack_id not in seen:
            counts.update(set(references(entry.get("source_ids"))))
            seen.add(pack_id)
    return counts


def index_notes(root, mcp):
    db_path = mcp.DB_PATH
    if not db_path.is_file() or safe_path(root, db_path) != db_path:
        return {}
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return {row["id"]: dict(row) for row in conn.execute("""
            SELECT m.id, m.path, m.title, m.status, m.updated_at, f.file_hash
            FROM memories m LEFT JOIN files f ON f.path = m.path
        """)}


def why(root, mcp, pack_id):
    with closing(pack_records(root)) as records:
        entry = next((record for record in records if record["pack_id"] == pack_id), None)
    if entry is None:
        raise ValueError(f"Pack not found: {pack_id}")
    indexed = index_notes(root, mcp)
    hashes = entry.get("source_hashes") or {}
    shared = {}
    if any(source.get("layer") == "team" for source in hashes.values()):
        import memory_overlay
        with memory_overlay.index(root, mcp.yaml_like_load, mcp.init_db, mcp.index_file) as (team, _):
            if team is not None:
                shared = {row["path"]: dict(row) for row in team.execute(
                    "SELECT m.id, m.path, m.status, f.file_hash FROM memories m JOIN files f ON f.path = m.path"
                )}
    sources = []
    for ident, source in hashes.items():
        relative = source["path"]
        if source.get("layer") == "team":
            row = shared.get(relative, {})
            current_hash = row.get("file_hash")
            sources.append({
                "id": ident, "path": relative, "layer": "team", "logged_hash": source["hash"],
                "current_hash": current_hash, "status": row.get("status"),
                "indexed_status": row.get("status"), "indexed_hash": current_hash,
                "drift_detected": row.get("id") != ident or current_hash != source["hash"],
            })
            continue
        current_hash, status = None, None
        try:
            path = safe_path(root, relative)
            if path.is_file():
                raw = path.read_bytes()
                current_hash = hashlib.sha256(raw).hexdigest()
                if path.suffix.lower() == ".md":
                    text = raw.decode("utf-8").replace("\r\n", "\n")
                    metadata, _ = mcp.split_frontmatter(text)
                    status = str(metadata.get("status") or "active")
        except (OSError, RuntimeError, ValueError):
            pass
        index_row = indexed.get(ident, {})
        drift = (current_hash is None or current_hash != source["hash"]
                 or status in TERMINAL_STATUSES or index_row.get("status") in TERMINAL_STATUSES)
        sources.append({
            "id": ident, "path": relative, "logged_hash": source["hash"],
            "current_hash": current_hash, "status": status or index_row.get("status"),
            "indexed_status": index_row.get("status"), "indexed_hash": index_row.get("file_hash"),
            "drift_detected": drift,
        })
    return {**entry, "sources": sources, "drift_detected": any(source["drift_detected"] for source in sources)}


def timestamp(value):
    try:
        date = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
        return (date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp()
    except (AttributeError, ValueError, OverflowError):
        return float("-inf")


def git_timeline(root, relative):
    if not (root / ".git").exists():
        return []
    command = ["git", "--literal-pathspecs", "-C", str(root)]
    try:
        subprocess.run(command + ["ls-files", "--error-unmatch", "--", relative],
                       capture_output=True, check=True, timeout=5)
        output = subprocess.run(command + ["log", "--follow", "--format=%H%x00%cI%x00%s", "--", relative],
                                capture_output=True, check=True, timeout=5).stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return []
    return [dict(zip(("commit", "at", "subject"), line.split("\0", 2)))
            for line in output.rstrip("\n").split("\n") if line]


def history(root, mcp, id_or_path):
    notes = index_notes(root, mcp)
    for path in sorted(mcp.iter_indexable_files()):
        if path.suffix.lower() != ".md" or path.resolve() != path:
            continue
        relative = path.relative_to(root).as_posix()
        meta, body = mcp.split_frontmatter(path.read_text(encoding="utf-8"))
        ident = str(meta.get("id") or relative)
        notes[ident] = {**meta, "id": ident, "path": relative,
                        "status": meta.get("status") or "active",
                        "title": meta.get("title") or mcp.first_heading(body) or path.stem}
    by_path = {note["path"]: ident for ident, note in notes.items()}
    if id_or_path not in notes:
        relative = safe_path(root, id_or_path).relative_to(root).as_posix()
        id_or_path = by_path.get(relative)
    if id_or_path not in notes:
        raise ValueError("Memory ID or path not found")

    predecessors = {ident: set() for ident in notes}
    neighbors = {ident: set() for ident in notes}

    def link(older, newer):
        predecessors.setdefault(newer, set()).add(older)
        neighbors.setdefault(newer, set()).add(older)
        neighbors.setdefault(older, set()).add(newer)

    for ident, note in notes.items():
        for ref in references(note.get("supersedes")):
            link(by_path.get(ref, ref), ident)
        for ref in references(note.get("superseded_by")):
            link(ident, by_path.get(ref, ref))
    connected = set()
    pending = [id_or_path]
    while pending:
        ident = pending.pop()
        if ident not in connected:
            connected.add(ident)
            pending.extend(neighbors[ident] - connected)
    sorter = TopologicalSorter({ident: sorted(predecessors.get(ident, ())) for ident in sorted(connected)})
    try:
        ordered = list(sorter.static_order())
    except CycleError:
        ordered = sorted(connected, key=lambda ident: (timestamp(notes.get(ident, {}).get("created_at")), ident))

    chain, events = [], []
    for ident in ordered:
        note = notes.get(ident, {})
        relative = note.get("path")
        commits = git_timeline(root, relative) if relative else []
        chain.append({"id": ident, "path": relative, "title": note.get("title"), "status": note.get("status"),
                      "supersedes": sorted(predecessors.get(ident, ())), "git_commits": commits})
        events.extend({"id": ident, "path": relative, "event": "git_commit", **commit} for commit in commits)
        for field in ("created_at", "approved_at", "updated_at", "recalled_at", "rejected_at", "superseded_at"):
            if note.get(field):
                events.append({"id": ident, "path": relative, "event": field, "at": note[field]})
    events.sort(key=lambda event: timestamp(event["at"]))
    return {"id": id_or_path, "chain": chain, "events": events}


def manifest_references(value, ident):
    if isinstance(value, dict):
        return (ident in references(value.get("source_ids"))
                or any(manifest_references(child, ident) for child in value.values()))
    if isinstance(value, list):
        return any(manifest_references(child, ident) for child in value)
    return False


def impact(root, ident):
    packs = {}
    for entry in pack_records(root):
        if ident in references(entry.get("source_ids")):
            packs[entry["pack_id"]] = {field: entry.get(field) for field in (
                "pack_id", "created_at", "agent", "project", "task",
            )}
    recalled = sorted(packs.values(), key=lambda pack: timestamp(pack["created_at"]))
    exports = root / "exports"
    affected = []
    for path in sorted([*exports.glob("*/*/MEMORY.json"), *exports.glob("*.json")]):
        if path.resolve() != path or not path.is_file():
            continue
        try:
            manifest = json.loads(path.read_bytes())
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if manifest_references(manifest, ident):
            metadata = manifest if isinstance(manifest, dict) else {}
            affected.append({"path": path.relative_to(root).as_posix(),
                             "agent": metadata.get("agent"), "project": metadata.get("project")})
    return {"id": ident, "recall_count": len(recalled), "last_recalled_at": recalled[-1]["created_at"] if recalled else None,
            "packs": recalled, "affected_exports": affected}
