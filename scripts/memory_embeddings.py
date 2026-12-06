"""Derived local neural vectors and reciprocal rank fusion for canonical cards."""
import atexit
from collections import OrderedDict
from contextlib import closing
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import socket
import sqlite3
import struct
import subprocess
from threading import Lock
import time

from memory_overlay import local_path

MODEL = "intfloat/multilingual-e5-small"
MODEL_VERSION = MODEL + "@xenova-761b726-int8-384-v2"
DIMENSIONS = 384
ELIGIBLE = """m.status = 'active' AND m.sensitivity <> 'secret'
    AND (lower(m.path) GLOB 'wiki/*.md' OR lower(m.path) GLOB 'projects/*.md'
         OR lower(m.path) GLOB 'profile/*.md' OR lower(m.path) GLOB 'agents/*.md')"""
VECTOR_JOIN = """JOIN memory_embeddings v ON v.doc_id = m.id
    JOIN files vf ON vf.path = m.path AND vf.file_hash = v.source_hash"""
MIN_SIMILARITY = 0.70


class LocalEmbedder:
    def __init__(self, root):
        self.root = root
        self.lock = Lock()
        self.process = self.connection = self.reader = None
        self.retry_at = 0
        self.last_query = None
        self.review_cache = OrderedDict()

    def paths(self):
        assets = local_path(self.root, "indexes/vectors")
        python = assets / ".venv/bin/python"
        model = assets / "multilingual-e5-small"
        return python, model

    def available(self):
        try:
            python, model = self.paths()
            return (time.monotonic() >= self.retry_at and python.is_file()
                    and (model / "model.onnx").is_file() and (model / "tokenizer.json").is_file())
        except (ValueError, OSError):
            return False

    def close(self):
        if self.reader is not None:
            self.reader.close()
            self.connection.close()
            self.reader = self.connection = None
        if self.process is not None:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait()
            self.process = None

    def start(self):
        python, model = self.paths()
        parent, child = socket.socketpair()
        try:
            with child:
                self.process = subprocess.Popen(
                    [str(python), "-I", str(Path(__file__).with_name("memory_embedding_worker.py")), str(model)],
                    stdin=child, stdout=child, stderr=subprocess.DEVNULL,
                )
            parent.settimeout(30)
            self.connection = parent
            self.reader = parent.makefile("rb")
        except OSError:
            parent.close()
            raise

    def embed(self, texts, kind):
        with self.lock:
            if not self.available():
                return None
            if kind == "query" and self.last_query is not None and texts == self.last_query[0]:
                return self.last_query[1]
            try:
                if self.process is None:
                    self.start()
                self.connection.sendall(json.dumps({"kind": kind, "texts": texts}, ensure_ascii=False).encode() + b"\n")
                vectors = json.loads(self.reader.readline(400000))
                if len(vectors) != len(texts):
                    raise ValueError("wrong embedding batch size")
                result = [unit(vector) for vector in vectors]
                if kind == "query":
                    self.last_query = (texts, result)
                return result
            except (OSError, ValueError, TypeError):
                self.close()
                self.retry_at = time.monotonic() + 15
                return None


# Keep a warm worker per vault for the MCP and Web server lifetimes.
@lru_cache(maxsize=None)
def runtime(root):
    worker = LocalEmbedder(root)
    atexit.register(worker.close)
    return worker


def unit(values):
    if len(values) != DIMENSIONS:
        raise ValueError("wrong embedding dimensions")
    norm = math.sqrt(math.fsum(value * value for value in values))
    if not math.isfinite(norm) or norm == 0:
        raise ValueError("invalid embedding norm")
    return [value / norm for value in values]


def init_db(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS memory_embeddings (
        doc_id TEXT PRIMARY KEY, content_hash TEXT NOT NULL, source_hash TEXT NOT NULL,
        model_name TEXT NOT NULL, embedding BLOB NOT NULL
    )""")


def status(conn, embedder):
    eligible = conn.execute(f"SELECT COUNT(*) FROM memories m WHERE {ELIGIBLE}").fetchone()[0]
    indexed = conn.execute(f"""SELECT COUNT(*) FROM memories m {VECTOR_JOIN}
                               WHERE {ELIGIBLE} AND v.model_name = ?""", (MODEL_VERSION,)).fetchone()[0]
    available = embedder.available()
    return {"mode": "hybrid" if indexed and available else "lexical", "model": MODEL,
            "available": available, "indexed": indexed, "eligible": eligible}


def passage(title, summary, body):
    # Feed title, summary and additional detail without evicting the title from
    # the model window or repeatedly feeding an identical Markdown summary.
    summary = (summary or "").strip()
    body = (body or "").strip()
    tail = body.removeprefix(summary).strip() if summary else body
    return "\n".join(dict.fromkeys((title or "", summary[:650], tail[:1300]))).strip() or "(empty)"


def sync(conn, embedder):
    if not embedder.available():
        return {"computed": 0}
    candidates = conn.execute(f"""SELECT m.id, m.title, m.summary, m.body, f.file_hash,
       v.content_hash, v.model_name, v.source_hash
       FROM memories m JOIN files f ON f.path = m.path
       LEFT JOIN memory_embeddings v ON v.doc_id = m.id WHERE {ELIGIBLE}
       AND (v.doc_id IS NULL OR v.model_name <> ? OR v.source_hash <> f.file_hash)
       ORDER BY m.id""", (MODEL_VERSION,)).fetchall()
    pending = []
    for ident, title, summary, body, source_hash, old_hash, version, previous_source in candidates:
        text = passage(title, summary, body)
        content = json.dumps([title, summary, body], ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(content.encode()).hexdigest()
        if version == MODEL_VERSION and old_hash == digest:
            with conn:
                conn.execute(f"""UPDATE memory_embeddings SET source_hash = ?
                    WHERE doc_id = ? AND source_hash = ? AND model_name = ?
                    AND EXISTS (SELECT 1 FROM memories m JOIN files f ON f.path = m.path
                                WHERE m.id = ? AND f.file_hash = ? AND {ELIGIBLE})""",
                             (source_hash, ident, previous_source, MODEL_VERSION, ident, source_hash))
        else:
            pending.append((ident, digest, source_hash, text))
    computed = 0
    for start in range(0, len(pending), 8):
        batch = pending[start:start + 8]
        vectors = embedder.embed([entry[3] for entry in batch], "passage")
        if vectors is None:
            break
        with conn:
            for (ident, digest, source_hash, _), vector in zip(batch, vectors):
                cursor = conn.execute(f"""INSERT OR REPLACE INTO memory_embeddings
                    SELECT m.id, ?, ?, ?, ? FROM memories m JOIN files f ON f.path = m.path
                    WHERE m.id = ? AND f.file_hash = ? AND {ELIGIBLE}""",
                                      (digest, source_hash, MODEL_VERSION, struct.pack(f"<{DIMENSIONS}f", *vector),
                                       ident, source_hash))
                computed += cursor.rowcount
    return {"computed": computed}


def prune(conn):
    conn.execute(f"""DELETE FROM memory_embeddings WHERE NOT EXISTS (
        SELECT 1 FROM memories m WHERE m.id = doc_id AND {ELIGIBLE})""")


def review_similarity(conn, embedder, items):
    """Reuse canonical E5 vectors and keep pending-card vectors in process memory."""
    sync(conn, embedder)
    eligible = {item["path"] for item in items if item["path"].startswith("wiki/")}
    vectors = {
        path: struct.unpack(f"<{DIMENSIONS}f", blob)
        for path, blob in conn.execute(f"""SELECT m.path, v.embedding FROM memories m {VECTOR_JOIN}
            WHERE v.model_name = ? AND m.path GLOB 'wiki/*'""", (MODEL_VERSION,))
        if path in eligible and len(blob) == DIMENSIONS * 4
    }
    drafts = {item["path"]: passage(item["title"], item["summary"], item["body"]) for item in items
              if item["status"] == "proposed"}
    if drafts and embedder.available():
        cache = embedder.review_cache
        missing = list(dict.fromkeys(text for text in drafts.values() if text not in cache))
        for start in range(0, len(missing), 8):
            batch = missing[start:start + 8]
            results = embedder.embed(batch, "passage")
            if results is None:
                break
            cache.update(zip(batch, results))
        for path, text in drafts.items():
            if text in cache:
                vectors[path] = cache[text]
                cache.move_to_end(text)
        while len(cache) > 512:
            cache.popitem(last=False)

    def compare(left, right):
        if left in vectors and right in vectors:
            return min(1.0, math.fsum(a * b for a, b in zip(vectors[left], vectors[right])))
        return None

    return compare


def copy_cache(root, path, destination):
    """A simulation may reuse fresh durable vectors without modifying the vault."""
    try:
        path = local_path(root, path)
        if not path.is_file():
            return
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
            rows = source.execute("SELECT * FROM memory_embeddings WHERE model_name = ?", (MODEL_VERSION,))
            with destination:
                destination.executemany("INSERT INTO memory_embeddings VALUES (?, ?, ?, ?, ?)", rows)
    except (OSError, ValueError, sqlite3.Error):
        return


def cosine(vector, blob):
    if len(blob) != DIMENSIONS * 4:
        return -1.0
    return math.fsum(x * y for x, y in zip(vector, struct.unpack(f"<{DIMENSIONS}f", blob)))


def fusion(lexical_rank, semantic_rank, feedback=0.0, penalty=0.0):
    lexical = 1.15 / (16 + lexical_rank) if lexical_rank else 0.0
    semantic = 1.0 / (16 + semantic_rank) if semantic_rank else 0.0
    return (lexical + semantic) * (1.0 - min(0.05, penalty)) * (1.0 + 0.02 * max(-5.0, min(5.0, feedback)))
