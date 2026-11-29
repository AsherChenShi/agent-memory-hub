"""Build local Obsidian governance views from the vault's Markdown and policies."""

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
import html
import json
from pathlib import Path
import re
import subprocess
import time

from memory_episodes import private_write, vault_lock
from memory_review import active_pool, rank_candidates


VIEWS = (
    "Dashboard.md", "Review-Inbox.base", "Active-Memories.base", "Lineage-Graph.md",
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
CONFIG_PROBES = (".obsidian/graph.json", ".obsidian/bookmarks.json", ".trash/removed.md")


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
            notes.append(Note(relative, meta, body[:1600] if relative.parts[0] == "inbox" else ""))
    return notes


def pending_notes(notes, folder):
    parent = Path("inbox") / folder
    return [note for note in notes if note.path.parent == parent and note.meta.get("status") == "proposed"]


def active_notes(notes):
    return [note for note in notes if note.meta.get("status") == "active"]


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


def exposure_matrix(root, mcp, active):
    roles = roster_roles(root, mcp)
    fields = ("role", "max_sensitivity", "sensitive_access", "write_mode", "cloud_processing")
    lines = [
        "## Agent Exposure & Trust Matrix", "",
        "| Agent | Role | Max sensitivity | Sensitive access | Write mode | Cloud processing |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for agent, policy in sorted(mcp.load_policy().get("agents", {}).items()):
        values = {**policy, "role": policy.get("role") or roles.get(agent)}
        lines.append("| " + " | ".join([plain(agent), *(plain(values.get(field)) for field in fields)]) + " |")
    counts = Counter(note.meta.get("sensitivity") or "confidential" for note in active)
    lines.extend(["", "| Sensitivity | Active memories |", "| --- | --- |"])
    lines.extend(f"| {level} | {counts[level]} |" for level in mcp.SENSITIVITY_ORDER)
    return lines


def dashboard(root, mcp, conn, active, proposals, captures):
    lines = [
        "# Agent Memory Hub", "", BANNER, "",
        "- [[obsidian/Active-Memories.base|Active Canonical Memories Table]]",
        "- [[obsidian/Review-Inbox.base|Pending Review Inbox Table]]",
        "- [[obsidian/Lineage-Graph|Memory Lineage & Graph Hub]]", "",
        *exposure_matrix(root, mcp, active),
        "", "## Pending Review Inbox (Zone B)",
    ]
    active_paths = {note.path.as_posix() for note in active}
    pools = {}
    for title, queue in (("Proposals", proposals), ("Captured review nodes", captures)):
        lines.extend(["", f"### {title}", ""])
        if not queue:
            lines.append("None pending.")
        for note in queue:
            meta = note.meta
            project = str(meta.get("project") or "")
            agent = str(meta.get("proposed_by") or meta.get("captured_by") or "codex")
            key = (project, agent)
            if key not in pools:
                pools[key] = [item for item in active_pool(conn, mcp, project, agent) if item["path"] in active_paths]
            candidates = rank_candidates(conn, mcp, pools[key], [note.title, note.review_text], source=meta, limit=3)
            similar = ", ".join(mcp.obsidian_wikilink(item["path"], item["id"]) for item in candidates)
            link = mcp.obsidian_wikilink(note.path.as_posix(), note.title)
            details = " · ".join(f"{name} {plain(meta.get(name))}" for name in ("type", "project", "sensitivity"))
            lines.extend([f"- {link} — {details}", f"  - Similar active memories: {similar or 'None found'}"])
            if note.path.parent.name == "proposals" and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", note.path.stem):
                ident = note.path.stem
                lines.append(f"  - Approve: `bin/agent-memory-cli proposals approve {ident}`")
                lines.append(f'  - Reject: `bin/agent-memory-cli proposals reject {ident} --reason "..."`')
    lines.extend(["", "## Stale Memory Hygiene Alerts", ""])
    stale = []
    for note in active:
        meta = note.meta
        warning = mcp.compute_stale_warning(
            meta.get("type") or "source",
            meta.get("authority_level") or meta.get("authority") or "trusted_source",
            meta.get("last_validated_at"), meta.get("updated_at"),
        )
        if warning:
            stale.append((warning["days_since"], warning["threshold_days"], note))
    for days, threshold, note in sorted(stale, key=lambda entry: (-entry[0], entry[2].path)):
        lines.append(f"- {mcp.obsidian_wikilink(note.path.as_posix(), note.id)} — {days} days (threshold {threshold})")
    if not stale:
        lines.append("No active memories exceed their staleness threshold.")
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

    def link(note):
        return mcp.obsidian_wikilink(note.path.as_posix(), note.id)

    by_id = {note.id: note for note in notes}
    edges = set()
    for note in notes:
        supersedes = note.meta.get("supersedes") or []
        if isinstance(supersedes, str):
            supersedes = [supersedes]
        for ident in supersedes if isinstance(supersedes, list) else []:
            if str(ident) in by_id:
                edges.add((link(note), link(by_id[str(ident)])))
        successor = str(note.meta.get("superseded_by") or "")
        if successor in by_id:
            edges.add((link(by_id[successor]), link(note)))
    lines.extend(["", "## Supersession and recall", ""])
    lines.extend(f"- {new} -> {old}" for new, old in sorted(edges))
    if not edges:
        lines.append("No recorded supersession or recall links.")

    lines.extend(["", "## Captured evidence", ""])
    index = mcp.read_source_index()
    sources = {note.path.as_posix(): note for note in notes if note.path.parts[0] == "sources"}
    source_ids = {note.id: note for note in sources.values()}
    evidence = []
    for node in notes:
        if node.path.parent != Path("inbox/needs-review"):
            continue
        source_id = str(node.meta.get("source_id") or index["nodes"].get(node.id, {}).get("source_id") or "")
        indexed_path = index["sources"].get(source_id, {}).get("path")
        source = sources.get(indexed_path) or source_ids.get(source_id)
        if source:
            evidence.append(f"- {link(node)} -> {link(source)}")
    lines.extend(evidence or ["No captured evidence links."])
    return "\n".join(lines) + "\n"


def bases_view(status, title, columns):
    order = ", ".join(["file.name", *(f"note.{column}" for column in columns.split())])
    return f"""filters:
  and:
    - not:
        - 'file.inFolder("obsidian")'
    - 'status == "{status}"'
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
    if not isinstance(data, dict):
        raise ValueError(f"Obsidian settings must be a JSON object: {path.name}")
    return data


def hub_group(items):
    return next((item for item in items if isinstance(item, dict)
                 and item.get("type") == "group" and item.get("title") == "Agent Memory Hub"), None)


def bookmark_paths(group):
    return {str(item.get("path")) for item in group["items"] if isinstance(item, dict) and item.get("type") == "file"}


def configure(root, force_colors):
    directory = private_directory(root / ".obsidian")
    graph_path = directory / "graph.json"
    bookmarks_path = directory / "bookmarks.json"
    graph = read_config(graph_path, {})
    bookmarks = read_config(bookmarks_path, {"items": []})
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
    views = root / "obsidian"
    return {
        "obsidian_dir_present": directory.is_dir(),
        "views_synced": not views.is_symlink() and all((views / name).is_file() for name in VIEWS),
        "graph_color_groups": len(colors) if isinstance(colors, list) else 0,
        "bookmarks_configured": bookmarks,
        "active_count": len(active_notes(notes)),
        "pending_proposals_count": len(pending_notes(notes, "proposals")),
        "needs_review_count": len(pending_notes(notes, "needs-review")),
        "gitignore_protected": gitignore_protected(root),
    }


def sync_views(root, mcp, configure_vault=False, force_colors=False):
    root = Path(root).resolve()
    with vault_lock(root):
        directory = private_directory(root / "obsidian")
        directory.chmod(0o700)
        mcp.refresh_index()
        notes = vault_notes(root, mcp)
        active = active_notes(notes)
        with closing(mcp.connect_db()) as conn:
            private_write(directory / "Dashboard.md", dashboard(
                root, mcp, conn, active, pending_notes(notes, "proposals"), pending_notes(notes, "needs-review"),
            ))
        private_write(directory / "Lineage-Graph.md", lineage_graph(mcp, notes, active))
        private_write(directory / "Active-Memories.base", bases_view(
            "active", "Active Canonical Memories", "title project type sensitivity authority_level updated_at",
        ))
        private_write(directory / "Review-Inbox.base", bases_view(
            "proposed", "Pending Review Queue", "title project type sensitivity proposed_by created_at",
        ))
        if configure_vault:
            configure(root, force_colors)
        return status(root, mcp, notes)


def add_parser(groups):
    obsidian = groups.add_parser("obsidian", help="Build and inspect local Obsidian governance views")
    sub = obsidian.add_subparsers(dest="action", required=True)
    sync = sub.add_parser("sync", help="Rebuild the gitignored Obsidian views")
    sync.add_argument("--configure-vault", action="store_true", help="Add graph colors and Hub bookmarks")
    sync.add_argument("--force-colors", action="store_true", help="Replace graph colors when configuring the vault")
    sub.add_parser("status", help="Report view, vault configuration, and inbox status as JSON")
