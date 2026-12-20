"""Atomic project registration, preview and one dedicated MCP stdio server per workspace."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import memory_projects
from memory_v11 import enabled


LOCK = "AMH_WORKSPACE_LOCK"
BOUND = "AMH_BOUND_CWD"
INVALID = (OSError, TypeError, ValueError, KeyError, AttributeError, RuntimeError)


class Refused(ValueError):
    """Status safe to return outside the host. Never include names or paths."""


def required_registry(root, cwd=None, project=None):
    try:
        data = memory_projects.registry_for_cwd(root, cwd, project)
    except ValueError as exc:
        if str(exc) == "unconfirmed project":
            raise Refused("unconfirmed") from None
        raise
    if not data:
        raise Refused("unregistered")
    return data


def _location(data, cwd, project=None):
    path = Path(cwd)
    if not path.is_absolute() or not path.is_dir():
        raise Refused("unregistered")
    resolved = path.resolve(strict=True)
    anchor = data.anchor(resolved)
    if anchor is None:
        raise Refused("unregistered")
    if project is not None and data.aliases.get(str(project).casefold()) != data.paths[anchor]:
        raise Refused("conflict")
    return anchor, resolved


def preview(root, cwd, project=None):
    """Classify a host assertion without granting or persisting a binding."""
    try:
        _location(required_registry(root), cwd, project)
        return "confirmed"
    except Refused as exc:
        return str(exc)
    except INVALID:
        return "conflict"


def _identity(directory):
    stat = directory.stat()
    return str(directory), stat.st_dev, stat.st_ino


def _stamp(data, anchor, cwd):
    # The stamp detects drift, not authority. Only the trusted host can
    # configure the subprocess environment, never MCP tool arguments.
    project = data.paths[anchor]
    roots = sorted((str(path), owner) for path, owner in data.paths.items()
                   if owner == project or cwd.is_relative_to(path) or path.is_relative_to(anchor))
    aliases = sorted(alias for alias, owner in data.aliases.items() if owner == project)
    fields = [project, _identity(anchor), _identity(cwd), roots, aliases]
    return sha256(json.dumps(fields).encode()).hexdigest()


def launch_environment(root, cwd, project=None):
    if LOCK in os.environ or BOUND in os.environ:
        raise Refused("conflict")
    try:
        if not enabled():
            raise Refused("conflict")
        data = required_registry(root, cwd, project)
        anchor, resolved = _location(data, cwd, project)
        return {**os.environ, LOCK: _stamp(data, anchor, resolved), BOUND: str(cwd),
                "AMH_AUTO_PROJECT_POLICY": "bound"}
    except Refused:
        raise
    except INVALID:
        raise Refused("conflict") from None


def checked_registry(root, args, *, register=True):
    """Revalidate the host lock for every normalized call, including memory.get."""
    if LOCK not in os.environ:
        if not register or args.get("strict_read") or "delegation_token" in args:
            return memory_projects.registry(root)
        return memory_projects.registry_for_cwd(root, args.get("cwd"), args.get("project"))
    try:
        if enabled():
            data = required_registry(root)
            host, cwd = _location(data, os.environ[BOUND], args.get("project") or None)
            caller = args.get("cwd") or os.environ[BOUND]
            if host == _location(data, caller)[0] and _stamp(data, host, cwd) == os.environ[LOCK]:
                return data
    except INVALID:
        pass
    raise ValueError("unknown or conflicting project")


def register(root, cwd, project, by):
    from memory_episodes import vault_lock
    path = Path(cwd).resolve(strict=True)
    if not path.is_dir() or not isinstance(by, str) or not by.strip():
        raise ValueError("invalid registration")
    with vault_lock(root):
        memory_projects.save_registration(root, memory_projects.registry(root), path, project, by)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "invalid workspace arguments\n")


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=("preview", "serve", "register"))
    parser.add_argument("cwd", nargs="+")
    parser.add_argument("--project", help="Optional expected confirmed project or alias")
    parser.add_argument("--by")
    options = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if options.mode == "preview":
        print(json.dumps({"statuses": [preview(root, path, options.project) for path in options.cwd]}))
        return 0
    if len(options.cwd) != 1:
        parser.error("one workspace per process")
    try:
        if options.mode == "register":
            if not options.project or not options.by:
                parser.error("registration requires project and operator")
            register(root, options.cwd[0], options.project, options.by)
            print("registered")
            return 0
        env = launch_environment(root, options.cwd[0], options.project)
        cmd = [sys.executable, "-IB", str(root / "bin/agent-memory-mcp"), "serve"]
        os.execve(sys.executable, cmd, env)
    except Refused as exc:
        print(str(exc), file=sys.stderr)
    except INVALID:
        print("workspace operation failed", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
