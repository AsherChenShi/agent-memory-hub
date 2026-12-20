"""Local immutable runtime archives. Pair a runtime with a fresh data snapshot in a shadow directory."""
import argparse
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from zipfile import ZipFile
from memory_snapshot import private_write, restore, sha, stage

CODE = ("bin", "scripts", "integrations", "web", "gateway", "packs", "docs/startup")
FILES = ("VERSION", "LICENSE", "LICENSE-COMMERCIAL.md")
ROOT = Path(__file__).resolve().parents[1]
CLEAN_CORE = {
    "VERSION", "scripts/evaluate_live_scenarios.py",
    *(f"scripts/memory_{name}.py" for name in (
        "client_relations", "delivery", "disputes", "effects", "events", "expand", "inference_policy",
        "intent", "lexicon", "model_gateway", "native_task", "outcomes", "projection", "projects",
        "public_client", "receipt", "relation_audit", "relation_judge", "release", "review_card",
        "review_digest", "runtime_lock", "schedule", "snapshot", "task", "task_audit", "v11", "web",
        "workspace",
    )),
    *(f"web/{name}" for name in (
        "app.js", "graph.js", "graph-space.js", "index.html", "markdown.js", "review.js",
        "studio.js", "styles.css",
    )),
}


def runtime_path(name):
    path = Path(name)
    return (name in FILES or (name != "gateway/trusted-users.yaml" and len(path.parts) > 1 and (path.parts[0] in CODE or path.parts[:2] == ("docs", "startup"))
            and path.as_posix() == name and not any(p in ("..", "__pycache__") for p in path.parts)
            and "\\" not in name and ":" not in name and ".local." not in name and not name.endswith(".pyc")))


def verify(raw):
    with ZipFile(BytesIO(raw)) as archive:
        files = {}
        for i in archive.infolist():
            if i.is_dir():
                continue
            name = i.filename
            mode = i.external_attr >> 16
            if (not runtime_path(name) or stat.S_ISLNK(mode) or name in files
                    or i.file_size > 32*1024*1024):
                raise ValueError("unexpected runtime entry")
            files[name] = (archive.read(i), bool(mode & 0o111))
    if not {"bin/agent-memory-mcp","bin/agent-memory-cli","scripts/initialize_layout.py"} <= files.keys():
        raise ValueError("missing runtime")
    # Older recovery archives predate VERSION. Require the complete console
    # and runtime for Clean Core even when a damaged ZIP lost its version file.
    if ("scripts/memory_v11.py" in files or files.get("VERSION", (b"",))[0].strip().startswith(b"1.2.")):
        if not CLEAN_CORE <= files.keys():
            raise ValueError("incomplete Clean Core runtime")
    return files


def archive_for(ref, root=ROOT):
    def git(*cmd):
        return subprocess.check_output(["git", "-C", str(root), *cmd])
    commit = git("rev-parse","--verify","--end-of-options",ref+"^{commit}").decode().strip()
    paths = git("ls-tree","-r","-z","--name-only",commit,"--",*CODE,*FILES).decode().split("\0")
    raw = git("archive","--format=zip",commit,"--",*[name for name in paths if runtime_path(name)])
    return commit, raw


def build(ref, out, root=ROOT):
    commit, raw = archive_for(ref, root)
    files = verify(raw)
    version = files.get("VERSION", (b"0.4.0-base",))[0].decode().strip()
    private_write(out, raw, overwrite=False)
    return dict(commit=commit, sha256=sha(raw), version=version, paths=len(files), archive=out.name)


def prepare(archive, expected, snapshot, digest, compare, destination):
    """Freeze external writers until cutover. This function never changes the original."""
    raw = archive.read_bytes()
    if sha(raw) != expected:
        raise ValueError("runtime digest mismatch")
    files = verify(raw)
    paths = [compare.resolve(), snapshot.resolve()]
    if any(destination.resolve().is_relative_to(p) for p in paths):
        raise ValueError("shadow must be separate")
    with stage(destination) as temp:
        target = temp/"vault"
        report = restore(snapshot, target, digest, compare=compare)
        for name, (data, executable) in files.items():
            file = target/name
            private_write(file, data, overwrite=False)
            if executable:
                file.chmod(0o700)
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", AMH_VERIFY_INDEX="1")
        for cmd in (["scripts/initialize_layout.py"], ["bin/agent-memory-mcp","index"]):
            subprocess.run([sys.executable, "-B", *cmd], cwd=target, env=env, check=True,
                           capture_output=True, timeout=120)
        for name, (data, _) in files.items():
            if (target/name).read_bytes() != data:
                raise ValueError("runtime changed during validation")
        if any((target/name).exists() for name in ("indexes/delegations.key","logs/overlay-state.json")):
            raise ValueError("unexpected runtime authority")
        return dict(report, runtime_sha256=expected, data_sha256=digest, switch_performed=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    package = commands.add_parser("build")
    package.add_argument("ref")
    package.add_argument("out", type=Path)
    trial = commands.add_parser("prepare")
    trial.add_argument("archive", type=Path)
    trial.add_argument("snapshot", type=Path)
    trial.add_argument("destination", type=Path)
    trial.add_argument("--compare", required=True, type=Path)
    trial.add_argument("--code-sha256", required=True)
    trial.add_argument("--data-sha256", required=True)
    args = parser.parse_args()
    if args.command == "build":
        result = build(args.ref, args.out)
    else:
        result = prepare(args.archive,args.code_sha256,args.snapshot,args.data_sha256,args.compare,args.destination)
    print(json.dumps(result))
