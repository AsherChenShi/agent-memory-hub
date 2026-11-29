"""Install and remove bundled starter memories in a local vault."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import sqlite3
import sys

from memory_episodes import clean_content, private_write, vault_lock
from memory_startup import reject_symlinks


@dataclass(frozen=True)
class Pack:
    id: str
    version: str
    title: str
    description: str
    sources: tuple

    @property
    def target_dir(self):
        return Path("wiki") / "packs" / self.id

    def target(self, root):
        target = root / self.target_dir
        reject_symlinks(root, [target])
        if target.exists() and not target.is_dir():
            raise ValueError(f"Pack target must be a directory: {self.target_dir}")
        return target

    def expected_notes(self, root, mcp):
        notes = {}
        for source in self.sources:
            reject_symlinks(root, [source])
            if not source.is_file():
                raise ValueError(f"Pack template must be a regular file: {source.relative_to(root)}")
            try:
                text = clean_content(source.read_text(encoding="utf-8"))
                metadata, body = mcp.split_frontmatter(text)
                if not metadata or not body.strip():
                    raise ValueError("expected Markdown frontmatter and a body")
                metadata.update(pack_id=self.id, pack_version=self.version)
                notes[source.name] = clean_content(mcp.markdown_with_frontmatter(metadata, body))
            except ValueError as error:
                raise ValueError(f"Invalid pack template {source.relative_to(root)}: {error}") from error
        return notes


def catalog(root):
    directory = root / "packs"
    reject_symlinks(root, [directory])
    packs = {}
    for path in sorted(directory.glob("*/pack.json")):
        reject_symlinks(root, [path])
        pack_id = path.parent.name
        fields = ("id", "version", "title", "description")
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if (not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", pack_id)
                or pack_id == "all" or not isinstance(manifest, dict)
                or manifest.get("id") != pack_id
                or any(not isinstance(manifest.get(field), str) or not manifest[field].strip()
                       for field in fields)):
            raise ValueError(f"Invalid pack manifest: {path.relative_to(root)}")
        sources = tuple(sorted(path.parent.glob("*.md")))
        if not sources:
            raise ValueError(f"No Markdown templates in pack: {pack_id}")
        packs[pack_id] = Pack(**{field: manifest[field] for field in fields}, sources=sources)
    return packs


def select_packs(root, *names):
    available = catalog(root)
    names = tuple(dict.fromkeys(name.strip() for name in names))
    if names == ("all",):
        if not available:
            raise ValueError("No starter packs available")
        return list(available.values())
    for name in names:
        if name not in available:
            raise ValueError(f"Unknown starter pack: {name!r}")
    return [available[name] for name in names]


def list_packs(root, mcp):
    entries = []
    for pack in catalog(root).values():
        target = pack.target(root)
        versions = []
        for source in pack.sources:
            destination = target / source.name
            if destination.is_symlink() or not destination.is_file():
                continue
            try:
                metadata, _ = mcp.split_frontmatter(destination.read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                continue
            version = metadata.get("pack_version")
            if metadata.get("pack_id") == pack.id and isinstance(version, str) and version:
                versions.append(version)
        installed = len(versions) == len(pack.sources) and len(set(versions)) == 1
        entries.append({
            "id": pack.id, "version": pack.version, "title": pack.title,
            "description": pack.description, "item_count": len(pack.sources),
            "installed": installed, "installed_version": versions[0] if installed else None,
            "target_dir": pack.target_dir.as_posix(),
        })
    return {"ok": True, "packs": entries}


def refresh(root, mcp, result, refresh_views=True):
    result["index"] = mcp.refresh_index()
    if refresh_views and (root / "obsidian").is_dir():
        import memory_obsidian
        try:
            result["obsidian"] = memory_obsidian.sync_views(root, mcp)
        except Exception as error:
            result["obsidian_warning"] = str(error)
    return result


def install(root, mcp, packs, *, force=False, refresh_views=True):
    with vault_lock(root):
        plans = []
        for pack in packs:
            target = pack.target(root)
            changed = {}
            for name, content in pack.expected_notes(root, mcp).items():
                destination = target / name
                reject_symlinks(root, [destination])
                if destination.exists():
                    if not destination.is_file():
                        raise ValueError(f"Pack note must be a regular file: {destination.relative_to(root)}")
                    if destination.read_bytes() == content.encode("utf-8"):
                        continue
                    if not force:
                        raise ValueError(f"Locally modified pack note: {destination.relative_to(root)}; use --force")
                changed[destination] = content
            plans.append((pack, changed))

        # Check every selected pack before the first write. Each replacement
        # is atomic, so a retry can keep any notes already written.
        entries = []
        for pack, changed in plans:
            for destination, content in changed.items():
                private_write(destination, content)
            entries.append({
                "id": pack.id, "version": pack.version, "target_dir": pack.target_dir.as_posix(),
                "status": "installed" if changed else "unchanged", "written": len(changed),
            })
        return refresh(root, mcp, {"ok": True, "packs": entries}, refresh_views=refresh_views)


def remove(root, mcp, pack_id, *, force=False):
    with vault_lock(root):
        pack = catalog(root).get(pack_id)
        if pack is None:
            raise ValueError(f"Unknown starter pack: {pack_id!r}")
        target = pack.target(root)
        existed = target.is_dir()
        if existed:
            if not force:
                expected = pack.expected_notes(root, mcp)
                for path in sorted(target.iterdir()):
                    content = expected.get(path.name)
                    if (content is None or path.is_symlink() or not path.is_file()
                            or path.read_bytes() != content.encode("utf-8")):
                        raise ValueError(f"Unmanaged or modified pack file: {path.relative_to(root)}; use --force")
            shutil.rmtree(target)
        return refresh(root, mcp, {"ok": True, "packs": [{
            "id": pack.id, "target_dir": pack.target_dir.as_posix(),
            "status": "removed" if existed else "not_installed",
        }]})


def add_parser(groups):
    packs = groups.add_parser("packs", help="Manage bundled starter guardrail packs")
    actions = packs.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="List starter packs and installed versions")
    installation = actions.add_parser("install", help="Install a starter pack or all packs")
    selection = installation.add_mutually_exclusive_group(required=True)
    selection.add_argument("pack_id", nargs="?", metavar="PACK_ID")
    selection.add_argument("--all", action="store_true", help="Install all available packs")
    removal = actions.add_parser("remove", help="Remove an installed starter pack")
    removal.add_argument("pack_id", metavar="PACK_ID")
    for parser in (listing, installation, removal):
        parser.add_argument("--json", action="store_true", help="Emit JSON")
    for parser in (installation, removal):
        parser.add_argument("--force", action="store_true", help="Replace or remove locally modified pack files")


def dispatch(args, root, get_mcp):
    try:
        mcp = get_mcp()
        if args.action == "list":
            result = list_packs(root, mcp)
        elif args.action == "install":
            packs = select_packs(root, "all" if args.all else args.pack_id)
            result = install(root, mcp, packs, force=args.force)
        else:
            result = remove(root, mcp, args.pack_id, force=args.force)
    except (OSError, ValueError, sqlite3.Error) as error:
        result = {"ok": False, "error": str(error)}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif not result["ok"]:
        print(result["error"], file=sys.stderr)
    else:
        for entry in result["packs"]:
            if args.action == "list":
                state = f"installed {entry['installed_version']}" if entry["installed"] else "available"
                print(f"{entry['id']} {entry['version']} ({state}, {entry['item_count']} memories) · {entry['title']}")
                print(f"  {entry['description']}")
            else:
                print(f"{entry['id']}: {entry['status']} ({entry['target_dir']})")
        if "obsidian_warning" in result:
            print(f"Obsidian view refresh failed: {result['obsidian_warning']}", file=sys.stderr)
    return 0 if result["ok"] else 1
