"""Private local backup. Restore to a new shadow directory only. No checkout or live switch."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
from memory_episodes import private_write
from memory_model_gateway import load_engine
from memory_projection import readonly
from secret_scan import scan_text

CORE = ("wiki", "agents", "profile", "projects", "policies", "inbox/transactions", "inbox/rejected")
STATE = ("logs/tombstones.jsonl", "logs/memory-feedback.ndjson", "logs/feedback.jsonl",
         "logs/emergency-state.json", "indexes/projects.local.json", "indexes/conflict-dismissals.json")
OPTIONAL = ("inbox/proposals", "inbox/needs-review", "sources/den")
EXT = {".md", ".json", ".jsonl", ".yaml", ".yml", ".txt"}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def allowed(name, extras):
    path = Path(name)
    if path.is_absolute() or path.as_posix() != name or "\\" in name or ":" in name:
        return False
    if any(part.startswith(".") for part in path.parts):
        return False
    return name in STATE or (path.suffix in EXT and
        any(name.startswith(prefix + "/") for prefix in CORE + (OPTIONAL if extras else ())))


def inventory(root, extras):
    for name in (*CORE, *(OPTIONAL if extras else ()), *STATE):
        path = root / name
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("snapshot source must not use links")
        for file in (path.rglob("*") if path.is_dir() else [path]):
            if file.is_symlink():
                raise ValueError("linked snapshot entry")
            key = file.relative_to(root).as_posix()
            if allowed(key, extras) and file.is_file():
                raw = file.read_bytes()
                if scan_text(raw.decode("utf8"), include_entropy=False):
                    raise ValueError("potential credential in snapshot input, inspect locally")
                yield key, raw


def inspect(root, extras, output=None):
    hashes = {}
    for name, raw in inventory(root, extras):
        hashes[name] = sha(raw)
        if output:
            blob = output / "objects" / hashes[name]
            if not blob.exists():
                private_write(blob, raw, overwrite=False)
    return hashes


@contextmanager
def stage(destination):
    if destination.is_symlink() or destination.exists() or not destination.parent.is_dir():
        raise ValueError("provide a new directory under an existing trusted parent")
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        temp = Path(folder).resolve()
        yield temp
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("destination changed")
        os.rename(temp, destination)


def validate_journals(root):
    for path in (root/"inbox/transactions").glob("*.json"):
        entry = json.loads(path.read_text(encoding="utf-8"))
        if entry.get("state") not in ("committed","rolled_back"):
            raise ValueError("unexpected journal state")
        for name, hashes in entry.get("revisions", {}).items():
            for side, key in (("before","parent_revision"),("after","revision")):
                text = entry["files"][name][side]
                if hashes[key] != (None if text is None else sha(text.encode())):
                    raise ValueError("journal hash mismatch")


def projection(root):
    m = load_engine()
    m.ROOT, m.DB_PATH, m.SOURCE_INDEX_PATH = root, root/"indexes/memory.sqlite", root/"indexes/source-index.json"
    m.lint_policies()
    m.refresh_index(include_den=True)
    with closing(m.connect_db()) as db:
        rows = list(map(tuple, db.execute("""SELECT id,status,m.path,file_hash FROM memories m
            JOIN files f ON f.path=m.path ORDER BY m.path,id""")))
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("projection integrity error")
        den = []
        for table in ("den_sources","evidence_spans","den_card_claims","den_claim_spans"):
            if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                rows_in_table = sorted(encode(tuple(row)).decode() for row in db.execute(f"SELECT * FROM {table}"))
                den.append((table, sha(encode(rows_in_table))))
    return dict(records=len(rows), revisions=sha(encode(rows)), bindings=sha(encode(den)))


def create(root, destination, *, extras=False):
    root = root.resolve()
    if not root.is_dir() or destination.resolve().is_relative_to(root):
        raise ValueError("snapshot requires a separate existing vault")
    with readonly(root), stage(destination) as out:
        validate_journals(root)
        files = inspect(root, extras, out)
        if not files or files != inspect(root, extras):
            raise ValueError("empty or changing snapshot")
        manifest = dict(format=1, files=files, extras=extras,
                        capture="private-local", raw_conversations=False,
                        engine=(Path(__file__).resolve().parents[1]/"VERSION").read_text(encoding="utf-8").strip())
        with tempfile.TemporaryDirectory(dir=out) as folder:
            copy_objects(out, Path(folder), manifest)
            manifest["projection"] = projection(Path(folder))
        raw = encode(manifest)
        private_write(out/"manifest.json", raw)
        return {"sha256":sha(raw), "files":len(files), **manifest["projection"]}


def copy_objects(source, target, manifest):
    for name, expected in manifest["files"].items():
        if not allowed(name, manifest["extras"]) or len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
            raise ValueError("invalid object reference")
        file = source/"objects"/expected
        if file.resolve() != file or not file.is_file():
            raise ValueError("missing or linked object")
        raw = file.read_bytes()
        if sha(raw) != expected:
            raise ValueError("object hash mismatch")
        private_write(target/name, raw, overwrite=False)


def restore(source, destination, expected, *, compare=None):
    source = source.resolve()
    if destination.resolve().is_relative_to(source) or (compare and destination.resolve().is_relative_to(compare.resolve())):
        raise ValueError("restore must be isolated")
    raw = (source/"manifest.json").read_bytes()
    if sha(raw) != expected:
        raise ValueError("manifest hash mismatch")
    manifest = json.loads(raw)
    if manifest.get("format") != 1 or type(manifest.get("extras")) is not bool:
        raise ValueError("unsupported snapshot")
    with stage(destination) as target:
        copy_objects(source, target, manifest)
        validate_journals(target)
        info = projection(target)
        if info != manifest["projection"] or inspect(target, manifest["extras"]) != manifest["files"]:
            raise ValueError("restored projection differs")
        if compare:
            live = compare.resolve()
            with readonly(live):
                if inspect(live, manifest["extras"]) != manifest["files"]:
                    raise ValueError("live data changed, take a new snapshot before rollback")
        return dict(info, shadow_only=True, live_compared=bool(compare), raw_evidence="not restored")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    backup = sub.add_parser("create")
    backup.add_argument("vault", type=Path)
    backup.add_argument("destination", type=Path)
    backup.add_argument("--with-review-and-den", action="store_true")
    rebuild = sub.add_parser("restore")
    rebuild.add_argument("source", type=Path)
    rebuild.add_argument("destination", type=Path)
    rebuild.add_argument("--sha256", required=True)
    rebuild.add_argument("--compare", type=Path)
    args = p.parse_args()
    if args.command == "create":
        print(json.dumps(create(args.vault, args.destination, extras=args.with_review_and_den)))
    else:
        print(json.dumps(restore(args.source, args.destination, args.sha256, compare=args.compare)))
