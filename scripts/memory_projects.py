"""Optional, local, operator-controlled project registry. No heuristic fallback once configured."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import NamedTuple

from memory_v11 import enabled


class MixedRoots(ValueError):
    """A transcript cannot bootstrap mappings for multiple workspaces."""


class Registry(NamedTuple):
    aliases: dict
    paths: dict
    revision: str
    ignored: tuple
    document: dict

    @property
    def automatic(self):
        return self.document.get("auto_register", False)

    @property
    def guarded(self):
        return self.automatic or bool(self.ignored)

    def excludes(self, path):
        return any(path.is_relative_to(base) for base in self.ignored)

    def anchor(self, cwd):
        if not cwd or not Path(cwd).is_absolute():
            return None
        try:
            path = Path(cwd).resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        if self.excludes(path):
            return None
        return next((p for p in (path, *path.parents) if p in self.paths), None)


def registry(root):
    file = root / "indexes/projects.local.json"
    if file.parent.is_symlink() or file.is_symlink():
        raise ValueError("unsafe project registry")
    if not file.exists():
        if os.getenv("AMH_AUTO_REGISTER") == "1":
            # Suppress legacy inference even on a rejected first request.
            return validate(b'{"version":1,"projects":[],"auto_register":true}')
        return None
    return validate(file.read_bytes())


def validate(source):
    obj = json.loads(source)
    if (not isinstance(obj, dict) or type(obj.get("version")) is not int
            or obj["version"] != 1 or not isinstance(obj.get("projects"), list)):
        raise ValueError("invalid project registry")
    ignored = obj.get("ignored_roots", [])
    if (type(obj.get("auto_register", False)) is not bool or not isinstance(ignored, list)
            or any(not isinstance(p, str) or not Path(p).is_absolute() for p in ignored)):
        raise ValueError("invalid registration policy")
    aliases, paths = {}, {}
    for entry in obj["projects"]:
        if (not isinstance(entry, dict) or not isinstance(entry.get("id"), str)
                or not isinstance(entry.get("roots"), list) or not entry["roots"]
                or not isinstance(entry.get("aliases", []), list)):
            raise ValueError("invalid project entry")
        name = entry["id"]
        if not all(isinstance(entry.get(k), str) and entry[k].strip()
                   for k in ("confirmed_by", "confirmed_at")):
            raise ValueError("unconfirmed project")
        for alias in [name, *entry.get("aliases", [])]:
            if not isinstance(alias, str) or alias.casefold() == "unassigned":
                raise ValueError("reserved project name")
            if not re.fullmatch(r"[\w.-]+", alias) or alias in (".", "..") or alias.casefold() in aliases:
                raise ValueError("ambiguous project alias")
            aliases[alias.casefold()] = name
        for directory in entry["roots"]:
            if not isinstance(directory, str):
                raise ValueError("invalid project root")
            path = Path(directory).resolve()
            if not Path(directory).is_absolute() or path.parent == path or path in paths:
                raise ValueError("ambiguous project root")
            paths[path] = name
    return Registry(aliases, paths, hashlib.sha256(source).hexdigest(),
                    tuple(Path(p).resolve() for p in ignored), obj)


def match(data, cwd):
    return data.paths.get(data.anchor(cwd))


def save_registration(root, data, path, project, by):
    """Caller holds the vault lock and has checked whether extending a project is allowed."""
    from memory_episodes import private_write
    doc = data.document if data else {"version": 1, "projects": []}
    entry = next((row for row in doc["projects"] if row["id"] == project), None)
    if entry is None:
        entry = {"id": project, "roots": []}
        doc["projects"].append(entry)
    entry["roots"].append(str(path))
    entry.update(confirmed_by=by.strip(), confirmed_at=datetime.now(timezone.utc).isoformat())
    raw = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
    updated = validate(raw)
    private_write(root / "indexes/projects.local.json", raw)
    return updated


def _git_root(path):
    """Search canonical ancestors without consulting Git's repository overrides."""
    ceilings = {Path(p).resolve() for p in os.getenv("GIT_CEILING_DIRECTORIES", "").split(os.pathsep)
                if Path(p).is_absolute()}
    for directory in (path, *path.parents):
        if directory == directory.parent or (directory != path and directory in ceilings):
            break
        marker = directory / ".git"
        if marker.is_symlink():
            return None
        if marker.is_dir():
            return directory
        if marker.is_file():
            with marker.open("rb") as handle:
                line = handle.readline(4096).rstrip(b"\r\n")
            target = line.removeprefix(b"gitdir: ")
            if target and target != line and (directory / os.fsdecode(target)).is_dir():
                return directory
            return None
    return None


def _candidate(root, data, cwd):
    if not data or not data.automatic or not cwd or not Path(cwd).is_absolute():
        return None
    try:
        path = Path(cwd).resolve(strict=True)
        if not path.is_dir() or data.excludes(path) or match(data, path):
            return None
        repo = _git_root(path)
        if repo is None:
            return None
        home = Path.home()
        broad = [home, home / "Documents", home / "Desktop", home / "Downloads",
                 Path("/tmp"), Path("/private/tmp"), Path("/var"), Path("/private/var")]
        if os.getenv("TMPDIR"):
            broad.append(Path(os.environ["TMPDIR"]))
        blocked = [root, *(home / name for name in
                          (".codex", ".gemini", ".claude", "WorkBuddy", "WorkBuddy AI"))]
        if any(repo == p.resolve() for p in broad) or any(
                path.is_relative_to(p.resolve()) for p in blocked):
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    name = re.sub(r"[^\w.-]+", "-", repo.name.lower()).strip("-.")
    if not name or name == "unassigned" or name.casefold() in data.aliases:
        return None
    return repo, name


def registry_for_cwd(root, cwd, project=None, *, batch=()):
    """Only host-provided directories may create mappings. Never extend an existing id."""
    data = registry(root)
    if ("AMH_WORKSPACE_LOCK" in os.environ or "AMH_BOUND_CWD" in os.environ
            or project == "" or not data or not data.automatic):
        return data
    candidate = _candidate(root, data, cwd)
    others = set(batch) - {cwd}
    if any(_candidate(root, data, path) != candidate for path in others):
        raise MixedRoots("conflicting workspaces")
    if not candidate or (project is not None and str(project).casefold() != candidate[1].casefold()):
        return data
    from memory_episodes import vault_lock
    with vault_lock(root):
        # A racing writer may have claimed the name, changed policy or moved the root.
        data = registry(root)
        if any(_candidate(root, data, path) != candidate for path in (cwd, *others)):
            return data
        return save_registration(root, data, *candidate, "auto:git-root")


def normalize(root, args, *, register=True):
    from memory_workspace import checked_registry
    if args.get("project") is not None and not isinstance(args["project"], str):
        raise ValueError("invalid project")
    data = checked_registry(root, args, register=register)
    # A dedicated stdio server may be started by its host for a single root.
    # No tool arguments or user text can select this value.
    bound = os.environ.get("AMH_BOUND_CWD")
    if bound is not None:
        path = Path(bound)
        if not (data and path.is_absolute() and path.is_dir()):
            raise ValueError("host binding requires a registered workspace")
        locked = match(data, bound)
        caller = args.get("cwd")
        if (not locked or (caller and (not Path(caller).is_dir() or match(data, caller) != locked))):
            raise ValueError("unknown or conflicting project")
        if not caller:
            args = dict(args, cwd=str(path.resolve()))
    if args.get("project") == "":
        return args
    if not data:
        return args
    declared = args.get("project")
    mapped = match(data, args.get("cwd"))
    name = data.aliases.get(str(declared).casefold()) if declared else mapped
    scoped = enabled() or data.guarded or os.getenv("AMH_AUTO_PROJECT_POLICY") == "bound"
    unknown_cwd = scoped and args.get("cwd") and not mapped
    if declared and (not name or unknown_cwd or (mapped and mapped != name)):
        raise ValueError("unknown or conflicting project")
    if unknown_cwd and data.guarded:
        return dict(args, project="")
    return dict(args, project=name) if name else args


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Preview mappings without modifying records")
    parser.add_argument("cwd", nargs="+")
    data = registry(Path(__file__).resolve().parents[1])
    print(json.dumps({"revision": data.revision if data else None,
                      "matches": [match(data, p) if data else None for p in parser.parse_args().cwd]}))
