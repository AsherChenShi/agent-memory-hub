"""Build local Obsidian governance views from the vault's Markdown and policies."""

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from heapq import nlargest
import html
from itertools import combinations
import json
from pathlib import Path
import re
import subprocess
import time

import memory_delegation
import memory_overlay
from memory_conflicts import active_canonical, conflict_groups
from memory_episodes import private_write, vault_lock
from memory_review import active_pool, rank_candidates
from memory_tiers import governance_pool, proposal_tier
from memory_trace import pack_records, references


VIEWS = (
    "Dashboard.md", "Review-Inbox.base", "Active-Memories.base", "Governance-Alerts.base",
    "Lineage-Graph.md", "Lineage.canvas",
)
BANNER = (
    "> Derived, gitignored governance view. "
    "Rebuild with `bin/agent-memory-cli obsidian sync`."
)
COLORS = (
    ('path:"obsidian"', 0xA78BFA),
    ('[status:superseded] OR [status:recalled] OR [status:rejected] OR path:"inbox/rejected"', 0x64748B),
    ('[status:proposed] OR path:"inbox" OR path:"sources"', 0xF59E0B),
    ('[sensitivity:local-private] OR [sensitivity:confidential] OR [sensitivity:secret]', 0xFB7185),
    ('path:"projects" OR path:"wiki/decisions"', 0x34D399),
    ('path:"wiki" OR path:"profile" OR path:"agents"', 0x38BDF8),
)
PLUGIN_ID = "agent-memory-hub"
PLUGIN_FILES = ("manifest.json", "main.js", "styles.css")
PLUGIN_DIR = Path("plugins") / PLUGIN_ID
COMMUNITY_PLUGINS = "community-plugins.json"
CONFIG_PROBES = (
    ".obsidian/graph.json", ".obsidian/bookmarks.json", ".trash/removed.md",
    f".obsidian/{COMMUNITY_PLUGINS}", *(f".obsidian/{PLUGIN_DIR}/{name}" for name in PLUGIN_FILES),
)
NOTE_FIELDS = ("id", "path", "title", "type", "project", "sensitivity")
AGENT_FIELDS = ("role", "max_sensitivity", "sensitive_access", "write_mode", "cloud_processing")
CONFLICT_FIELDS = (*NOTE_FIELDS, "scope", "authority_level", "updated_at", "summary")
BODY_PREVIEW_LENGTH = 480


@dataclass
class Note:
    path: Path
    meta: dict
    review_text: str

    @property
    def id(self):
        return str(self.meta.get("id") or self.path.stem)

    @property
    def title(self):
        return str(self.meta.get("title") or self.id)


def vault_notes(root, mcp):
    notes = []
    for path in sorted(mcp.iter_indexable_files()):
        if path.suffix.lower() != ".md":
            continue
        relative = path.relative_to(root)
        meta, body = mcp.split_frontmatter(path.read_text(encoding="utf-8"))
        if meta:
            notes.append(Note(relative, meta, body if relative.parts[0] == "inbox" else ""))
    return notes


def pending_notes(notes, folder):
    parent = Path("inbox") / folder
    return [note for note in notes if note.path.parent == parent and note.meta.get("status") == "proposed"]


def active_notes(notes):
    return [note for note in notes if note.meta.get("status") == "active"
            and note.path.parts[0] in {"wiki", "profile", "agents", "projects"}]


def plain(value):
    if value is None or value == "":
        return "—"
    value = html.escape(" ".join(str(value).split()), quote=False)
    return re.sub(r"([|\[\]`*_~])", r"\\\1", value)


def roster_roles(root, mcp):
    registry = root / "agents/registry.md"
    if not registry.is_file():
        return {}
    roles = {}
    for line in registry.read_text(encoding="utf-8").splitlines():
        if line.startswith("|") and len(cells := line.strip("|").split("|")) == 4:
            agent, _, role, _ = (cell.strip() for cell in cells)
            roles[mcp.canonical_agent_id(agent.lower().replace(" ", "_"))] = role
    return roles


def agents_data(root, mcp):
    roles = roster_roles(root, mcp)
    agents = []
    for agent in sorted(mcp.load_policy().get("agents", {})):
        policy = mcp.agent_policy(agent, allow_fallback=False)
        agents.append({"id": agent, **{field: policy.get(field) for field in AGENT_FIELDS},
                       "role": policy.get("role") or roles.get(agent)})
    return agents


def exposure_matrix(root, mcp, active):
    lines = [
        "## Agent Exposure & Trust Matrix", "",
        "| Agent | Role | Max sensitivity | Sensitive access | Write mode | Cloud processing |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for agent in agents_data(root, mcp):
        lines.append("| " + " | ".join(plain(agent[field]) for field in ("id", *AGENT_FIELDS)) + " |")
    counts = Counter(note.meta.get("sensitivity") or "confidential" for note in active)
    lines.extend(["", "| Sensitivity | Active memories |", "| --- | --- |"])
    lines.extend(f"| {level} | {counts[level]} |" for level in mcp.SENSITIVITY_ORDER)
    return lines


def similar_memories(conn, mcp, note, active_paths, pools):
    meta = note.meta
    project = str(meta.get("project") or "")
    agent = str(meta.get("proposed_by") or meta.get("captured_by") or "codex")
    key = (project, agent)
    if key not in pools:
        pools[key] = [item for item in active_pool(conn, mcp, project, agent) if item["path"] in active_paths]
    candidates = rank_candidates(conn, mcp, pools[key], [note.title, note.review_text], source=meta, limit=3)
    return [{field: item[field] for field in ("id", "path", "type")} for item in candidates]


def stale_warning(mcp, meta):
    return mcp.compute_stale_warning(
        meta.get("type") or "source",
        meta.get("authority_level") or meta.get("authority") or "trusted_source",
        meta.get("last_validated_at"), meta.get("updated_at"),
    )


def active_hygiene(conn, mcp, notes, repo_root):
    counts = {row["memory_id"]: (row["helpful"], row["misleading"])
              for row in conn.execute("SELECT memory_id, helpful, misleading FROM memory_feedback")}
    result = {}
    for note in notes:
        path = note.path.as_posix()
        memory_id = str(note.meta.get("id") or path)
        anchors = mcp.probe_anchors(mcp.anchor_metadata(note.meta), repo_root)
        feedback = mcp.feedback_metadata(*counts.get(memory_id, (0, 0)))
        stale = stale_warning(mcp, note.meta)
        result[path] = {
            "anchor_missing": anchors.get("anchor_missing", []),
            "invalid_anchors": anchors.get("invalid_anchors", []),
            **feedback,
            "feedback_warning": feedback.get("feedback_warning"),
            "stale_warning": stale,
            "flagged": bool(anchors or feedback.get("feedback_warning") or stale),
        }
    return result


def dashboard(root, mcp, conn, active, proposals, captures, repo_root):
    lines = [
        "# Agent Memory Hub", "", BANNER, "",
        "- [[obsidian/Active-Memories.base|Active Canonical Memories Table]]",
        "- [[obsidian/Review-Inbox.base|Pending Review Inbox Table]]",
        "- [[obsidian/Governance-Alerts.base|Governance Alerts]]",
        "- [[obsidian/Lineage.canvas|Lineage Canvas]]",
        "- [[obsidian/Lineage-Graph|Memory Lineage & Graph Hub]]", "",
        *exposure_matrix(root, mcp, active),
        "", "## Pending Review Inbox (Zone B)",
    ]
    emergency = mcp.emergency_state()
    if emergency["mode"] != "normal":
        lines[2:2] = [
            f"> [!{'danger' if emergency['mode'] == 'shutdown' else 'warning'}] Emergency mode: {emergency['mode']}",
            f"> {plain(emergency['reason'])}", "",
        ]
    active_paths = {note.path.as_posix() for note in active}
    pools = {}
    tier_pool = list(governance_pool(conn))
    for title, queue in (("Proposals", proposals), ("Captured review nodes", captures)):
        lines.extend(["", f"### {title}", ""])
        if not queue:
            lines.append("None pending.")
        for note in queue:
            meta = note.meta
            candidates = similar_memories(conn, mcp, note, active_paths, pools)
            similar = ", ".join(mcp.obsidian_wikilink(item["path"], item["id"]) for item in candidates)
            link = mcp.obsidian_wikilink(note.path.as_posix(), note.title)
            details = " · ".join(f"{name} {plain(meta.get(name))}" for name in ("type", "project", "sensitivity"))
            proposal = note.path.parent.name == "proposals"
            tier = f"[{proposal_tier(conn, mcp, meta, note.review_text, tier_pool)}] " if proposal else ""
            lines.extend([f"- {tier}{link} — {details}", f"  - Similar active memories: {similar or 'None found'}"])
            if proposal and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", note.path.stem):
                ident = note.path.stem
                lines.append(f"  - Approve: `bin/agent-memory-cli proposals approve {ident}`")
                lines.append(f'  - Reject: `bin/agent-memory-cli proposals reject {ident} --reason "..."`')
    lines.extend(["", "## Stale Memory Hygiene Alerts", ""])
    hygiene = active_hygiene(conn, mcp, active, repo_root)
    stale = []
    for note in active:
        warning = hygiene[note.path.as_posix()]["stale_warning"]
        if warning:
            stale.append((warning["days_since"], warning["threshold_days"], note))
    for days, threshold, note in sorted(stale, key=lambda entry: (-entry[0], entry[2].path)):
        lines.append(f"- {mcp.obsidian_wikilink(note.path.as_posix(), note.id)} — {days} days (threshold {threshold})")
    if not stale:
        lines.append("No active memories exceed their staleness threshold.")
    lines.extend(["", "## Anchor and Feedback Hygiene Alerts", ""])
    alerts = []
    for note in active:
        issues = hygiene[note.path.as_posix()]
        details = []
        if issues["anchor_missing"]:
            details.append("Missing anchors: " + ", ".join(map(plain, issues["anchor_missing"])))
        if issues["invalid_anchors"]:
            details.append("Invalid anchors: " + ", ".join(map(plain, issues["invalid_anchors"])))
        if issues["feedback_warning"]:
            feedback = issues["feedback"]
            details.append(f"Demoted by feedback ({feedback['helpful']} helpful, {feedback['misleading']} misleading)")
        if details:
            alerts.append(f"- {mcp.obsidian_wikilink(note.path.as_posix(), note.id)} — " + " · ".join(details))
    lines.extend(alerts or ["No active memories have anchor or feedback alerts."])
    return "\n".join(lines) + "\n"


def lineage_graph(mcp, notes, active):
    lines = ["# Memory Lineage & Graph Hub", "", BANNER, "", "## Active memories by project"]
    groups = defaultdict(list)
    for note in active:
        groups[str(note.meta.get("project") or "")].append(note)
    for project, members in sorted(groups.items()):
        label = mcp.obsidian_project_link(project) or plain(project or "Global")
        lines.extend(["", f"### {label}", ""])
        lines.extend(f"- {mcp.obsidian_wikilink(note.path.as_posix(), note.id)}" for note in members)
    if not groups:
        lines.extend(["", "No active memories."])

    lineage = lineage_data(mcp, notes)
    lines.extend(["", "## Supersession and recall", ""])
    lines.extend(
        f"- {mcp.obsidian_wikilink(edge['new_path'], edge['new_id'])} -> "
        f"{mcp.obsidian_wikilink(edge['old_path'], edge['old_id'])}"
        for edge in lineage["supersessions"]
    )
    if not lineage["supersessions"]:
        lines.append("No recorded supersession or recall links.")
    lines.extend(["", "## Captured evidence", ""])
    lines.extend(
        f"- {mcp.obsidian_wikilink(edge['node_path'], edge['node_id'])} -> "
        f"{mcp.obsidian_wikilink(edge['source_path'], edge['source_id'])}"
        for edge in lineage["evidence"]
    )
    if not lineage["evidence"]:
        lines.append("No captured evidence links.")
    return "\n".join(lines) + "\n"


def endpoints(prefix, note):
    return {f"{prefix}_id": note.id, f"{prefix}_path": note.path.as_posix(), f"{prefix}_title": note.title}


def lineage_data(mcp, notes):
    by_id = {note.id: note for note in notes}
    by_path = {note.path.as_posix(): note.id for note in notes}
    edges = set()
    for note in notes:
        for ref in references(note.meta.get("supersedes")):
            ident = by_path.get(ref, ref)
            if ident in by_id and ident != note.id:
                edges.add((note.id, ident))
        for ref in references(note.meta.get("superseded_by")):
            successor = by_path.get(ref, ref)
            if successor in by_id and successor != note.id:
                edges.add((successor, note.id))
    supersessions = [
        {**endpoints("new", by_id[new]), **endpoints("old", by_id[old]), "status": by_id[old].meta.get("status")}
        for new, old in sorted(edges)
    ]

    index = mcp.read_source_index()
    sources = {note.path.as_posix(): note for note in notes if note.path.parts[0] == "sources"}
    source_ids = {note.id: note for note in sources.values()}
    evidence = []
    for node in notes:
        source_id = str(node.meta.get("source_id") or index["nodes"].get(node.id, {}).get("source_id") or "")
        indexed_path = index["sources"].get(source_id, {}).get("path")
        declared_path = node.meta.get("source_path")
        source = sources.get(declared_path) if isinstance(declared_path, str) else None
        source = source or sources.get(indexed_path) or source_ids.get(source_id)
        if source and source != node:
            evidence.append({**endpoints("node", node), **endpoints("source", source)})
    return {"supersessions": supersessions, "evidence": evidence}


def conflicts_data(conn):
    groups = conflict_groups(active_canonical(conn))
    for group in groups:
        items = []
        for item in group["items"]:
            body = item["body"]
            preview = body if len(body) <= BODY_PREVIEW_LENGTH else body[:BODY_PREVIEW_LENGTH - 1] + "…"
            items.append({**{key: item[key] for key in CONFLICT_FIELDS}, "body_preview": preview})
        group["items"] = items
    return groups


def lineage_canvas(lineage, conflicts):
    links = [
        *((edge["new_path"], edge["old_path"], "5", "Supersedes") for edge in lineage["supersessions"]),
        *((edge["node_path"], edge["source_path"], "3", "Evidence") for edge in lineage["evidence"]),
        *((left["path"], right["path"], "1", group["topic_key"])
          for group in conflicts for left, right in combinations(group["items"], 2)),
    ]
    files = sorted({file for origin, target, _, _ in links for file in (origin, target)})
    node_ids = {file: f"note-{index}" for index, file in enumerate(files)}
    nodes = [
        {"id": node_ids[file], "type": "file", "file": file,
         "x": (index % 4) * 460, "y": (index // 4) * 320, "width": 340, "height": 220}
        for index, file in enumerate(files)
    ]
    edges = [
        {"id": f"edge-{index}", "fromNode": node_ids[origin], "toNode": node_ids[target],
         "color": color, "label": label, "toEnd": "none" if color == "1" else "arrow"}
        for index, (origin, target, color, label) in enumerate(links)
    ]
    return json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False, indent=2) + "\n"


def bases_view(filter_yaml, title, columns):
    order = ", ".join(["file.name", *(f"note.{column}" for column in columns.split())])
    return f"""filters:
  and:
    - not:
        - 'file.inFolder("obsidian")'
{filter_yaml}
views:
  - type: table
    name: "{title}"
    order: [{order}]
"""


def private_directory(path):
    if path.is_symlink():
        raise ValueError(f"Obsidian directory cannot be a symbolic link: {path.name}")
    path.mkdir(exist_ok=True, mode=0o700)
    return path


def read_config(path, default):
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError(f"Obsidian settings cannot be a symbolic link: {path.name}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    if isinstance(default, list):
        if not isinstance(data, list) or not all(isinstance(value, str) for value in data):
            raise ValueError(f"Obsidian settings must be a JSON array of plugin IDs: {path.name}")
    elif not isinstance(data, dict):
        raise ValueError(f"Obsidian settings must be a JSON object: {path.name}")
    return data


def hub_group(items):
    return next((item for item in items if isinstance(item, dict)
                 and item.get("type") == "group" and item.get("title") == "Agent Memory Hub"), None)


def bookmark_paths(group):
    return {str(item.get("path")) for item in group["items"] if isinstance(item, dict) and item.get("type") == "file"}


def install_plugin(root, directory, enabled):
    source = root / "integrations/obsidian-plugin"
    assets = {name: (source / name).read_text(encoding="utf-8") for name in PLUGIN_FILES}
    plugin_dir = private_directory(private_directory(directory / PLUGIN_DIR.parent) / PLUGIN_ID)
    for name, content in assets.items():
        destination = plugin_dir / name
        if destination.is_symlink():
            raise ValueError(f"Obsidian plugin file cannot be a symbolic link: {name}")
        if not destination.is_file() or destination.read_text(encoding="utf-8") != content:
            private_write(destination, content)
    if PLUGIN_ID not in enabled:
        enabled.append(PLUGIN_ID)
        private_write(directory / COMMUNITY_PLUGINS, json.dumps(enabled, ensure_ascii=False, indent=2) + "\n")


def configure(root, force_colors):
    directory = private_directory(root / ".obsidian")
    graph_path = directory / "graph.json"
    bookmarks_path = directory / "bookmarks.json"
    graph = read_config(graph_path, {})
    bookmarks = read_config(bookmarks_path, {"items": []})
    enabled = read_config(directory / COMMUNITY_PLUGINS, [])
    items = bookmarks.setdefault("items", [])
    if not isinstance(items, list):
        raise ValueError("Obsidian bookmark items must be a list")
    group = hub_group(items)
    now = int(time.time() * 1000)
    if group is None:
        group = {"type": "group", "title": "Agent Memory Hub", "ctime": now, "items": []}
        items.append(group)
    if not isinstance(group.setdefault("items", []), list):
        raise ValueError("Agent Memory Hub bookmark items must be a list")
    existing = bookmark_paths(group)
    missing = [f"obsidian/{name}" for name in VIEWS if f"obsidian/{name}" not in existing]
    if missing:
        group["items"].extend({"type": "file", "ctime": now, "path": path} for path in missing)
        private_write(bookmarks_path, json.dumps(bookmarks, ensure_ascii=False, indent=2) + "\n")
    if force_colors or not graph.get("colorGroups"):
        groups = [{"query": query, "color": {"a": 1, "rgb": rgb}} for query, rgb in COLORS]
        if graph.get("colorGroups") != groups:
            graph["colorGroups"] = groups
            private_write(graph_path, json.dumps(graph, ensure_ascii=False, indent=2) + "\n")

    install_plugin(root, directory, enabled)


def gitignore_protected(root):
    paths = [*CONFIG_PROBES, *(f"obsidian/{name}" for name in VIEWS)]
    try:
        result = subprocess.run(
            ["git", "check-ignore", "-z", "--stdin"], cwd=root,
            input="\0".join(paths) + "\0", capture_output=True, text=True, check=False,
        )
    except OSError:
        return False
    return result.returncode == 0 and set(result.stdout.rstrip("\0").split("\0")) == set(paths)


def status(root, mcp, notes=None):
    root = Path(root).resolve()
    notes = vault_notes(root, mcp) if notes is None else notes
    directory = root / ".obsidian"
    try:
        colors = read_config(directory / "graph.json", {}).get("colorGroups")
    except (ValueError, OSError):
        colors = None
    try:
        items = read_config(directory / "bookmarks.json", {}).get("items")
        group = hub_group(items) if isinstance(items, list) else None
        bookmarks = bool(group and isinstance(group.get("items"), list)
                         and {f"obsidian/{name}" for name in VIEWS} <= bookmark_paths(group))
    except (ValueError, OSError):
        bookmarks = False
    try:
        plugin_enabled = PLUGIN_ID in read_config(directory / COMMUNITY_PLUGINS, [])
    except (ValueError, OSError):
        plugin_enabled = False
    plugin_dir = directory / PLUGIN_DIR
    plugin_installed = (
        not any(path.is_symlink() for path in (directory, plugin_dir.parent, plugin_dir))
        and all((plugin_dir / name).is_file() and not (plugin_dir / name).is_symlink() for name in PLUGIN_FILES)
    )
    views = root / "obsidian"
    return {
        "obsidian_dir_present": directory.is_dir(),
        "views_synced": not views.is_symlink() and all(
            (views / name).is_file() and not (views / name).is_symlink() for name in VIEWS
        ),
        "graph_color_groups": len(colors) if isinstance(colors, list) else 0,
        "bookmarks_configured": bookmarks,
        "plugin_installed": plugin_installed,
        "plugin_enabled_in_config": plugin_enabled,
        "active_count": len(active_notes(notes)),
        "pending_proposals_count": len(pending_notes(notes, "proposals")),
        "needs_review_count": len(pending_notes(notes, "needs-review")),
        "gitignore_protected": gitignore_protected(root),
    }


def review_data(conn, mcp, note, rows_by_path, active_paths, pools):
    meta = note.meta
    path = note.path.as_posix()
    row = rows_by_path.get(path)
    return {
        "id": note.id, "path": path, "title": note.title,
        "type": meta.get("type") or "source", "project": str(meta.get("project") or ""),
        "sensitivity": meta.get("sensitivity") or "confidential",
        "summary": row["summary"] if row else "",
        "similar": similar_memories(conn, mcp, note, active_paths, pools) if row else [],
    }


def approval_path(root, resolve_approval_target, path, meta):
    try:
        if meta.get("conflict_resolution") is True and "retained_memory" in meta:
            retained = json.loads(meta["retained_memory"])
            return retained.get("path") if isinstance(retained, dict) else None
        directory = resolve_approval_target(None, meta.get("type") or "knowledge_node")
        return (directory.relative_to(root) / Path(path).name).as_posix()
    except (TypeError, ValueError):
        return None


def event_time(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def recall_stats(root):
    counts, latest, seen = Counter(), {}, set()
    for pack in pack_records(root):
        if pack["pack_id"] in seen:
            continue
        seen.add(pack["pack_id"])
        timestamp = pack.get("created_at")
        stamp = event_time(timestamp)
        for ident in set(references(pack.get("source_ids"))):
            counts[ident] += 1
            if stamp is not None and (ident not in latest or stamp > latest[ident][0]):
                latest[ident] = (stamp, timestamp)
    return counts, {ident: timestamp for ident, (_, timestamp) in latest.items()}


def feedback_events(mcp):
    path = mcp.feedback_log_path()
    if path.is_file():
        with path.open("rb") as log:
            for line in log:
                try:
                    event = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if (isinstance(event, dict) and isinstance(event.get("memory_id"), str)
                        and event.get("signal") in ("helpful", "misleading")):
                    yield event


def timeline_data(mcp, rows_by_path, lineage):
    metadata = {path: json.loads(row["evidence_meta"] or "{}") for path, row in rows_by_path.items()}
    by_id = {row["id"]: row for row in rows_by_path.values()}

    def event(row, timestamp, kind, detail=""):
        return {**{field: row[field] for field in ("id", "path", "title", "project")},
                "timestamp": timestamp, "kind": kind, "detail": detail}

    def events():
        for path, row in rows_by_path.items():
            for kind in ("created", "approved", "recalled"):
                if timestamp := metadata[path].get(f"{kind}_at"):
                    yield event(row, timestamp, kind)
            if row["updated_at"]:
                yield event(row, row["updated_at"], "updated")
        for edge in lineage["supersessions"]:
            new_path, old_path = edge["new_path"], edge["old_path"]
            if new_path in metadata and old_path in metadata:
                row = rows_by_path[old_path]
                timestamp = (metadata[old_path].get("superseded_at") or metadata[new_path].get("approved_at")
                             or row["updated_at"])
                yield event(row, timestamp, "superseded", edge["new_id"])
        for feedback in feedback_events(mcp):
            if (row := by_id.get(feedback["memory_id"])) is not None:
                yield event(row, feedback.get("updated_at"), "feedback", feedback["signal"])

    dated = ((stamp, item) for item in events() if (stamp := event_time(item["timestamp"])) is not None)
    return [item for _, item in nlargest(100, dated, key=lambda entry: entry[0])]


def data(root, mcp, resolve_approval_target, *, repo=None):
    """Local human snapshot. The per-agent list describes policy decisions."""
    root = Path(root).resolve()
    with vault_lock(root):
        mcp.refresh_index()
        notes = vault_notes(root, mcp)
        with closing(mcp.connect_db()) as conn:
            repo_root = mcp.resolve_anchor_repo(repo, git_root=False) if repo is not None else root
            return data_snapshot(root, mcp, conn, notes, resolve_approval_target, repo_root)


def overlay_snapshot(root, mcp):
    settings = memory_overlay.status(root, mcp.yaml_like_load)
    path = settings["team_vault_path"] or None
    with memory_overlay.index(root, mcp.yaml_like_load, mcp.init_db, mcp.index_file) as (conn, blocked):
        items = [] if conn is None else [
            {**dict(row), "layer": "team", "stale_warning": None, "flagged": False,
             "topic_key": json.loads(row["evidence_meta"] or "{}").get("topic_key")}
            for row in conn.execute(f"""
                SELECT {", ".join(NOTE_FIELDS)}, authority_level, updated_at, last_validated_at,
                       summary, evidence_meta FROM memories WHERE status = 'active' ORDER BY path
            """)
        ]
    for item in items:
        del item["evidence_meta"]
    return {"attached": settings["enabled"], "team_vault_path": path,
            "team_memory_count": len(items), "team_firewall_blocked": blocked}, items


def data_snapshot(root, mcp, conn, notes, resolve_approval_target, repo_root):
    rows_by_path = {row["path"]: row for row in conn.execute(
        """SELECT id, path, title, type, project, sensitivity, status, scope, agent_visibility,
                  authority_level, updated_at, last_validated_at, summary, evidence_meta FROM memories
           ORDER BY path"""
    )}
    active_by_path = {note.path.as_posix(): note for note in active_notes(notes)}
    active_paths = set(active_by_path)
    active_rows = [rows_by_path[path] for path in sorted(active_paths & rows_by_path.keys())
                   if rows_by_path[path]["status"] == "active"]
    hygiene = active_hygiene(conn, mcp, (active_by_path[row["path"]] for row in active_rows), repo_root)
    recalled, last_recalled = recall_stats(root)
    active = [
        {**{field: row[field] for field in NOTE_FIELDS},
         **{field: row[field] for field in ("authority_level", "updated_at", "last_validated_at", "summary")},
         "layer": "personal", "pack_id": active_by_path[row["path"]].meta.get("pack_id"),
         "topic_key": json.loads(row["evidence_meta"] or "{}").get("topic_key"),
         "recall_count": recalled[row["id"]], "last_recalled_at": last_recalled.get(row["id"]),
         **hygiene[row["path"]]}
        for row in active_rows
    ]
    overlay, team_items = overlay_snapshot(root, mcp)
    active.extend(team_items)
    levels = Counter(item["sensitivity"] for item in active)
    agents = agents_data(root, mcp)
    exposure = {}
    for agent in agents:
        items = [{**{field: row[field] for field in NOTE_FIELDS}, "access": mcp.authorize(row, agent["id"])}
                 for row in active_rows]
        decisions = Counter(item["access"] for item in items)
        exposure[agent["id"]] = {
            **{f"{access}_count": decisions[access] for access in ("allow", "reference", "deny")},
            "items": items,
        }

    pools = {}
    tier_pool = list(governance_pool(conn))
    proposals = []
    for note in pending_notes(notes, "proposals"):
        entry = review_data(conn, mcp, note, rows_by_path, active_paths, pools)
        meta = note.meta
        proposals.append({
            **entry, "proposal_key": note.path.stem,
            "approval_target": approval_path(root, resolve_approval_target, note.path, meta),
            "tier": proposal_tier(conn, mcp, meta, note.review_text, tier_pool),
            "authority_level": meta.get("authority_level") or meta.get("authority") or "trusted_source",
            "proposed_by": meta.get("proposed_by"), "created_at": meta.get("created_at"),
        })

    lineage = lineage_data(mcp, notes)
    sources = {edge["node_path"]: edge for edge in lineage["evidence"]}
    captures = []
    for note in pending_notes(notes, "needs-review"):
        entry = review_data(conn, mcp, note, rows_by_path, active_paths, pools)
        source = sources.get(entry["path"], {})
        captures.append({
            **entry, "captured_by": note.meta.get("captured_by"), "captured_at": note.meta.get("captured_at"),
            "source_id": source.get("source_id") or note.meta.get("source_id"),
            "source_path": source.get("source_path"),
        })

    conflicts = conflicts_data(conn)
    tiers = Counter(item["tier"] for item in proposals)
    emergency = mcp.emergency_state()
    flagged = sum(item["flagged"] for item in active)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "emergency": emergency,
        "action_summary": {
            "pending_by_tier": {tier: tiers[tier] for tier in ("L1", "L2", "L3")},
            "conflicts_count": len(conflicts), "flagged_count": flagged, "emergency_mode": emergency["mode"],
        },
        "vault_status": status(root, mcp, notes), "overlay": overlay,
        "counts": {
            "active": len(active), "proposals": len(proposals), "captures": len(captures),
            "stale": sum(bool(item["stale_warning"]) for item in active),
            "flagged": flagged,
            "by_sensitivity": {level: levels[level] for level in dict.fromkeys([*mcp.SENSITIVITY_ORDER, *levels])},
        },
        "agents": agents, "exposure_by_agent": exposure,
        "proposals": proposals, "captures": captures, "active_memories": active, "lineage": lineage,
        "conflicts": conflicts, "timeline": timeline_data(mcp, rows_by_path, lineage),
    }


def simulate_pack(mcp, args):
    request = {
        "agent": args.agent, "task": args.task, "project": args.project, "cwd": args.cwd,
        "budget_tokens": args.budget, "task_id": args.task_id, "explain": True, "record_log": False,
    }
    if args.delegation_sensitivity is None:
        return mcp.context_pack(request)
    project = args.project or mcp.detect_project(args.cwd or "")
    worker = "obsidian-preview"
    memory_delegation.validate_scope(worker, project or None, args.task_id)
    preview = {
        "parent": mcp.delegation_parent(args.agent), "worker": worker,
        "max_sensitivity": args.delegation_sensitivity, "project": project or None,
        "task_id": args.task_id, "write_mode": "none",
    }
    # Bind local, request-scoped claims without signing or issuing a token.
    state = memory_delegation.active.set(preview)
    try:
        return mcp.context_pack(request)
    finally:
        memory_delegation.active.reset(state)


def inspect_note(root, mcp, resolve_approval_target, id_or_path, *, repo=None):
    root = Path(root).resolve()
    supplied = Path(id_or_path)
    if supplied.is_absolute():
        if not supplied.is_relative_to(root):
            return {"found": False}
        supplied = supplied.relative_to(root)
    with vault_lock(root):
        mcp._refresh_index()
        with closing(mcp.connect_db()) as conn:
            row = conn.execute(
                "SELECT * FROM memories WHERE path = ? OR id = ? ORDER BY path != ? LIMIT 1",
                (supplied.as_posix(), id_or_path, supplied.as_posix()),
            ).fetchone()
            if row is None:
                return {"found": False}

            ident, path = row["id"], row["path"]
            evidence = json.loads(row["evidence_meta"] or "{}")
            repo_root = mcp.resolve_anchor_repo(repo, git_root=False) if repo is not None else root
            anchors = mcp.probe_anchors(evidence, repo_root)
            feedback = conn.execute(
                "SELECT helpful, misleading FROM memory_feedback WHERE memory_id = ?", (ident,),
            ).fetchone()
            conflicts = [peer for group in conflict_groups(active_canonical(conn))
                         if path in {item["path"] for item in group["items"]}
                         for peer in group["items"] if peer["path"] != path]
            notes = vault_notes(root, mcp)
            lineage = lineage_data(mcp, notes)
            recalled, last_recalled = recall_stats(root)
            result = {
                **{field: row[field] for field in NOTE_FIELDS}, "found": True, "status": row["status"],
                "topic_key": evidence.get("topic_key"),
                "agent_visibility": [{"agent": agent["id"], "role": agent["role"],
                                      "access": mcp.authorize(row, agent["id"])}
                                     for agent in agents_data(root, mcp)],
                "recall_count": recalled[ident], "last_recalled_at": last_recalled.get(ident),
                "feedback": mcp.feedback_metadata(*(feedback or (0, 0)))["feedback"],
                "anchor_missing": anchors.get("anchor_missing", []),
                "anchor_invalid": anchors.get("invalid_anchors", []),
                "conflict_with": [{field: peer[field] for field in ("id", "path", "title")} for peer in conflicts],
                "lineage": {
                    "supersedes": lineage_neighbors(lineage, path, "new", "old"),
                    "superseded_by": lineage_neighbors(lineage, path, "old", "new"),
                    "source_path": next((edge["source_path"] for edge in lineage["evidence"]
                                         if edge["node_path"] == path), None),
                },
            }
            if row["status"] == "proposed" and Path(path).parent == Path("inbox/proposals"):
                meta = next((note.meta for note in notes if note.path.as_posix() == path), {"type": row["type"]})
                result["proposal_key"] = Path(path).stem
                result["approval_target"] = approval_path(root, resolve_approval_target, path, meta)
            return result


def lineage_neighbors(lineage, path, origin, target):
    return [{field: edge[f"{target}_{field}"] for field in ("id", "path", "title")}
            for edge in lineage["supersessions"] if edge[f"{origin}_path"] == path]


def sync_views(root, mcp, configure_vault=False, force_colors=False, *, repo=None):
    root = Path(root).resolve()
    with vault_lock(root):
        directory = private_directory(root / "obsidian")
        if directory.stat().st_mode & 0o777 != 0o700:
            directory.chmod(0o700)
        mcp.refresh_index()
        notes = vault_notes(root, mcp)
        active = active_notes(notes)
        with closing(mcp.connect_db()) as conn:
            repo_root = mcp.resolve_anchor_repo(repo, git_root=False) if repo is not None else root
            dashboard_content = dashboard(
                root, mcp, conn, active, pending_notes(notes, "proposals"), pending_notes(notes, "needs-review"),
                repo_root,
            )
            canvas_content = lineage_canvas(lineage_data(mcp, notes), conflicts_data(conn))
        views = {
            "Dashboard.md": dashboard_content,
            "Lineage-Graph.md": lineage_graph(mcp, notes, active),
            "Lineage.canvas": canvas_content,
            "Active-Memories.base": bases_view(
                """    - 'status == "active"'""", "Active Canonical Memories",
                "title project type sensitivity authority_level topic_key updated_at",
            ),
            "Review-Inbox.base": bases_view(
                """    - 'status == "proposed"'""", "Pending Review Queue",
                "title project type sensitivity proposed_by topic_key created_at",
            ),
            "Governance-Alerts.base": bases_view(
                """    - or:
        - 'status == "proposed"'
        - 'topic_key != null'""", "Governance Alerts",
                "title status project type sensitivity authority_level topic_key updated_at",
            ),
        }
        for name, content in views.items():
            path = directory / name
            if path.is_symlink():
                raise ValueError(f"Obsidian view cannot be a symbolic link: {name}")
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                private_write(path, content)
        if configure_vault:
            configure(root, force_colors)
        return status(root, mcp, notes)


def add_parser(groups):
    obsidian = groups.add_parser("obsidian", help="Build and inspect local Obsidian governance views")
    sub = obsidian.add_subparsers(dest="action", required=True)
    sync = sub.add_parser("sync", help="Rebuild the gitignored Obsidian views")
    sync.add_argument("--configure-vault", action="store_true", help="Install the desktop plugin and add graph colors and Hub bookmarks")
    sync.add_argument("--force-colors", action="store_true", help="Replace graph colors when configuring the vault")
    sub.add_parser("status", help="Report view, vault configuration, and inbox status as JSON")
    data_parser = sub.add_parser("data", help="Emit the local desktop governance console data as JSON")
    simulate = sub.add_parser("simulate-pack", help="Explain a context pack without recording a recall")
    simulate.add_argument("--agent", required=True)
    simulate.add_argument("--task", required=True)
    simulate.add_argument("--project")
    simulate.add_argument("--cwd")
    simulate.add_argument("--budget", type=int, default=6000)
    simulate.add_argument("--task-id")
    simulate.add_argument("--delegation-sensitivity", choices=memory_delegation.LEVELS)
    simulate.add_argument("--json", action="store_true")
    inspect = sub.add_parser("inspect", help="Report a memory or proposal's governance metadata as JSON")
    inspect.add_argument("id_or_path")
    inspect.add_argument("--json", action="store_true")
    for parser in (sync, data_parser, inspect):
        parser.add_argument("--repo", help="Repository directory for anchor checks (defaults to the vault)")
