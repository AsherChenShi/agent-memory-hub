"""Index checkpoints are disposable. Never use these signatures as evidence of approval."""
from contextlib import contextmanager
import json
import os
import memory_runtime_lock as locks
from memory_episodes import safe_path


def signature(path):
    s = path.stat()
    return ":".join(map(str, (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)))


class Checkpoint:
    def __init__(self, db, force):
        self.db = db
        self.force = force or os.environ.get("AMH_VERIFY_INDEX") == "1"
        db.execute("CREATE TABLE IF NOT EXISTS indexed_stats(path TEXT PRIMARY KEY, signature TEXT, hash TEXT)")
        self.files = dict(db.execute("""SELECT s.path,s.signature FROM indexed_stats s JOIN files f
            ON f.path=s.path AND f.file_hash=s.hash JOIN memories m ON m.path=s.path"""))

    def update(self, relative, path, run):
        before = signature(path)
        if not self.force and not path.is_symlink() and self.files.get(relative) == before:
            return False
        changed = run()
        if signature(path) != before:
            raise RuntimeError("source changed during indexing, retry")
        self.db.execute("""INSERT OR REPLACE INTO indexed_stats(path,signature,hash)
                           SELECT path,?,file_hash FROM files WHERE path=?""", (before, relative))
        return changed

    def close(self):
        self.db.execute("DELETE FROM indexed_stats WHERE path NOT IN (SELECT path FROM files)")


@contextmanager
def readonly(root):
    """Never create a lock or replay a pending transaction in strict mode."""
    path = safe_path(root, "indexes/memory-write.lock")
    def verify():
        for journal in safe_path(root, "inbox/transactions").glob("*.json"):
            if json.loads(journal.read_text(encoding="utf-8"))["state"] not in {"committed", "rolled_back"}:
                raise RuntimeError("writer recovery required")
    if not path.exists():
        verify()
        yield
        if path.exists():
            raise RuntimeError("concurrent write, retry")
        return
    with path.open("rb") as handle:
        locks.flock(handle, locks.LOCK_SH)
        try:
            verify()
            yield
        finally:
            locks.flock(handle, locks.LOCK_UN)
