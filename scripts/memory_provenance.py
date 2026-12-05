"""Resolve memory lineage to independent source and episode references."""
from functools import lru_cache
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import posixpath
import re
from urllib.parse import urlsplit, urlunsplit

from memory_episodes import read_events
from memory_trace import references

SOURCE_ID = re.compile(r"src_[A-Za-z0-9_.-]+")
EVENT_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}:[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
CONTENT_HASH = re.compile(r"(?:sha256:)?([a-fA-F0-9]{64})")


def normalize_ref(value):
    ref = value.strip()
    if ref.startswith(("http://", "https://")):
        try:
            url = urlsplit(ref)
        except ValueError:
            return ref
        return urlunsplit((url.scheme, url.netloc.lower(), url.path or "/", url.query, ""))
    if "/" in ref and not ref.startswith("/"):
        ref = posixpath.normpath(ref)
        if ref.startswith("sources/"):
            stem = Path(ref).stem
            if SOURCE_ID.fullmatch(stem):
                return stem
    if match := CONTENT_HASH.fullmatch(ref):
        return "sha256:" + match[1].lower()
    return ref


def evidence_refs(value):
    return {ref for raw in references(value) if (ref := normalize_ref(raw))}


def markdown_notes(root, split_frontmatter, directory, *, recursive=False):
    base = root / directory
    if base.resolve() != base:
        raise ValueError("memory directory must not use symbolic links")
    paths = base.rglob("*.md") if recursive else base.glob("*.md")
    for path in sorted(paths):
        if path.is_file() and path.resolve() == path:
            meta, body = split_frontmatter(path.read_text(encoding="utf-8"))
            if meta.get("id"):
                yield path, meta, body


class RootProvenance:
    """Cache Markdown and episode lookups for one review or write operation."""

    def __init__(self, root, split_frontmatter):
        self.root = Path(root).resolve()
        self.split_frontmatter = split_frontmatter
        self.notes = None
        self.predecessors = {}
        self.events = {}
        self.source_aliases = None

    def memory_notes(self):
        if self.notes is None:
            self.notes = {}
            for directory in ("wiki", "projects", "inbox/rejected", "inbox/proposals"):
                for path, meta, _ in markdown_notes(self.root, self.split_frontmatter, directory, recursive=True):
                    self.notes.setdefault(meta["id"], meta)
                    self.notes[path.relative_to(self.root).as_posix()] = meta
                    if meta.get("status") == "superseded" and meta.get("superseded_by"):
                        self.predecessors.setdefault(meta["superseded_by"], []).append("memory:" + meta["id"])
        return self.notes

    def canonical_source(self, ref):
        if self.source_aliases is None:
            self.source_aliases = {}
            for _, meta, _ in markdown_notes(self.root, self.split_frontmatter, "sources", recursive=True):
                source_id = str(meta["id"])
                if SOURCE_ID.fullmatch(source_id):
                    for key in ("source_url", "content_hash", "content_sha256"):
                        value = meta.get(key)
                        if isinstance(value, str) and value.strip():
                            self.source_aliases.setdefault(normalize_ref(value), source_id)
        return self.source_aliases.get(ref, ref)

    def project_events(self, project):
        if project not in self.events:
            self.events[project] = {
                event["session_id"] + ":" + event["event_id"]: event
                for event in read_events(self.root, project)
            }
        return self.events[project]

    def resolve(self, item_or_refs, *, project=""):
        roots, seen = set(), set()
        stack = [(item_or_refs, project)]
        while stack:
            item, project = stack.pop()
            if isinstance(item, dict):
                project = item.get("project") or project
                for key in ("evidence_refs", "supersedes", "derived_from", "source_id"):
                    stack.append((item.get(key), project))
                if item.get("id"):
                    self.memory_notes()
                    stack.append((self.predecessors.get(item["id"]), project))
                continue
            for ref in evidence_refs(item):
                key = (project, ref)
                if key in seen:
                    continue
                seen.add(key)
                if SOURCE_ID.fullmatch(ref):
                    roots.add(ref)
                elif CONTENT_HASH.fullmatch(ref) or ref.startswith(("http://", "https://")):
                    roots.add(self.canonical_source(ref))
                elif ref.startswith("sources/"):
                    path = self.root / ref
                    if path.is_file() and path.resolve() == path and path.suffix != ".jsonl":
                        roots.add(ref)
                elif ref.startswith("memory:") or ref.startswith("prop_") or ref.endswith(".md"):
                    note = self.memory_notes().get(ref.removeprefix("memory:"))
                    if note:
                        stack.append((note, project))
                elif EVENT_REF.fullmatch(ref):
                    projects = [project] if project else sorted(
                        path.name for path in (self.root / "sources/conversations").glob("*") if path.is_dir()
                    )
                    matches = [event for name in projects if (event := self.project_events(name).get(ref))]
                    if len(matches) == 1 and not matches[0].get("is_recall_echo"):
                        roots.add(ref)
        return roots


@lru_cache(maxsize=1)
def frontmatter_parser():
    path = Path(__file__).resolve().parents[1] / "bin" / "agent-memory-mcp"
    loader = SourceFileLoader("_memory_provenance_mcp", str(path))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module.split_frontmatter


def resolve_root_provenance(vault_root, item_or_refs, *, mcp=None, project=""):
    parser = frontmatter_parser() if mcp is None else mcp.split_frontmatter
    return RootProvenance(vault_root, parser).resolve(item_or_refs, project=project)
