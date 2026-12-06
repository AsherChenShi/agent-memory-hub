"""Read-only canonical team memory layered over the personal vault."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import stat

import memory_conflicts
from memory_episodes import private_write, vault_lock
from secret_scan import scan_text

STATE = "logs/overlay-state.json"


def local_path(root, relative):
    path = root / relative
    if not path.is_relative_to(root) or ".." in path.relative_to(root).parts:
        raise ValueError("vault runtime path must stay inside the personal vault")
    if path.resolve() != root.resolve() / path.relative_to(root):
        raise ValueError("vault runtime path cannot use symbolic links")
    return path


def validate_path(root, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("team vault path is required")
    path = Path(value).expanduser().absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("team vault path cannot traverse symbolic links")
    path = path.resolve()
    root = root.resolve()
    if path.is_relative_to(root) or root.is_relative_to(path):
        raise ValueError("team and personal vaults must be separate directories")
    if not path.is_dir():
        raise ValueError("team vault directory does not exist")
    return path


def status(root, parse):
    value = os.environ.get("AGENT_MEMORY_TEAM_VAULT")
    if value:
        source, settings = "environment", {"enabled": True, "team_vault_path": value}
    else:
        try:
            settings = json.loads(local_path(root, STATE).read_text(encoding="utf-8"))
            source = "runtime"
        except FileNotFoundError:
            path = root / "policies/overlay.yaml"
            settings = parse(path.read_text(encoding="utf-8")) if path.exists() else {}
            source = "policy"
    if not isinstance(settings, dict):
        raise ValueError("invalid overlay settings")
    enabled = settings.get("enabled") is True
    path = validate_path(root, settings.get("team_vault_path")) if enabled else None
    return {"enabled": enabled, "team_vault_path": str(path) if path else "", "source": source}


def configure(root, parse, value=None):
    settings = {"enabled": value is not None,
                "team_vault_path": str(validate_path(root, value)) if value is not None else ""}
    with vault_lock(root):
        private_write(local_path(root, STATE), json.dumps(settings) + "\n")
    return status(root, parse)


def snapshots(team):
    if os.name == "nt":
        for section in ("wiki", "projects"):
            for path in sorted((team / section).rglob("*.md")):
                relative = path.relative_to(team)
                if any(part.startswith(".") or part in {"inbox", "sources"} for part in relative.parts):
                    continue
                try:
                    if path.resolve() == path and path.is_file():
                        yield relative.as_posix(), path.stat().st_mtime, path.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    continue
        return
    for section in ("wiki", "projects"):
        base = team / section
        if base.is_symlink() or not base.is_dir():
            continue
        for directory, subdirs, files, dir_fd in os.fwalk(base, follow_symlinks=False):
            subdirs[:] = sorted(name for name in subdirs
                                if not name.startswith(".") and name not in {"inbox", "sources"})
            for name in sorted(files):
                if name.startswith(".") or Path(name).suffix.lower() != ".md":
                    continue
                try:
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
                    with os.fdopen(fd, encoding="utf-8") as handle:
                        info = os.fstat(handle.fileno())
                        if stat.S_ISREG(info.st_mode):
                            relative = (Path(directory) / name).relative_to(team).as_posix()
                            yield relative, info.st_mtime, handle.read()
                except (OSError, UnicodeError):
                    continue


@contextmanager
def index(root, parse, init_db, index_file):
    settings = status(root, parse)
    if not settings["enabled"]:
        yield None, 0
        return
    team = Path(settings["team_vault_path"])
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    blocked = 0
    try:
        init_db(conn)
        for relative, mtime, text in snapshots(team):
            parts = text.split("\n---\n", 1) if text.startswith("---\n") else []
            if len(parts) != 2:
                continue
            try:
                metadata = parse(parts[0][4:], strict=True)
            except (ValueError, RecursionError):
                blocked += 1
                continue
            if (not isinstance(metadata, dict) or metadata.get("sensitivity") not in ("public", "project-public")
                    or any(hit["rule"] != "high_entropy" for hit in scan_text(text))):
                blocked += 1
                continue
            if metadata.get("status", "active") != "active":
                continue
            index_file(conn, team / relative, snapshot=(relative, mtime, text, metadata, parts[1]))
        yield conn, blocked
    finally:
        conn.close()


def is_team_rule(item):
    return item["type"] == "hard_rule" or memory_conflicts.governing_rule(item)


def team_overrides(items, rules):
    rules_by_topic = {}
    for rule in rules:
        if rule.get("topic_key") and is_team_rule(rule):
            rules_by_topic.setdefault(rule["topic_key"], []).append(rule)
    return {
        item["id"]: "overridden_by_team_rule"
        for item in items
        if item["layer"] == "personal" and any(
            not rule["project"] or not item["project"] or rule["project"] == item["project"]
            for rule in rules_by_topic.get(item.get("topic_key"), ())
        )
    }
