"""Derived local neural vectors and reciprocal rank fusion for canonical cards."""
import atexit
from collections import OrderedDict
from contextlib import closing
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import sqlite3
import struct
import subprocess
from threading import Lock
import time

from memory_overlay import local_path
from memory_similarity import content_parts

MODEL = "intfloat/multilingual-e5-small"
MODEL_VERSION = MODEL + "@xenova-761b726-int8-384-v2"
DIMENSIONS = 384
SPAN_BATCH_SIZE = 32
MODEL_SPECS = {
    "bge-m3": {
        "dir_name": "bge-m3",
        "model": "BAAI/bge-m3",
        "version": "BAAI/bge-m3@onnx-int8-1024-v1",
        "dimensions": 1024,
    },
    "multilingual-e5-small": {
        "dir_name": "multilingual-e5-small",
        "model": MODEL,
        "version": MODEL_VERSION,
        "dimensions": DIMENSIONS,
    },
}


def resolve_spec(root):
    assets = local_path(root, "indexes/vectors")
    pref = os.environ.get("AGENT_MEMORY_EMBEDDING_MODEL", "multilingual-e5-small").strip().casefold()
    if pref in MODEL_SPECS:
        return MODEL_SPECS[pref]
    if pref == "auto":
        bge_dir = assets / MODEL_SPECS["bge-m3"]["dir_name"]
        if (bge_dir / "model.onnx").is_file() and (bge_dir / "tokenizer.json").is_file():
            return MODEL_SPECS["bge-m3"]
    return MODEL_SPECS["multilingual-e5-small"]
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

    def spec(self):
        return resolve_spec(self.root)

    @property
    def model_name(self):
        return self.spec()["model"]

    @property
    def model_version(self):
        return self.spec()["version"]

    @property
    def dimensions(self):
        return self.spec()["dimensions"]

    def paths(self):
        assets = local_path(self.root, "indexes/vectors")
        python = assets / ".venv/bin/python"
        model = assets / self.spec()["dir_name"]
        return python, model

    def available(self):
        from memory_inference_policy import client_only
        if client_only(self.root):
            return False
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

    def embed_spans(self, pairs):
        return self.embed(pairs, "den_passage")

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
                vectors = json.loads(self.reader.readline(4_000_000 if kind == "den_passage" else 1_000_000))
                if len(vectors) != len(texts):
                    raise ValueError("wrong embedding batch size")
                dims = self.dimensions
                result = [unit(vector, dims) for vector in vectors]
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


def unit(values, dimensions=None):
    expected = DIMENSIONS if dimensions is None else dimensions
    if len(values) != expected:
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
    model_version = getattr(embedder, "model_version", MODEL_VERSION)
    model_name = getattr(embedder, "model_name", MODEL)
    eligible = conn.execute(f"SELECT COUNT(*) FROM memories m WHERE {ELIGIBLE}").fetchone()[0]
    indexed = conn.execute(f"""SELECT COUNT(*) FROM memories m {VECTOR_JOIN}
                               WHERE {ELIGIBLE} AND v.model_name = ?""", (model_version,)).fetchone()[0]
    available = embedder.available()
    return {"mode": "hybrid" if indexed and available else "lexical", "model": model_name,
            "available": available, "indexed": indexed, "eligible": eligible}


def passage(title, summary, body, applies_when=""):
    # Feed title, trigger condition, summary and additional detail without evicting the title from
    # the model window or repeatedly feeding an identical Markdown summary.
    applies_when = (applies_when or "").strip()
    summary = (summary or "").strip()
    body = (body or "").strip()
    tail = body.removeprefix(summary).strip() if summary else body
    parts = [part for part in (title or "", applies_when[:300], summary[:650], tail[:1300]) if part]
    return "\n".join(dict.fromkeys(parts)).strip() or "(empty)"


def _applies_when(evidence_meta):
    if not evidence_meta:
        return ""
    try:
        meta = json.loads(evidence_meta) if isinstance(evidence_meta, str) else evidence_meta
    except (TypeError, ValueError):
        return ""
    if not isinstance(meta, dict):
        return ""
    parts = [
        str(meta.get(field)).strip()
        for field in ("applies_when", "applicability")
        if isinstance(meta.get(field), str) and str(meta.get(field)).strip()
    ]
    return "\n".join(dict.fromkeys(parts))


def sync(conn, embedder):
    if not embedder.available():
        return {"computed": 0}
    model_version = getattr(embedder, "model_version", MODEL_VERSION)
    dims = getattr(embedder, "dimensions", DIMENSIONS)
    candidates = conn.execute(f"""SELECT m.id, m.title, m.summary, m.body, m.evidence_meta, f.file_hash,
       v.content_hash, v.model_name, v.source_hash
       FROM memories m JOIN files f ON f.path = m.path
       LEFT JOIN memory_embeddings v ON v.doc_id = m.id WHERE {ELIGIBLE}
       AND (v.doc_id IS NULL OR v.model_name <> ? OR v.source_hash <> f.file_hash)
       ORDER BY m.id""", (model_version,)).fetchall()
    pending = []
    for ident, title, summary, body, evidence_meta, source_hash, old_hash, version, previous_source in candidates:
        applies_when = _applies_when(evidence_meta)
        text = passage(title, summary, body, applies_when=applies_when)
        content = json.dumps([title, applies_when, summary, body], ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(content.encode()).hexdigest()
        if version == model_version and old_hash == digest:
            with conn:
                conn.execute(f"""UPDATE memory_embeddings SET source_hash = ?
                    WHERE doc_id = ? AND source_hash = ? AND model_name = ?
                    AND EXISTS (SELECT 1 FROM memories m JOIN files f ON f.path = m.path
                                WHERE m.id = ? AND f.file_hash = ? AND {ELIGIBLE})""",
                             (source_hash, ident, previous_source, model_version, ident, source_hash))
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
                                      (digest, source_hash, model_version, struct.pack(f"<{dims}f", *vector),
                                       ident, source_hash))
                computed += cursor.rowcount
    return {"computed": computed}


def prune(conn):
    conn.execute(f"""DELETE FROM memory_embeddings WHERE NOT EXISTS (
        SELECT 1 FROM memories m WHERE m.id = doc_id AND {ELIGIBLE})""")


def review_similarity(embedder, items):
    """Embed cleaned passages only for pairs admitted by the content checks."""
    items_by_path = {item["path"]: item for item in items}
    cache = embedder.review_cache
    vectors = {}

    def compare(left, right):
        pending = {}
        for path in (left, right):
            if path in vectors:
                continue
            title, body = content_parts(items_by_path[path])
            text = "\n".join((title[:500], body[:1950])).strip()
            if text in cache:
                vectors[path] = cache[text]
                cache.move_to_end(text)
            elif text:
                pending.setdefault(text, []).append(path)
            vectors.setdefault(path, None)
        if pending and embedder.available():
            results = embedder.embed(list(pending), "passage") or ()
            for (text, paths), vector in zip(pending.items(), results):
                cache[text] = vector
                for path in paths:
                    vectors[path] = vector
            while len(cache) > 512:
                cache.popitem(last=False)
        a, b = vectors[left], vectors[right]
        return min(1.0, math.fsum(x * y for x, y in zip(a, b))) if a is not None and b is not None else None

    return compare


def identity(root):
    model = runtime(root)
    spec = resolve_spec(root)
    return {"model": getattr(model, "model_name", spec["model"]),
            "model_version": getattr(model, "model_version", spec["version"]),
            "dimensions": getattr(model, "dimensions", spec["dimensions"])}


def copy_cache(root, path, destination):
    """A simulation may reuse fresh durable vectors without modifying the vault."""
    try:
        path = local_path(root, path)
        if not path.is_file():
            return
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
            info = identity(root)
            rows = source.execute("SELECT * FROM memory_embeddings WHERE model_name=? AND length(embedding)=?",
                                  (info["model_version"], 4 * info["dimensions"]))
            with destination:
                destination.executemany("INSERT INTO memory_embeddings VALUES (?, ?, ?, ?, ?)", rows)
    except (OSError, ValueError, sqlite3.Error):
        return


def cosine(vector, blob):
    dims = len(vector)
    if dims == 0 or len(blob) != dims * 4:
        return -1.0
    return math.fsum(x * y for x, y in zip(vector, struct.unpack(f"<{dims}f", blob)))


_SPAN_CACHE_LOCK = Lock()
_SPAN_MATRIX_CACHE = OrderedDict()
_SPAN_CACHE_MAX = 8


def _db_identity(conn):
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for _, name, filename in rows:
            if name == "main" and filename:
                return filename
    except sqlite3.Error:
        pass
    return f"mem:{id(conn)}"


def clear_span_vector_cache():
    with _SPAN_CACHE_LOCK:
        _SPAN_MATRIX_CACHE.clear()


def rank_span_vectors(conn, query_vectors, allowed_span_ids, source_ids, *, top_k=108, model_name=MODEL_VERSION,
                      dimensions=None):
    """Vectorized NumPy BLAS top-k cosine ranking over authorized span embeddings (pure-Python fallback)."""
    if not query_vectors or not allowed_span_ids or not source_ids:
        return [[] for _ in query_vectors]
    dims = dimensions if dimensions is not None else len(query_vectors[0])
    allowed = allowed_span_ids if isinstance(allowed_span_ids, set) else set(allowed_span_ids)
    sorted_sources = sorted(set(source_ids))
    sources_json = json.dumps(sorted_sources)
    try:
        import numpy as np
    except ImportError:
        np = None

    if np is None:
        stored = [(ident, blob) for ident, blob in conn.execute("""
            SELECT v.span_id, v.embedding FROM evidence_span_embeddings v
            JOIN evidence_spans s USING(span_id) JOIN den_sources d USING(source_id)
            WHERE v.model_name = ? AND v.source_hash = d.content_hash
              AND s.source_id IN (SELECT value FROM json_each(?))""", (model_name, sources_json))
            if ident in allowed]
        rankings = []
        for vector in query_vectors:
            scores = [(cosine(vector, blob), ident) for ident, blob in stored]
            rankings.append([ident for score, ident in sorted(scores, key=lambda item: (-item[0], item[1]))[:top_k]
                             if score > -1])
        return rankings

    # Fast cache fingerprint: source content hashes + table rowcount/max(rowid).
    source_rows = conn.execute(
        "SELECT source_id, content_hash FROM den_sources WHERE source_id IN (SELECT value FROM json_each(?)) ORDER BY source_id",
        (sources_json,),
    ).fetchall()
    source_sig = hashlib.blake2b(
        "\n".join(f"{sid}:{h}" for sid, h in source_rows).encode(), digest_size=16
    ).hexdigest()
    count_row = conn.execute(
        "SELECT count(*), coalesce(max(rowid), 0) FROM evidence_span_embeddings WHERE model_name = ?",
        (model_name,),
    ).fetchone()
    cache_key = (_db_identity(conn), model_name, source_sig, count_row[0], count_row[1])

    with _SPAN_CACHE_LOCK:
        cached = _SPAN_MATRIX_CACHE.get(cache_key)
        if cached is not None:
            _SPAN_MATRIX_CACHE.move_to_end(cache_key)

    if cached is None:
        span_ids = []
        raw_chunks = []
        expected_bytes = dims * 4
        for ident, blob in conn.execute("""
            SELECT v.span_id, v.embedding FROM evidence_span_embeddings v
            JOIN evidence_spans s USING(span_id) JOIN den_sources d USING(source_id)
            WHERE v.model_name = ? AND v.source_hash = d.content_hash
              AND s.source_id IN (SELECT value FROM json_each(?))""", (model_name, sources_json)):
            if blob is not None and len(blob) == expected_bytes:
                span_ids.append(ident)
                raw_chunks.append(blob)
        if raw_chunks:
            matrix = np.frombuffer(b"".join(raw_chunks), dtype="<f4").reshape(len(span_ids), dims)
        else:
            matrix = np.empty((0, dims), dtype="<f4")
        id_to_idx = {sid: idx for idx, sid in enumerate(span_ids)}
        cached = (span_ids, matrix, id_to_idx)
        with _SPAN_CACHE_LOCK:
            _SPAN_MATRIX_CACHE[cache_key] = cached
            while len(_SPAN_MATRIX_CACHE) > _SPAN_CACHE_MAX:
                _SPAN_MATRIX_CACHE.popitem(last=False)

    span_ids, matrix, id_to_idx = cached
    if matrix.shape[0] == 0:
        return [[] for _ in query_vectors]

    if len(allowed) >= len(span_ids) and all(sid in allowed for sid in span_ids):
        active_ids = span_ids
        active_mat = matrix
    else:
        idxs = [id_to_idx[sid] for sid in allowed if sid in id_to_idx]
        if not idxs:
            return [[] for _ in query_vectors]
        idxs.sort()
        active_ids = [span_ids[i] for i in idxs]
        active_mat = matrix[idxs]

    q_mat = np.asarray(query_vectors, dtype=np.float32)
    if q_mat.ndim == 1:
        q_mat = q_mat.reshape(1, -1)
    sims = active_mat @ q_mat.T  # Single BLAS GEMM: (N, D) @ (D, Q) -> (N, Q)
    n_rows = sims.shape[0]
    k = min(top_k, n_rows)
    rankings = []
    for col_idx in range(sims.shape[1]):
        col = sims[:, col_idx]
        if n_rows > k:
            # Take slightly wider candidate slice on ties, then sort deterministically.
            part_k = min(n_rows, k + 16)
            top_idx = np.argpartition(-col, part_k - 1)[:part_k]
        else:
            top_idx = range(n_rows)
        ranked = sorted(
            ((float(col[i]), active_ids[i]) for i in top_idx if col[i] > -1.0),
            key=lambda item: (-item[0], item[1]),
        )[:k]
        rankings.append([ident for _, ident in ranked])
    return rankings


def fusion(lexical_rank, semantic_rank, feedback=0.0, penalty=0.0):
    lexical = 1.15 / (16 + lexical_rank) if lexical_rank else 0.0
    semantic = 1.0 / (16 + semantic_rank) if semantic_rank else 0.0
    return (lexical + semantic) * (1.0 - min(0.05, penalty)) * (1.0 + 0.02 * max(-5.0, min(5.0, feedback)))


def sync_span_embeddings(conn, embedder, *, source_id=None, source_ids=None):
    """Embed only authorized source IDs supplied by the caller, in bounded batches."""
    from memory_den import embedding_hash

    if not embedder.available():
        return {"computed": 0}
    model_version = getattr(embedder, "model_version", MODEL_VERSION)
    dims = getattr(embedder, "dimensions", DIMENSIONS)
    filters, args = "", [model_version]
    if source_id is not None:
        filters += " AND d.source_id = ?"
        args.append(source_id)
    if source_ids is not None:
        filters += " AND d.source_id IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(sorted(source_ids)))
    pending = []
    for ident, prefix, body, source_hash, old_hash, previous_source in conn.execute(f"""
        SELECT s.span_id, s.contextual_prefix, s.text, d.content_hash, v.content_hash, v.source_hash
        FROM evidence_spans s JOIN den_sources d ON d.source_id = s.source_id
        LEFT JOIN evidence_span_embeddings v ON v.span_id = s.span_id AND v.model_name = ?
        WHERE s.text <> '' {filters} ORDER BY s.span_id""", args):
        digest = embedding_hash(prefix, body)
        if digest == old_hash:
            if source_hash != previous_source:
                conn.execute("""UPDATE evidence_span_embeddings SET source_hash = ?
                    WHERE span_id = ? AND model_name = ? AND content_hash = ?
                    AND EXISTS (SELECT 1 FROM evidence_spans s JOIN den_sources d USING(source_id)
                                WHERE s.span_id = ? AND d.content_hash = ? AND s.contextual_prefix = ?
                                AND s.text = ?)""", (source_hash, ident, model_version, digest, ident,
                                                     source_hash, prefix, body))
        else:
            pending.append((ident, digest, source_hash, prefix, body))
    computed = 0
    encode = getattr(embedder, "embed_spans", None)
    for start in range(0, len(pending), SPAN_BATCH_SIZE):
        batch = pending[start:start + SPAN_BATCH_SIZE]
        if encode is not None:
            vectors = encode([(prefix, body) for _, _, _, prefix, body in batch])
        else:
            vectors = embedder.embed([prefix + "\n" + body for _, _, _, prefix, body in batch], "passage")
        if vectors is None or len(vectors) != len(batch):
            break
        for (ident, digest, source_hash, prefix, body), vector in zip(batch, vectors):
            blob = struct.pack(f"<{dims}f", *unit(vector, dims))
            computed += conn.execute("""INSERT OR REPLACE INTO evidence_span_embeddings
                SELECT s.span_id, ?, d.content_hash, ?, ? FROM evidence_spans s JOIN den_sources d USING(source_id)
                WHERE s.span_id = ? AND d.content_hash = ? AND s.contextual_prefix = ? AND s.text = ?""",
                                     (digest, model_version, blob, ident, source_hash, prefix, body)).rowcount
    return {"computed": computed}
