"""Loopback-only owner console for the local memory vault."""

from argparse import Namespace
from contextlib import closing
from datetime import date
import errno
import hmac
from http import HTTPStatus
from http.client import HTTPConnection
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import stat
from threading import Lock
import time
from urllib.parse import parse_qs, urlsplit
import webbrowser

import memory_changes
import memory_coauthor
import memory_conflicts
import memory_dream
import memory_embeddings
import memory_evolve
import memory_feedback
import memory_handoff
import memory_obsidian
import memory_overlay
import memory_projection
import memory_review_card
import memory_security
import memory_tiers
import memory_workboard
from memory_episodes import clean_content, digest, identifier, local_path, private_write, read_events, vault_lock
from memory_tombstones import TombstoneBlocked

HOSTS = ("127.0.0.1", "localhost", "::1")
DEFAULT_PORT = 8765
MAX_REQUEST = 2_100_000
SESSION_AGE = 7 * 24 * 60 * 60
REOPEN_AGE = 60
SNAPSHOT_AGE = 30
SESSION_REQUIRED = "launch the console from its local CLI session"
LOG = logging.getLogger(__name__)
ASSETS = {
    "/": ("index.html", "text/html"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/styles.css": ("styles.css", "text/css"),
    **{f"/{name}.js": (f"{name}.js", "text/javascript")
       for name in ("app", "graph", "graph-space", "studio", "markdown", "review")},
}
WEB_ROOT = Path(__file__).resolve().parents[1] / "web"
SHA256 = re.compile(r"[0-9a-f]{64}")
WRITES = {
    "/api/simulate-pack": "simulate", "/api/proposals/action": "proposals",
    "/api/studio": "studio", "/api/note/save": "save_note", "/api/hygiene": "hygiene",
    "/api/conflicts/resolve": "resolve_conflict", "/api/workboard": "workboard",
    "/api/conflicts/action": "adjudicate_conflict",
}


class RequestError(ValueError):
    def __init__(self, status, message, **details):
        super().__init__(message)
        self.status = status
        self.details = details


def required_text(payload, key, limit=4000):
    text = payload.get(key)
    if not isinstance(text, str) or not text.strip() or len(text) > limit:
        raise ValueError(f"{key} must be non-empty and at most {limit} characters")
    return text.strip()


def simulation_scope(payload):
    project = payload.get("project")
    if project not in (None, "") and (
            not isinstance(project, str) or len(project) > 128 or not project.isprintable()
            or project != project.strip() or project in (".", "..") or "/" in project or "\\" in project):
        raise ValueError("invalid project")
    cwd = payload.get("cwd")
    if cwd not in (None, "") and (
            not isinstance(cwd, str) or len(cwd) > 1024 or not cwd.isprintable()
            or cwd != cwd.strip() or not Path(cwd).is_absolute() or ".." in Path(cwd).parts):
        raise ValueError("invalid cwd")
    return project or None, cwd or None


def expected_revision(payload, *keys):
    for key in keys:
        if key in payload:
            value = payload[key]
            if isinstance(value, str) and SHA256.fullmatch(value):
                return value
            break
    raise ValueError(f"valid {keys[0]} required")


def verify_revision(raw, revision):
    try:
        memory_coauthor.check_revision(raw, revision)
    except ValueError as exc:
        raise RequestError(409, str(exc), current_sha256=digest(raw)) from exc


def safe_note(root, relative):
    return memory_obsidian.graph_note_path(root, relative)


def note_result(mcp, relative, raw, **info):
    markdown = raw.decode("utf-8")
    meta, body = mcp.split_frontmatter(markdown.replace("\r\n", "\n"))
    if meta.get("sensitivity") == "secret":
        raise RequestError(403, "secret notes are unavailable")
    ident = str(meta.get("id") or Path(relative).stem)
    result = {
        "found": True, "path": relative, "id": ident, "title": meta.get("title") or ident,
        "status": meta.get("status", "active" if relative.split("/", 1)[0] in memory_obsidian.CANONICAL_DIRS else None),
        "type": meta.get("type"), "project": meta.get("project"),
        "sensitivity": meta.get("sensitivity"), "agent_visibility": [], "lineage": {},
        **info, "markdown": markdown, "body": body, "frontmatter": meta, "sha256": digest(raw),
    }
    result["editable"] = (result.get("layer") != "team" and relative.startswith("wiki/")
                          and result.get("status") == "active" and bool(meta))
    result["studio"] = result.get("layer") != "team" and (
        result["editable"] and not memory_conflicts.governing_rule(meta)
        or meta.get("status") == "proposed" and Path(relative).parent.as_posix()
        in {"inbox/proposals", "inbox/needs-review"}
    )
    return result


def file_version(path):
    try:
        entry = path.lstat()
        target = path.stat() if stat.S_ISLNK(entry.st_mode) else entry
    except FileNotFoundError:
        return None
    return (entry.st_ino, entry.st_ctime_ns, target.st_ino, target.st_ctime_ns,
            target.st_mtime_ns, target.st_size)


def file_versions(paths):
    return tuple(sorted((str(path), file_version(path)) for path in set(paths)))


class WebSnapshot:
    """Derived, process-local data. The caller holds the vault lock."""
    def __init__(self, root, mcp):
        self.root = root
        self.mcp = mcp
        self.parts = {}
        self.snapshot = None

    def derived(self, name, key, build):
        model = memory_embeddings.runtime(self.root)
        if name == "conflicts":
            key = (key, model.available(), memory_conflicts._node_executable(),
                   file_version(self.root / memory_conflicts.DISMISSALS))
        else:
            key = (key, file_versions((*self.root.glob("captures/**/*.md"),
                                       *self.root.glob("captures/**/cap_*.json"),
                                       *self.root.glob("sources/conversations/**/*.jsonl"))))
        previous = self.parts.get(name)
        if previous is not None and previous[0] == key:
            return previous[1]
        value = build()
        if name != "conflicts" or key[1] == model.available():
            self.parts[name] = (key, value)
        return value

    def read(self, build):
        root = self.root
        input_paths = (
            *self.mcp.iter_indexable_files(), *root.glob("captures/**/*.md"),
            *root.glob("captures/**/cap_*.json"), *root.glob("sources/conversations/**/*.jsonl"),
            *root.glob("inbox/transactions/*.json"), *root.glob("logs/*.json"),
            *(root / name for name in ("logs/packs.ndjson", memory_feedback.LEGACY_LOG,
                                       memory_feedback.FEEDBACK_LOG, memory_feedback.RECALL_LOG,
                                       "indexes/source-index.json", "indexes/projects.local.json",
                                       memory_conflicts.DISMISSALS, ".gitignore",
                                       *memory_obsidian.CONFIG_PROBES)),
            *(root / "obsidian" / name for name in memory_obsidian.VIEWS),
        )
        # An attached team vault can change independently and enforces its firewall on each read.
        if memory_overlay.status(root, self.mcp.yaml_like_load)["enabled"]:
            self.snapshot = None
            return build()
        model = memory_embeddings.runtime(root)
        key = (date.today(), model.available(), memory_conflicts._node_executable(), file_versions(input_paths))
        if self.snapshot is not None:
            previous, expires, value = self.snapshot
            if previous == key and time.monotonic() < expires:
                return value
        value = build()
        if model.available() == key[1] and not value.get("section_errors"):
            self.snapshot = (key, time.monotonic() + SNAPSHOT_AGE, value)
        return value


class Console:
    def __init__(self, root, mcp):
        self.root = Path(root).resolve()
        self.mcp = mcp
        self.snapshot = WebSnapshot(self.root, mcp)

    def approval_target(self, target, kind):
        directory = memory_tiers.resolve_approval_target(self.root, target, kind)
        if target is None:
            target = memory_tiers.TYPE_TARGET_DIR.get(kind, "wiki/nodes")
        if directory != self.root / target:
            raise ValueError("approval directory cannot use symbolic links")
        return directory

    def bootstrap(self):
        with vault_lock(self.root):
            snapshot = self.snapshot.read(lambda: memory_obsidian.data(
                self.root, self.mcp, self.approval_target, include_graph=True,
                web_approval=self.has_web_approval(), derived=self.snapshot.derived,
            ))
            errors = dict(snapshot.get("section_errors", {}))
            workboard = memory_obsidian.optional_web_section(
                errors, "workboard", None, lambda: self.workboard({"action": "list"}),
            )
            dreaming = memory_obsidian.optional_web_section(
                errors, "dreaming", None, lambda: memory_dream.pending_review(self.root),
            )
        return {
            **snapshot, "workboard": workboard, "dreaming": dreaming, "section_errors": errors,
            "server": {
                "version": 1, "locale": "zh", "loopback": True,
                "sensitivities": list(self.mcp.SENSITIVITY_ORDER),
                "proposal_types": sorted(self.mcp.PROPOSAL_TYPES),
            },
        }

    def search(self, query, mode):
        if not query.strip() or len(query) > 1000:
            raise ValueError("query must contain 1 to 1000 characters")
        return self.mcp.search_memories({
            "query": query, "retrieval": mode, "agent": "codex", "status": "active",
            "record_log": False, "explain": True, "limit": 20,
        })

    def den_evidence(self, ident, *, card=False):
        import memory_den
        import memory_den_export

        identifier(ident)
        with vault_lock(self.root):
            if card:
                self.mcp._refresh_index()
            with closing(self.mcp.connect_db()) as conn:
                memory_den.sync_from_disk(conn, self.root)
                reading = memory_den_export.card_evidence if card else memory_den_export.span_detail
                with memory_den.transaction(conn):
                    return reading(conn, self.mcp, ident, agent="codex")

    def _relative(self, key, *, canonical_only=False):
        if not isinstance(key, str):
            raise ValueError("note id or path must be a string")
        if "/" in key or "\\" in key or ":" in key or key.startswith("."):
            relative = safe_note(self.root, key).relative_to(self.root).as_posix()
            if canonical_only and not relative.startswith("wiki/"):
                raise ValueError("only active personal wiki notes can be changed")
            return relative
        identifier(key)
        self.mcp._refresh_index()
        with closing(self.mcp.connect_db()) as conn:
            matches = [row["path"] for row in conn.execute(
                "SELECT path FROM memories WHERE id = ? ORDER BY path", (key,),
            ) if not canonical_only or row["path"].startswith("wiki/")]
        paths = set()
        for relative in matches:
            try:
                if safe_note(self.root, relative).is_file():
                    paths.add(relative)
            except (ValueError, RuntimeError):
                continue
        if not canonical_only:
            for folder in ("inbox/proposals", "inbox/needs-review", "inbox/rejected", "captures", "sources"):
                relative = f"{folder}/{key}.md"
                if safe_note(self.root, relative).is_file():
                    paths.add(relative)
            if memory_obsidian.CAPTURE_RECORD.fullmatch(key + ".json"):
                for capture in (self.root / "captures").rglob(key + ".json"):
                    relative = capture.relative_to(self.root).as_posix()
                    if safe_note(self.root, relative).is_file():
                        paths.add(relative)
        if len(paths) > 1:
            raise RequestError(409, "ambiguous note identifier; use its exact path")
        if not paths:
            raise RequestError(404, "note not found")
        return paths.pop()

    def _team_note(self, key):
        settings = memory_overlay.status(self.root, self.mcp.yaml_like_load)
        if not settings["enabled"]:
            raise RequestError(404, "team vault is detached")
        team = Path(settings["team_vault_path"])
        path = safe_note(team, key)
        if path.relative_to(team).parts[0] not in {"wiki", "projects"}:
            raise ValueError("invalid team note directory")
        with memory_overlay.index(self.root, self.mcp.yaml_like_load, self.mcp.init_db,
                                  self.mcp.index_file) as (conn, _):
            if conn is None:
                raise RequestError(404, "team vault is detached")
            row = conn.execute(
                "SELECT memories.*, files.file_hash FROM memories JOIN files USING(path) WHERE path = ? AND status = 'active'",
                (key,),
            ).fetchone()
            if row is None:
                raise RequestError(404, "team note not found")
            raw = path.read_bytes()
            # The overlay indexes text with universal newline translation.
            normalized = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
            verify_revision(normalized.encode("utf-8"), row["file_hash"])
            agents = memory_obsidian.agents_data(self.root, self.mcp)
            visibility = [{"agent": agent["id"], "role": agent["role"], "access": self.mcp.authorize(row, agent["id"])}
                          for agent in agents]
            return note_result(self.mcp, key, raw, layer="team", agent_visibility=visibility)

    def _episode_note(self, key):
        parts = key.split(":")
        if len(parts) != 4:
            raise ValueError("invalid episode identifier")
        project, session, event_id = map(identifier, parts[1:])
        local_path(self.root, f"sources/conversations/{project}/{session}.jsonl")
        for event in read_events(self.root, project):
            if event["session_id"] == session and event["event_id"] == event_id and event["sensitivity"] != "secret":
                info = {name: value for name, value in event.items() if name != "content"}
                return {
                    "found": True, "id": key, "title": f"{event['kind']} · {session}:{event_id}",
                    "path": f"sources/conversations/{project}/{session}.jsonl",
                    "type": "episode", "project": project, "sensitivity": event["sensitivity"],
                    "frontmatter": info, "body": event["content"], "markdown": event["content"],
                    "editable": False,
                }
        raise RequestError(404, "episode not found")

    def note(self, key, layer=None):
        with vault_lock(self.root):
            if layer == "team":
                return self._team_note(key)
            if layer not in (None, "personal"):
                raise ValueError("unknown memory layer")
            if key.startswith("episode:"):
                return self._episode_note(key)
            relative = self._relative(key)
            path = safe_note(self.root, relative)
            if not path.is_file():
                if Path(relative).parent.as_posix() == "inbox/proposals":
                    known = {note.path.as_posix(): note for note in memory_obsidian.vault_notes(self.root, self.mcp)}
                    for note, target in memory_obsidian.approved_history(self.root, self.mcp, known):
                        if note.path.as_posix() == relative:
                            raw = self.mcp.markdown_with_frontmatter(note.meta, note.body).encode("utf-8")
                            return note_result(self.mcp, relative, raw, status="approved", lineage={"archive_path": target})
                raise RequestError(404, "note not found")
            raw = memory_obsidian.read_graph_note(self.root, self.mcp, relative)
            result = note_result(self.mcp, relative, raw)
            inspected = memory_obsidian.inspect_note(self.root, self.mcp, self.approval_target, relative)
            if inspected.get("found"):
                result.update(inspected)
            if Path(relative).parent.as_posix() == "inbox/proposals" and result["status"] == "proposed":
                meta = result["frontmatter"]
                result["review"] = memory_review_card.note_review(meta, result["body"])
                result["review"]["editable"] = not meta.get("retained_memory")
            elif relative.startswith("wiki/"):
                result["review"] = memory_review_card.note_review(result["frontmatter"], result["body"])
            return result

    def simulate(self, payload):
        agent = required_text(payload, "agent", 128)
        if not self.mcp.configured_agent_policy(agent, allow_fallback=False):
            raise ValueError("unknown agent")
        budget = payload.get("budget", 6000)
        if type(budget) is not int or not 1 <= budget <= 12000:
            raise ValueError("budget must be an integer from 1 to 12000")
        project, cwd = simulation_scope(payload)
        args = Namespace(
            agent=agent, task=required_text(payload, "task"), project=project,
            task_id=payload.get("task_id") or None, cwd=cwd, budget=budget, delegation_sensitivity=None,
        )
        if args.task_id is not None and not re.fullmatch(memory_workboard.TASK_ID_PATTERN, identifier(args.task_id)):
            raise ValueError("invalid task_id")
        cap = payload.get("delegation_sensitivity") or None
        if cap is not None and cap not in (*self.mcp.SENSITIVITY_ORDER,):
            raise ValueError("unknown delegation sensitivity")
        with memory_projection.readonly(self.root):
            full = memory_obsidian.simulate_pack(self.mcp, args)
            args.delegation_sensitivity = cap
            delegated = memory_obsidian.simulate_pack(self.mcp, args) if cap else None
        return {"full": full, "delegated": delegated}

    def _pending(self, payload):
        ident = identifier(payload.get("id"))
        safe_note(self.root, f"inbox/proposals/{ident}.md")
        try:
            path, meta, _ = memory_tiers.read_pending(self.root, self.mcp, ident)
        except ValueError as exc:
            raise RequestError(409, "proposal is no longer pending") from exc
        raw = path.read_bytes()
        verify_revision(raw, expected_revision(payload, "revision", "expected_sha256"))
        meta, body = self.mcp.split_frontmatter(raw.decode("utf-8").replace("\r\n", "\n"))
        if meta.get("status") != "proposed" or meta.get("id") != ident or meta.get("sensitivity") == "secret":
            raise ValueError("proposal identity, status or sensitivity prevents review")
        return path, meta, body, raw

    def _approve(self, pending):
        path, meta, body, raw = pending
        verify_revision(path.read_bytes(), digest(raw))
        target = self.approval_target(None, meta.get("type") or "knowledge_node")
        safe_note(self.root, (target / path.name).relative_to(self.root).as_posix())
        return memory_changes.approve(self.root, self.mcp, path, meta, body, target, "web_ui")

    def proposals(self, payload):
        action = payload.get("action")
        if action in ("promote-capture", "supersede"):
            item = self.studio({**payload, "action": "open"})
            expected_kind = "capture" if action == "promote-capture" else "canonical"
            if item.get("kind") != expected_kind:
                raise ValueError("incorrect Studio item kind")
            return item
        if action not in ("approve", "batch-approve", "reject", "preview-edit", "edit", "edit-and-approve"):
            raise ValueError("unknown proposal action")
        with vault_lock(self.root):
            memory_changes.recover(self.root)
            if action == "batch-approve":
                return self._batch_approve(payload)
            pending = self._pending(payload)
            if action == "approve":
                return self._approve(pending)
            if action in ("preview-edit", "edit", "edit-and-approve"):
                return self._edit_proposal(payload, pending)
            path, meta, body, raw = pending
            reason = required_text(payload, "reason", 2000)
            verify_revision(path.read_bytes(), digest(raw))
            return memory_changes.reject(self.root, self.mcp, path, meta, body, reason)

    def _edit_proposal(self, payload, pending):
        self.mcp.require_agent_access(write=True)
        action = payload["action"]
        path, meta, body, raw = pending
        edits = payload.get("draft")
        required_fields = ("title", "type", "applies_when", "summary", "detail")
        allowed_fields = (*required_fields, "project")
        if not isinstance(edits, dict) or not set(required_fields).issubset(edits) or not set(edits).issubset(allowed_fields) or not all(
                isinstance(edits[key], str) for key in edits):
            raise ValueError("review edit requires title, type, applies_when, summary and detail")
        fields = (*required_fields, "project") if "project" in edits else required_fields
        baseline = memory_review_card.proposal_sections(meta, body)
        baseline.update({key: str(meta.get(key) or "") for key in ("title", "type", "applies_when", "project")})
        summary = clean_content(edits["summary"]).strip()
        if any(memory_coauthor.sections(summary)):
            raise ValueError("summary uses a reserved template heading")
        detail = memory_review_card.clean_body(clean_content(edits["detail"]), baseline["title"], trim_footer=True)
        detail = memory_review_card.clean_body(detail, edits["title"].strip(), trim_footer=True)
        # A summary-only legacy proposal can be edited without duplicating its text.
        if not detail and summary:
            detail = summary
        draft_payload = {**{key: edits[key] for key in ("title", "type", "applies_when")}, "body": detail}
        if "project" in edits:
            raw_project = edits["project"].strip()
            if "/" in raw_project or "\\" in raw_project:
                raw_project = Path(raw_project.rstrip("/\\")).name
            draft_payload["project"] = raw_project
            draft_payload["scope"] = "project" if raw_project else "global"
        updated, rendered = memory_coauthor.prepare_proposal_update(
            self.mcp, meta, memory_review_card.clean_body(body, baseline["title"], trim_footer=True),
            draft_payload,
            summary=summary,
        )
        memory_security.scan_pending(updated, rendered)
        target = self.approval_target(None, updated["type"])
        target_path = (target / path.name).relative_to(self.root).as_posix()
        safe_note(self.root, target_path)
        self.mcp._refresh_index()
        with closing(self.mcp.connect_db()) as conn:
            pool = list(memory_tiers.governance_pool(conn))
            tier, reasons = memory_tiers.proposal_risk(conn, self.mcp, updated, rendered, pool)
        normalized = {**updated, "summary": summary, "detail": detail}
        fields_changed = [key for key in fields if baseline[key] != (normalized.get(key) or "")]
        proposed = self.mcp.markdown_with_frontmatter(updated, rendered)
        review = memory_review_card.note_review(updated, rendered)
        revision = digest(raw)
        confirmation = digest(json.dumps([revision, tier, reasons, target_path, digest(proposed)]))
        result = {"id": meta["id"], "path": path.relative_to(self.root).as_posix(),
                  "revision": revision, "tier": tier, "risk_reasons": reasons,
                  "target_path": target_path, "title": updated["title"], "type": updated["type"],
                  "applies_when": updated.get("applies_when"), "scope": updated["scope"],
                  "project": updated.get("project"), "sensitivity": updated["sensitivity"],
                  "risk_flags": updated.get("risk_flags", []),
                  "review": review, "changed_fields": fields_changed, "confirmation": confirmation}
        if action == "preview-edit":
            return result
        if action == "edit-and-approve" and (
                payload.get("confirmed") is not True or payload.get("confirmation") != confirmation):
            raise RequestError(409, "edited proposal requires confirmation of the current preview")
        markdown = memory_coauthor.proposal_update_markdown(self.mcp, updated, rendered, raw)
        audit = {"proposal_id": meta["id"], "actor": "web_ui", "at": self.mcp.now_iso(),
                 "before_sha256": revision, "after_sha256": digest(markdown), "fields": fields_changed,
                 "tier": tier, "target": target_path}
        verify_revision(path.read_bytes(), revision)
        if action == "edit-and-approve":
            return {**result, "approval": memory_changes.approve(
                self.root, self.mcp, path, meta, body, target, "web_ui",
                edited_markdown=markdown, web_edit=audit,
            )}
        if markdown.encode("utf-8") != raw:
            memory_changes._apply_transaction(
                self.root, self.mcp, f"web-edit-{meta['id']}-{secrets.token_hex(8)}", "web-edit",
                {result["path"]: {"before": raw.decode("utf-8"), "after": markdown}}, web_edit=audit,
            )
        return {**result, "revision": digest(markdown)}

    def _batch_approve(self, payload):
        entries = payload.get("entries")
        if (payload.get("confirmed") is not True or not isinstance(entries, list) or not 1 <= len(entries) <= 100
                or any(not isinstance(entry, dict) for entry in entries)):
            raise ValueError("confirm an exact list of 1–100 L1 proposal IDs and revisions")
        ids = [identifier(entry.get("id")) for entry in entries]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate proposal IDs")
        pending = [self._pending(entry) for entry in entries]
        approved, skipped = [], []
        self.mcp._refresh_index()
        with closing(self.mcp.connect_db()) as conn:
            initial = list(memory_tiers.governance_pool(conn))
            for _, meta, body, _ in pending:
                if memory_tiers.proposal_tier(conn, self.mcp, meta, body, initial) != "L1":
                    raise RequestError(409, "batch contains a proposal that is no longer L1", id=meta["id"])
            for index, item in enumerate(pending):
                _, meta, body, _ = item
                pool = list(memory_tiers.governance_pool(conn))
                if memory_tiers.proposal_tier(conn, self.mcp, meta, body, pool) != "L1":
                    skipped.append({"id": meta["id"], "reason": "tier changed after a preceding approval"})
                    continue
                try:
                    approved.append(self._approve(item))
                except (OSError, ValueError, TombstoneBlocked, sqlite3.Error) as exc:
                    skipped.append({"id": meta["id"], "reason": str(exc)})
                    skipped.extend({"id": ident, "reason": "batch stopped"} for ident in ids[index + 1:])
                    break
        return {"count": len(approved), "approved": approved, "skipped": skipped}

    def _studio_path(self, key):
        relative = self._relative(key)
        if not (relative.startswith("wiki/") or Path(relative).parent.as_posix()
                in {"inbox/proposals", "inbox/needs-review"}):
            raise ValueError("note is not a Studio item")
        return relative

    def studio(self, payload):
        action = payload.get("action")
        if action not in ("open", "chat", "save", "save-and-approve"):
            raise ValueError("unknown Studio action")
        with vault_lock(self.root):
            relative = self._studio_path(payload.get("id"))
            path = safe_note(self.root, relative)
            if action == "open":
                item = memory_coauthor.review_item(self.root, self.mcp, relative)
                if not item.get("found") and not item.get("readonly_reason"):
                    raise RequestError(404, "Studio item not found")
                return item
            expected = expected_revision(payload, "revision", "expected_sha256")
            if not path.is_file():
                raise RequestError(409, "Studio item moved or was removed")
            verify_revision(path.read_bytes(), expected)
            kind, _, meta, _, _ = memory_coauthor._require_item(self.root, self.mcp, relative)
            if action != "chat":
                return self._save_studio(payload, action, expected, kind, meta, relative)
        # Inference runs outside the vault lock. The coauthor checks the same
        # revision before inference and again before recording chat history.
        backend = payload.get("backend") or "rule-assist"
        if backend not in memory_coauthor.available_backends(self.root, self.mcp, meta.get("sensitivity") or "confidential"):
            raise ValueError("Studio backend unavailable for this note")
        return memory_coauthor.refine_draft(
            self.root, self.mcp, relative, payload, backend=backend, if_revision=expected,
        )

    def _save_studio(self, payload, action, revision, kind, meta, relative):
        functions = {
            "proposal": memory_coauthor.update_proposal, "capture": memory_coauthor.promote_capture,
            "canonical": memory_coauthor.supersede_canonical,
        }
        draft = payload.get("draft")
        if not isinstance(draft, dict):
            raise ValueError("draft required")
        if action == "save-and-approve" and (kind != "proposal" or payload.get("confirmed") is not True):
            raise ValueError("exact approval requires a confirmed pending proposal")
        key = meta["id"] if kind != "canonical" else relative
        saved = functions[kind](self.root, self.mcp, key, draft, if_revision=revision)
        if action == "save":
            return saved
        try:
            if any(key in payload and payload[key] != saved.get(field) for key, field in (
                ("expected_tier", "tier"), ("expected_target", "target_path"),
            )):
                raise ValueError("draft saved; its risk tier or approval destination changed. Review and confirm again")
            return {**saved, "approval": self._approve(self._pending(saved))}
        except (OSError, ValueError, TombstoneBlocked, sqlite3.Error) as exc:
            raise RequestError(409, str(exc), saved=saved) from exc

    def _active_note(self, key, revision=None, *, wiki_only=True):
        relative = self._relative(key, canonical_only=wiki_only)
        if relative.split("/", 1)[0] not in memory_obsidian.CANONICAL_DIRS:
            raise ValueError("only active personal memories can be changed")
        path = safe_note(self.root, relative)
        if not path.is_file():
            raise RequestError(409 if revision else 404, "wiki note is unavailable")
        raw = path.read_bytes()
        if revision is not None:
            verify_revision(raw, revision)
        meta, body = self.mcp.split_frontmatter(raw.decode("utf-8").replace("\r\n", "\n"))
        if not meta or meta.get("status", "active") != "active" or meta.get("sensitivity") == "secret":
            raise ValueError("only active, non-secret wiki memories are editable")
        return path, raw, meta, body

    def _write_note(self, path, raw, body=None, **fields):
        before = raw.decode("utf-8")
        frontmatter = memory_evolve.FRONTMATTER.match(before)
        if frontmatter is None:
            raise ValueError("editing requires existing Markdown frontmatter")
        metadata = frontmatter["meta"]
        newline = frontmatter["newline"]
        fields["updated_at"] = self.mcp.now_iso()
        for field, value in fields.items():
            line = re.compile(rf"^{field}:[^\r\n]*(?:\r?\n)", re.MULTILINE)
            rendered = f"{field}: {json.dumps(value, ensure_ascii=False)}{newline}"
            metadata, count = line.subn(lambda _: rendered, metadata)
            if count > 1:
                raise ValueError(f"repeated frontmatter field: {field}")
            if not count:
                metadata += rendered
        suffix = before[frontmatter.end():] if body is None else newline + body.replace(
            "\r\n", "\n").replace("\r", "\n").replace("\n", newline).rstrip() + newline
        after = before[:frontmatter.start("meta")] + metadata + before[frontmatter.end("meta"):frontmatter.end()] + suffix
        verified = memory_evolve.FRONTMATTER.match(after)
        if self.mcp.yaml_like_load(verified["meta"]) != {**self.mcp.yaml_like_load(frontmatter["meta"]), **fields}:
            raise ValueError("edit would alter protected frontmatter")
        memory_coauthor._block_secrets(after)
        verify_revision(path.read_bytes(), digest(raw))
        relative = path.relative_to(self.root).as_posix()
        memory_changes._apply_transaction(
            self.root, self.mcp, f"web-edit-{secrets.token_hex(12)}", "web-edit",
            {relative: {"before": before, "after": after}},
        )
        return note_result(self.mcp, relative, after.encode("utf-8"))

    def save_note(self, payload):
        revision = expected_revision(payload, "expected_sha256", "revision")
        mode = payload.get("mode", "direct")
        if mode not in ("direct", "supersede") or payload.get("layer", "personal") != "personal":
            raise ValueError("invalid personal note edit mode")
        with vault_lock(self.root):
            memory_changes.recover(self.root)
            path, raw, meta, baseline_body = self._active_note(payload.get("id"), revision)
            body = payload.get("body")
            if "markdown" in payload:
                markdown = payload["markdown"]
                if not isinstance(markdown, str):
                    raise ValueError("markdown must be a string")
                fields, body = self.mcp.split_frontmatter(markdown.replace("\r\n", "\n"))
                if fields != meta:
                    raise ValueError("direct edits must preserve frontmatter")
            if mode == "direct":
                body = clean_content(body)
                if body == baseline_body:
                    return note_result(self.mcp, path.relative_to(self.root).as_posix(), raw)
                return self._write_note(path, raw, body)
            relative = path.relative_to(self.root).as_posix()
            # The inline editor starts from the complete body. Reuse Studio's
            # extraction to avoid embedding generated lineage in a new draft.
            draft = payload.get("draft")
            if draft is None:
                draft = memory_coauthor.extract_editable_draft("canonical", dict(meta, path=relative),
                                                               clean_content(body))["draft"]
            return memory_coauthor.supersede_canonical(self.root, self.mcp, relative, draft, if_revision=revision)

    def hygiene(self, payload):
        action = payload.get("action")
        if action in ("episode-preview", "episode-apply"):
            apply = action == "episode-apply"
            preview = expected_revision(payload, "preview_revision") if apply else None
            project = payload.get("project") or None
            try:
                return memory_feedback.review_episodes(self.root, self.mcp, project=project,
                                                       apply=apply, if_preview=preview)
            except ValueError as exc:
                if str(exc).startswith("Episode feedback candidates changed"):
                    raise RequestError(409, str(exc)) from exc
                raise
        if action in ("renew-preview", "renew-apply"):
            apply = action == "renew-apply"
            preview = expected_revision(payload, "preview_revision") if apply else None
            options = {key: payload[key] for key in ("min_recalls", "min_helpful") if key in payload}
            if any(type(value) is not int or value < 0 for value in options.values()):
                raise ValueError("renewal thresholds must be non-negative integers")
            try:
                return memory_evolve.renew(self.root, self.mcp, apply=apply, if_preview=preview, **options)
            except ValueError as exc:
                if str(exc).startswith("Renewal candidates changed"):
                    raise RequestError(409, str(exc)) from exc
                raise
        if action not in ("feedback", "recall", "restore-injection", "reset-injection"):
            raise ValueError("unknown hygiene action")
        with vault_lock(self.root):
            if action != "feedback":
                memory_changes.recover(self.root)
            path, raw, meta, _ = self._active_note(payload.get("id"), wiki_only=action == "recall")
            ident = identifier(meta["id"]) if meta.get("id") else path.relative_to(self.root).as_posix()
            if action == "recall":
                return memory_changes.recall(self.root, self.mcp, ident, required_text(payload, "reason", 2000))
            if action in ("restore-injection", "reset-injection"):
                return self._write_note(path, raw, pack_pin=action == "restore-injection")
            signal = payload.get("signal", payload.get("verdict"))
            if signal not in ("helpful", "misleading"):
                raise ValueError("unknown feedback signal")
            note = payload.get("note")
            if note is not None:
                memory_coauthor._block_secrets(required_text(payload, "note", 2000))
            entry = memory_feedback.event(
                ident, signal, "human", "human", created_at=self.mcp.now_iso(),
                **({"note": note} if note else {}),
            )
            self.mcp._refresh_index()
            memory_feedback.record(self.root, [entry], memory_feedback.LEGACY_LOG)
            with closing(self.mcp.connect_db()) as conn, conn:
                self.mcp.replay_memory_feedback(conn)
                row = conn.execute("SELECT * FROM memory_feedback_buckets WHERE memory_id = ?", (ident,)).fetchone()
                counts = memory_feedback.buckets(row)
            return {"ok": True, "id": ident,
                    "helpful": counts["human_helpful"] + counts["agent_helpful"],
                    "misleading": counts["human_misleading"] + counts["agent_misleading"],
                    "demoted": memory_feedback.demoted(counts)}

    def has_web_approval(self):
        return WRITES.get("/api/proposals/action") == "proposals" and callable(self._approve)

    def adjudicate_conflict(self, payload):
        action = payload.get("action")
        if action not in ("dismiss", "retain", "archive", "expire") or payload.get("confirmed") is not True:
            raise ValueError("confirm one conflict action")
        group_id = expected_revision(payload, "group_id")
        reason = required_text(payload, "reason", 2000)
        keep = payload.get("keep_path")
        if keep is not None and not isinstance(keep, str):
            raise ValueError("invalid note path")
        with vault_lock(self.root):
            self.mcp.require_agent_access(write=True)
            memory_changes.recover(self.root)
            self.mcp._refresh_index()
            with closing(self.mcp.connect_db()) as conn:
                paths = set()
                for (relative,) in conn.execute("SELECT path FROM memories WHERE sensitivity <> 'secret'"):
                    try:
                        safe_note(self.root, relative)
                    except (ValueError, RuntimeError):
                        continue
                    paths.add(relative)
                groups = self.mcp.governance_conflicts(conn, paths, web_approval=self.has_web_approval())
            group = next((item for item in groups if item["id"] == group_id), None)
            if group is None or payload.get("revisions") != {item["id"]: item["file_hash"] for item in group["items"]}:
                raise RequestError(409, "conflict peers changed since review")
            try:
                return memory_changes.adjudicate(self.root, self.mcp, group, action, keep, reason)
            except ValueError as exc:
                if str(exc).startswith("conflict target changed"):
                    raise RequestError(409, "conflict peers changed since review") from exc
                raise

    def resolve_conflict(self, payload):
        topic = memory_conflicts.normalize_topic_key(required_text(payload, "topic_key"))
        keep = payload.get("keep")
        if keep is not None:
            identifier(keep)
        title = required_text(payload, "merge_title") if keep is None else None
        body = required_text(payload, "merge_body", 1_000_000) if keep is None else None
        reason = required_text(payload, "reason", 2000)
        project = payload.get("project") or ""
        if not isinstance(project, str) or len(project) > 128 or (project and not project.isprintable()):
            raise ValueError("invalid project")
        with vault_lock(self.root):
            self.mcp.require_agent_access(write=True)
            transactions = local_path(self.root, "inbox/transactions")
            for path in transactions.glob("*.json"):
                if json.loads(local_path(self.root, path.relative_to(self.root)).read_text(encoding="utf-8"))["state"] == "prepared":
                    raise RequestError(409, "recover interrupted memory transaction before preparing a resolution")
            self.mcp._refresh_index()
            with closing(self.mcp.connect_db()) as conn:
                groups = memory_conflicts.conflict_groups(memory_conflicts.active_canonical(conn), project if "project" in payload else None)
            selected = [group for group in groups if group["topic_key"] == topic
                        and (payload.get("scope") is None or payload["scope"] == group["scope"])
                        and ("project" not in payload or project == group["project"])]
            if len(selected) != 1:
                raise RequestError(409, "select one current topic, scope and project")
            group = selected[0]
            for item in group["items"]:
                safe_note(self.root, item["path"])
            if "revisions" in payload and payload["revisions"] != {row["id"]: row["file_hash"] for row in group["items"]}:
                raise RequestError(409, "conflict peers changed since review")
            return memory_conflicts.resolve(self.root, self.mcp, group, keep=keep, merge_title=title,
                                            merge_body=body, reason=reason)

    def workboard(self, payload):
        action = payload.get("action", "list")
        if action == "list":
            agent = payload.get("agent", "codex")
            now = memory_workboard._now()
            with vault_lock(self.root):
                listing = memory_workboard.scan(self.root, now=now, prune=False)
                for task in listing["tasks"]:
                    task_id = task["task_id"]
                    task.update(memory_workboard.read(self.root, self.mcp, agent, task_id, now=now, prune=False))
                    try:
                        task["handoff"] = memory_handoff.status(self.root, self.mcp, task_id)
                    except (ValueError, PermissionError):
                        task["handoff"] = None
            return listing
        if action not in ("post", "create", "update"):
            raise ValueError("unknown workboard action")
        self.mcp.require_agent_access(write=True)
        args = (self.root, self.mcp, payload.get("agent", "codex"), payload.get("task_id"))
        if action == "update":
            try:
                return memory_workboard.update(*args, payload.get("entry_id"), payload.get("note"),
                                               expected_updated_at=required_text(payload, "expected_updated_at"))
            except ValueError as exc:
                if str(exc).startswith("workboard entry changed"):
                    raise RequestError(409, str(exc)) from exc
                raise
        return memory_workboard.post(*args, payload.get("note"), sensitivity=payload.get("sensitivity"),
                                     ttl_hours=payload.get("ttl_hours", memory_workboard.DEFAULT_TTL_HOURS),
                                     project=payload.get("project"))


def token_matches(supplied, expected):
    return bool(isinstance(supplied, str) and supplied.isascii() and secrets.compare_digest(supplied, expected))


def browser_state(root, authority):
    directory = Path.home() / ".local/state/agent-memory-hub/web"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "nt" and directory.resolve() != directory:
        raise ValueError("console browser state cannot use symbolic links")
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or os.name == "posix" and
            (info.st_uid != os.getuid() or info.st_mode & 0o077)):
        raise ValueError("console browser state must be in an owner-only directory")
    return directory / digest(json.dumps([str(root), authority]))


def read_owner_file(path, size):
    if os.name == "nt" and path.resolve() != path:
        raise ValueError("invalid console browser state file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or os.name == "posix" and
                (info.st_uid != os.getuid() or info.st_mode & 0o077)):
            raise ValueError("invalid console browser state file")
        return handle.read(size + 1)


def session_key(path):
    try:
        key = read_owner_file(path, 32)
    except FileNotFoundError:
        try:
            private_write(path, secrets.token_bytes(32), overwrite=False)
        except FileExistsError:
            pass
        key = read_owner_file(path, 32)
    if len(key) != 32:
        raise ValueError("invalid console session key")
    return key


class ConsoleServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, host, port, console, *, assets=WEB_ROOT):
        if host not in HOSTS:
            raise ValueError("host must be 127.0.0.1, localhost or ::1")
        if host == "::1":
            self.address_family = socket.AF_INET6
        self.console = console
        self.assets = assets
        self.launch_token = secrets.token_urlsafe(32)
        self.csrf_token = secrets.token_urlsafe(32)
        self.launch_used = False
        self.launch_lock = Lock()
        super().__init__((host, port), ConsoleHandler)
        self.authority = f"{'[::1]' if host == '::1' else host}:{self.server_port}"
        self.cookie_name = f"amh_session_{self.server_port}"
        self.origin = f"http://{self.authority}"
        try:
            state = browser_state(console.root, self.authority)
            self.session_key = session_key(state.with_suffix(".key"))
            self.reopen_file = state.with_suffix(".launch")
        except (OSError, ValueError):
            self.server_close()
            raise

    @property
    def launch_url(self):
        return f"{self.origin}/launch?token={self.launch_token}"

    def sign_session(self, payload):
        return hmac.digest(self.session_key, payload.encode("ascii"), "sha256").hex()

    def new_session(self):
        payload = f"{int(time.time()) + SESSION_AGE}.{secrets.token_urlsafe(24)}"
        return f"{payload}.{self.sign_session(payload)}"

    def valid_session(self, value):
        if not isinstance(value, str) or not re.fullmatch(r"\d{1,12}\.[\w-]{32}\.[a-f0-9]{64}", value, re.ASCII):
            return False
        payload, signature = value.rsplit(".", 1)
        return int(payload.split(".", 1)[0]) > time.time() and token_matches(signature, self.sign_session(payload))

    def consume_reopen(self, token):
        if not isinstance(token, str) or not re.fullmatch(r"[\w-]{43}", token, re.ASCII):
            return False
        with vault_lock(self.console.root):
            try:
                value = json.loads(read_owner_file(self.reopen_file, 256))
            except FileNotFoundError:
                return False
            if value["expires"] <= time.time() or not token_matches(token, value["token"]):
                return False
            self.reopen_file.unlink()
            return True


class ConsoleHandler(BaseHTTPRequestHandler):
    server_version = "AgentMemoryHub"
    sys_version = ""

    def setup(self):
        self.request.settimeout(20)
        super().setup()

    def log_message(self, format, *args):
        # Request targets, note identifiers, and launch credentials stay out of access logs.
        pass

    def _headers(self, status, content_type, length, **extra):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                         "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        for name, value in extra.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()

    def _json(self, status, result):
        body = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def _route(self):
        if (not ipaddress.ip_address(self.client_address[0]).is_loopback
                or self.headers.get_all("Host") != [self.server.authority]):
            raise RequestError(403, "invalid client or Host")
        url = urlsplit(self.path)
        if url.netloc or url.scheme or url.fragment:
            raise RequestError(400, "invalid request target")
        return url

    def _session(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            pass
        name = self.server.cookie_name
        supplied = cookie[name].value if name in cookie else None
        if not self.server.valid_session(supplied):
            raise RequestError(403, SESSION_REQUIRED, code="session_required")

    def _launch(self, query):
        token = query.get("token", [None])[0]
        with self.server.launch_lock:
            if not self.server.launch_used and token_matches(token, self.server.launch_token):
                self.server.launch_used = True
            elif not self.server.consume_reopen(token):
                raise RequestError(403, "invalid or expired launch link")
        session = self.server.new_session()
        self._headers(302, "text/plain; charset=utf-8", 0, Location="/",
                      Set_Cookie=f"{self.server.cookie_name}={session}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_AGE}")

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _handle(self, method):
        url = None
        try:
            url = self._route()
            if method == "GET":
                self._get(url)
            else:
                self._post(url)
        except RequestError as exc:
            self._json(exc.status, {"error": str(exc), **exc.details})
        except TombstoneBlocked as exc:
            self._json(409, {"error": str(exc), **exc.details})
        except PermissionError as exc:
            self._json(403, {"error": str(exc)})
        except LookupError as exc:
            self._json(404, {"error": str(exc)})
        except (ValueError, RecursionError) as exc:
            status = 409 if str(exc).startswith("REVISION_CONFLICT:") else 400
            self._json(status, {"error": str(exc)})
        except (ConnectionError, TimeoutError):
            return
        except (OSError, sqlite3.Error, TypeError, KeyError, AttributeError, RuntimeError) as exc:
            route = url.path if url and url.path in (*WRITES, "/api/bootstrap", "/api/note", "/api/search") else "other"
            LOG.error("Console %s %s failed (%s)", method, route, type(exc).__name__)
            self._json(500, {"error": "local vault operation failed"})

    def _get(self, url):
        query = parse_qs(url.query, max_num_fields=12)
        if url.path == "/launch":
            self._launch(query)
            return
        if url.path.startswith("/api/"):
            self._session()
            if url.path == "/api/bootstrap":
                self._json(200, {**self.server.console.bootstrap(), "csrf_token": self.server.csrf_token})
                return
            if url.path == "/api/search":
                self._json(200, self.server.console.search(
                    query.get("q", [""])[0], query.get("retrieval", [None])[0],
                ))
                return
            if url.path == "/api/note":
                if "id" not in query:
                    raise ValueError("id is required")
                self._json(200, self.server.console.note(query["id"][0], query.get("layer", [None])[0]))
                return
            if url.path in ("/api/den/span", "/api/den/card-evidence"):
                card = url.path == "/api/den/card-evidence"
                key = "memory_id" if card else "span_id"
                values = query.get(key, [])
                if len(values) != 1:
                    raise ValueError(f"{key} is required")
                self._json(200, self.server.console.den_evidence(values[0], card=card))
                return
        if url.path not in ASSETS:
            raise RequestError(404, "route not found")
        name, content_type = ASSETS[url.path]
        asset = self.server.assets / name
        if name == "favicon.svg" and not asset.exists():
            body = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
                    b'<rect width="32" height="32" rx="7" fill="#245953"/>'
                    b'<path d="M7 24V8l9 10 9-10v16" stroke="white" stroke-width="3" fill="none"/></svg>')
        else:
            body = asset.read_bytes()
        self._headers(200, content_type + "; charset=utf-8", len(body))
        self.wfile.write(body)

    def _post(self, url):
        if not url.path.startswith("/api/"):
            raise RequestError(405, "method not allowed")
        self._session()
        origins = self.headers.get_all("Origin")
        tokens = self.headers.get_all("X-AMH-Token")
        if ((origins is not None and origins != [self.server.origin])
                or tokens is None or len(tokens) != 1 or not token_matches(tokens[0], self.server.csrf_token)):
            raise RequestError(403, "invalid Origin or request token")
        if url.path not in WRITES:
            raise RequestError(404, "route not found")
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "application/json required")
        lengths = self.headers.get_all("Content-Length")
        if self.headers.get("Transfer-Encoding") is not None or not lengths or len(lengths) != 1 or not lengths[0].isdigit():
            raise ValueError("a single Content-Length is required")
        length = int(lengths[0])
        if length > MAX_REQUEST:
            raise RequestError(413, "request body too large")
        payload = json.loads(self.rfile.read(length))
        if not isinstance(payload, dict):
            raise ValueError("JSON object required")
        # Round-trip here also rejects NaN/Infinity before a mutation.
        json.dumps(payload, allow_nan=False).encode("utf-8")
        route = getattr(self.server.console, WRITES[url.path])
        self._json(HTTPStatus.OK, route(payload))


def add_parser(groups):
    ui = groups.add_parser("ui", help="Open the local Web governance console")
    ui.add_argument("--host", choices=HOSTS, default=HOSTS[0])
    ui.add_argument("--port", type=int, help=f"Port number (default {DEFAULT_PORT}; retries with a free port)")
    ui.add_argument("--no-open", action="store_true", help="Print the one-time launch link without opening a browser")
    ui.add_argument("--reopen", action="store_true", help="Open a fresh browser session on a running console")
    ui.add_argument("--repo", type=Path, help="Use a separate vault directory")


def bind(host, port, console):
    if port is not None and not 0 <= port <= 65535:
        raise ValueError("port must be from 0 to 65535")
    if port is not None:
        return ConsoleServer(host, port, console)
    candidates = range(DEFAULT_PORT, DEFAULT_PORT + 100) if os.name == "nt" else (DEFAULT_PORT,)
    for candidate in candidates:
        try:
            return ConsoleServer(host, candidate, console)
        except OSError as exc:
            if exc.errno not in (errno.EADDRINUSE, 10048) and getattr(exc, "winerror", None) not in (10048, 10013):
                raise
    return ConsoleServer(host, 0, console)


def reopen(root, host, port, no_open):
    if not 1 <= port <= 65535:
        raise ValueError("reopening requires a port from 1 to 65535")
    authority = f"{'[::1]' if host == '::1' else host}:{port}"
    with closing(HTTPConnection(host, port, timeout=3)) as conn:
        conn.request("GET", "/", headers={"Host": authority})
        with conn.getresponse() as response:
            if response.status != 200 or response.getheader("Server", "").strip() != ConsoleHandler.server_version:
                raise ValueError("no Agent Memory Hub console is running at that address")
    state = browser_state(root, authority)
    if not state.with_suffix(".key").is_file():
        raise ValueError("the running console belongs to another vault or needs a restart")
    token = secrets.token_urlsafe(32)
    with vault_lock(root):
        private_write(state.with_suffix(".launch"), json.dumps({"token": token, "expires": time.time() + REOPEN_AGE}))
    launch_url = f"http://{authority}/launch?token={token}"
    print(f"Open the local governance console: {launch_url}", flush=True)
    if not no_open:
        webbrowser.open(launch_url)
    return 0


def run(args, mcp, default_root):
    root = (args.repo or default_root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("vault directory does not exist")
    if args.reopen:
        return reopen(root, args.host, DEFAULT_PORT if args.port is None else args.port, args.no_open)
    mcp.ROOT = root
    mcp.DB_PATH = local_path(root, "indexes/memory.sqlite")
    mcp.SOURCE_INDEX_PATH = local_path(root, "indexes/source-index.json")
    try:
        mcp.lint_policies()
    except mcp.PolicyLoadError as exc:
        raise ValueError(str(exc)) from exc
    with bind(args.host, args.port, Console(root, mcp)) as server:
        print(f"Open the local governance console: {server.launch_url}", flush=True)
        if not args.no_open:
            webbrowser.open(server.launch_url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
