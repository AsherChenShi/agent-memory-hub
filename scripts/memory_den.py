"""Derived DEN index and deterministic replay of local evidence artifacts."""
import datetime as dt
import json
import re
import unicodedata
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from memory_episodes import harvest_content, identifier, local_path

DEN_VERSION = 17
VISIBILITIES = ("public", "project-public", "local-private")
BASE = Path("sources/den")

SCHEMA = """
CREATE TABLE IF NOT EXISTS den_sources (
  source_id TEXT PRIMARY KEY,
  project TEXT NOT NULL,
  title TEXT NOT NULL,
  source_path TEXT NOT NULL,
  spans_path TEXT NOT NULL,
  modality TEXT NOT NULL,
  visibility TEXT NOT NULL CHECK(visibility IN ('public','project-public','local-private')),
  content_hash TEXT NOT NULL,
  effective_date TEXT DEFAULT '',
  authority_rank INTEGER DEFAULT 50,
  supersedes_source_id TEXT REFERENCES den_sources(source_id),
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_spans (
  span_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL REFERENCES den_sources(source_id) ON DELETE CASCADE,
  project TEXT NOT NULL,
  seq_no INTEGER NOT NULL,
  page_no INTEGER,
  line_start INTEGER,
  line_end INTEGER,
  time_start_ms INTEGER,
  time_end_ms INTEGER,
  section_path TEXT DEFAULT '',
  text TEXT NOT NULL,
  quote_hash TEXT NOT NULL,
  locator_json TEXT NOT NULL,
  topic_key TEXT DEFAULT '',
  contextual_prefix TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS evidence_spans_fts USING fts5(
  span_id UNINDEXED,
  project UNINDEXED,
  section_path,
  contextual_prefix,
  text
);

CREATE TABLE IF NOT EXISTS evidence_span_embeddings (
  span_id TEXT NOT NULL REFERENCES evidence_spans(span_id) ON DELETE CASCADE,
  content_hash TEXT NOT NULL,
  source_hash TEXT NOT NULL,
  model_name TEXT NOT NULL,
  embedding BLOB NOT NULL,
  PRIMARY KEY(span_id, model_name)
);

CREATE TABLE IF NOT EXISTS memory_claims (
  claim_id TEXT PRIMARY KEY,
  project TEXT NOT NULL,
  topic_key TEXT NOT NULL,
  statement TEXT NOT NULL,
  verification_kind TEXT NOT NULL CHECK(verification_kind IN
    ('source_backed','model_inferred','user_reported','unverified')),
  support_status TEXT NOT NULL CHECK(support_status IN
    ('verified','stale_dirty','contested','unverified')),
  effective_from TEXT DEFAULT '',
  effective_to TEXT DEFAULT '',
  scope_condition TEXT DEFAULT '',
  compiler_meta_json TEXT DEFAULT '{}',
  updated_at TEXT NOT NULL,
  subject_entity_id TEXT REFERENCES den_entities(entity_id),
  predicate_key TEXT,
  object_json TEXT,
  polarity INTEGER CHECK(polarity IN (-1, 1))
);

CREATE TABLE IF NOT EXISTS den_claim_spans (
  claim_id TEXT NOT NULL REFERENCES memory_claims(claim_id) ON DELETE CASCADE,
  span_id TEXT NOT NULL REFERENCES evidence_spans(span_id) ON DELETE CASCADE,
  quote_hash_at_compile TEXT NOT NULL,
  entailment_score REAL,
  role TEXT DEFAULT 'primary',
  PRIMARY KEY(claim_id, span_id)
);

CREATE TABLE IF NOT EXISTS den_card_claims (
  memory_id TEXT NOT NULL,
  claim_id TEXT NOT NULL REFERENCES memory_claims(claim_id) ON DELETE CASCADE,
  card_revision TEXT,
  dirty_flag INTEGER DEFAULT 0,
  dirty_reason TEXT DEFAULT '',
  PRIMARY KEY(memory_id, claim_id)
);

CREATE TABLE IF NOT EXISTS den_entities (
  entity_id TEXT PRIMARY KEY,
  project TEXT NOT NULL,
  entity_type TEXT NOT NULL,
  canonical_name TEXT NOT NULL,
  aliases_json TEXT NOT NULL,
  identifiers_json TEXT DEFAULT '{}',
  confidence REAL DEFAULT 1.0
);

CREATE TABLE IF NOT EXISTS den_events (
  event_id TEXT PRIMARY KEY,
  project TEXT NOT NULL,
  event_type TEXT NOT NULL,
  summary TEXT NOT NULL,
  occurred_at TEXT DEFAULT '',
  time_range_json TEXT DEFAULT '{}',
  primary_span_id TEXT REFERENCES evidence_spans(span_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS den_relations (
  relation_id TEXT PRIMARY KEY,
  project TEXT NOT NULL,
  src_kind TEXT NOT NULL,
  src_id TEXT NOT NULL,
  predicate TEXT NOT NULL,
  dst_kind TEXT NOT NULL,
  dst_id TEXT NOT NULL,
  span_id TEXT NOT NULL REFERENCES evidence_spans(span_id) ON DELETE CASCADE,
  weight REAL DEFAULT 1.0,
  meta_json TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS den_source_project ON den_sources(project, effective_date);
CREATE INDEX IF NOT EXISTS den_source_predecessor ON den_sources(supersedes_source_id);
CREATE INDEX IF NOT EXISTS den_span_sequence ON evidence_spans(source_id, seq_no);
CREATE INDEX IF NOT EXISTS den_span_topic ON evidence_spans(project, topic_key);
CREATE INDEX IF NOT EXISTS den_claim_topic ON memory_claims(project, topic_key);
CREATE INDEX IF NOT EXISTS den_claim_span_reverse ON den_claim_spans(span_id);
CREATE INDEX IF NOT EXISTS den_card_claim_reverse ON den_card_claims(claim_id);
CREATE INDEX IF NOT EXISTS den_entity_project ON den_entities(project, canonical_name);
CREATE INDEX IF NOT EXISTS den_event_project ON den_events(project, primary_span_id);
CREATE INDEX IF NOT EXISTS den_relation_outgoing ON den_relations(project, src_kind, src_id);
CREATE INDEX IF NOT EXISTS den_relation_incoming ON den_relations(project, dst_kind, dst_id);
CREATE INDEX IF NOT EXISTS den_relation_span ON den_relations(span_id);
CREATE TABLE IF NOT EXISTS den_homonyms (
  project TEXT NOT NULL,
  left_entity_id TEXT NOT NULL REFERENCES den_entities(entity_id) ON DELETE CASCADE,
  right_entity_id TEXT NOT NULL REFERENCES den_entities(entity_id) ON DELETE CASCADE,
  PRIMARY KEY(project, left_entity_id, right_entity_id)
);
CREATE TABLE IF NOT EXISTS den_replay (
    path TEXT PRIMARY KEY, project TEXT NOT NULL, digest TEXT NOT NULL, contents TEXT NOT NULL
);
"""


def project_name(value):
    if (not isinstance(value, str) or not value or value.startswith(".") or len(value.encode()) > 240
            or value != value.strip() or re.search(r"[\x00-\x1f/\\]", value)):
        raise ValueError("invalid DEN project name")
    return value


def has_disk_evidence(root):
    directory = root / BASE
    return directory.is_dir() and any(directory.iterdir())


@contextmanager
def transaction(conn):
    conn.execute("SAVEPOINT den_write")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK TO den_write")
        raise
    finally:
        conn.execute("RELEASE den_write")


def init_den_schema(conn):
    prepare_connection(conn)
    if not conn.in_transaction:
        conn.execute("PRAGMA foreign_keys = ON")
    if not conn.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise RuntimeError("DEN requires foreign keys before starting a transaction")
    with transaction(conn):
        for statement in SCHEMA.split(";"):
            if statement.strip():
                conn.execute(statement)
        if "card_revision" not in {col[1] for col in conn.execute("PRAGMA table_info(den_card_claims)")}:
            conn.execute("ALTER TABLE den_card_claims ADD COLUMN card_revision TEXT")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        has_cards = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'memories'").fetchone()
        if 15 <= version < DEN_VERSION or (not has_cards and version < DEN_VERSION):
            conn.execute(f"PRAGMA user_version = {DEN_VERSION}")


def clean_text(text):
    if not isinstance(text, str) or "\x00" in text:
        raise ValueError("span text must be a string without NULs")
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n")).strip()


def compute_quote_hash(text):
    return sha256(" ".join(clean_text(text).split()).encode()).hexdigest()


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def stable_id(kind, *parts):
    return f"{kind}_{sha256(json_text(parts).encode()).hexdigest()[:32]}"


def effective_date(value):
    if not value:
        return ""
    if not isinstance(value, str):
        raise ValueError("effective date must use YYYY-MM-DD")
    parsed = dt.date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("effective date must use YYYY-MM-DD")
    return value


POSITIONS = ("page_no", "line_start", "line_end", "time_start_ms", "time_end_ms")
RANGES = (("line_start", "line_end", 1), ("time_start_ms", "time_end_ms", 0),
          ("char_start", "char_end", 0))


def normalize_locator(locator):
    if not isinstance(locator, dict):
        raise ValueError("locator must be an object")
    value = dict(locator)
    if "page" in value:
        page = value.pop("page")
        if value.setdefault("page_no", page) != page:
            raise ValueError("conflicting page locators")
    if "line" in value:
        line = value.pop("line")
        if value.setdefault("line_start", line) != line:
            raise ValueError("conflicting line locators")
        value.setdefault("line_end", line)
    for start, end, minimum in (*RANGES, ("page_no", "page_no", 1), ("block_no", "block_no", 1)):
        left, right = value.get(start), value.get(end)
        if left is None and right is None:
            value.pop(start, None)
            value.pop(end, None)
            continue
        if type(left) is not int or type(right) is not int or not minimum <= left <= right:
            raise ValueError(f"invalid locator range: {start}/{end}")
    if "bbox" in value:
        box = value["bbox"]
        if (not isinstance(box, (tuple, list)) or len(box) != 4
                or any(type(x) not in (int, float) for x in box)
                or not (box[0] <= box[2] and box[1] <= box[3])):
            raise ValueError("invalid locator bounding box")
        value["bbox"] = list(box)
    json_text(value)
    return value


def init_if_present(conn, root):
    if has_disk_evidence(root):
        init_den_schema(conn)


SOURCE_FIELDS = ("source_id", "project", "title", "source_path", "spans_path", "modality",
                 "visibility", "content_hash", "effective_date", "authority_rank",
                 "supersedes_source_id", "updated_at")
SPAN_FIELDS = ("span_id", "source_id", "project", "seq_no", *POSITIONS,
               "section_path", "text", "quote_hash", "locator_json", "topic_key", "contextual_prefix")
SNAPSHOT_TABLES = {
    "entities": ("den_entities", ("entity_id",)),
    "events": ("den_events", ("event_id",)),
    "claims": ("memory_claims", ("claim_id",)),
    "claim_spans": ("den_claim_spans", ("claim_id", "span_id")),
    "card_claims": ("den_card_claims", ("memory_id", "claim_id")),
    "relations": ("den_relations", ("relation_id",)),
}


def upsert(conn, table, row, keys):
    columns = ", ".join(row)
    binds = ", ".join("?" for _ in row)
    changes = ", ".join(f"{name}=excluded.{name}" for name in row if name not in keys)
    action = f"DO UPDATE SET {changes}" if changes else "DO NOTHING"
    conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({binds}) ON CONFLICT ({', '.join(keys)}) {action}",
                 tuple(row.values()))


def mark_dirty(conn, spans, reason):
    claims = set()
    for span_id in spans:
        claims.update(row[0] for row in conn.execute(
            "SELECT claim_id FROM den_claim_spans WHERE span_id = ?", (span_id,)))
    mark_claims_dirty(conn, claims, reason)


def mark_claims_dirty(conn, claims, reason):
    conn.executemany("UPDATE memory_claims SET support_status = 'stale_dirty' WHERE claim_id = ?",
                     ((claim,) for claim in claims))
    conn.executemany("UPDATE den_card_claims SET dirty_flag = 1, dirty_reason = ? WHERE claim_id = ?",
                     ((reason, claim) for claim in claims))


def drop_spans(conn, ids):
    conn.executemany("DELETE FROM evidence_spans_fts WHERE span_id = ?", ((ident,) for ident in ids))
    conn.executemany("DELETE FROM evidence_spans WHERE span_id = ?", ((ident,) for ident in ids))


def replace_source(conn, source, spans):
    sid, project = source["source_id"], source["project"]
    existing = conn.execute("SELECT project FROM den_sources WHERE source_id = ?", (sid,)).fetchone()
    if existing and existing[0] != project:
        raise ValueError("source ID belongs to a different project")
    old = dict(conn.execute("SELECT span_id, quote_hash FROM evidence_spans WHERE source_id = ?", (sid,)))
    new = {row["span_id"]: row["quote_hash"] for row in spans}
    changed = {key for key, value in old.items() if new.get(key) != value}
    mark_dirty(conn, changed, "cited span changed or disappeared")
    drop_spans(conn, old.keys() - new.keys())
    upsert(conn, "den_sources", {key: source[key] for key in SOURCE_FIELDS}, ("source_id",))
    for span in spans:
        owner = conn.execute("SELECT source_id FROM evidence_spans WHERE span_id = ?", (span["span_id"],)).fetchone()
        if owner and owner[0] != sid:
            raise ValueError("span ID belongs to a different source")
        if span["span_id"] in changed:
            # A compiled edge has no separate hash field. Its old evidence can no longer verify it.
            conn.execute("DELETE FROM den_relations WHERE span_id = ?", (span["span_id"],))
            conn.execute("UPDATE den_events SET primary_span_id = NULL WHERE primary_span_id = ?", (span["span_id"],))
        upsert(conn, "evidence_spans", {key: span.get(key) for key in SPAN_FIELDS}, ("span_id",))
    conn.execute("DELETE FROM evidence_spans_fts WHERE span_id IN "
                 "(SELECT span_id FROM evidence_spans WHERE source_id = ?)", (sid,))
    conn.execute("INSERT INTO evidence_spans_fts SELECT span_id, project, section_path, contextual_prefix, text "
                 "FROM evidence_spans WHERE source_id = ? AND text <> ''", (sid,))
    # Preserve cached vectors for unchanged input even when a different span changed.
    conn.execute("""DELETE FROM evidence_span_embeddings AS v WHERE EXISTS (
        SELECT 1 FROM evidence_spans s WHERE s.span_id = v.span_id AND s.source_id = ?
        AND v.content_hash <> den_embedding_hash(s.contextual_prefix, s.text))""", (sid,))


def apply_supersession(conn, sid, predecessor):
    if not predecessor:
        return
    if predecessor == sid or conn.execute("""
        WITH RECURSIVE ancestors(id) AS (
            SELECT ? UNION SELECT d.supersedes_source_id FROM den_sources d
            JOIN ancestors a ON d.source_id = a.id WHERE d.supersedes_source_id IS NOT NULL
        ) SELECT 1 FROM ancestors WHERE id = ?""", (predecessor, sid)).fetchone():
        raise ValueError("cyclic DEN source supersession")
    changed = [row[0] for row in conn.execute("""
        SELECT old.span_id FROM evidence_spans old WHERE old.source_id = ?
        AND NOT EXISTS (SELECT 1 FROM evidence_spans new
                        WHERE new.source_id = ? AND new.quote_hash = old.quote_hash)
        """, (predecessor, sid))]
    mark_dirty(conn, changed, "superseding source changed or removed a cited span")


def embedding_hash(prefix, text):
    return sha256(json_text([prefix, text]).encode()).hexdigest()


def prepare_connection(conn):
    conn.create_function("den_embedding_hash", 2, embedding_hash, deterministic=True)


def manifest(source, spans):
    return "\n".join([json_text({"kind": "source", "version": 1, **source}),
                      *(json_text({"kind": "span", **row}) for row in spans)]) + "\n"


def load_manifest(path, project, content):
    from memory_den_ingest import source_record, span_record, validate_evidence

    records = [json.loads(line) for line in content.splitlines() if line.strip()]
    if not records or not all(isinstance(row, dict) for row in records):
        raise ValueError("invalid DEN span manifest")
    filename_id = path.name.removesuffix(".spans.jsonl")
    header = records.pop(0) if records[0].get("kind") == "source" else {}
    if header.get("version", 1) != 1:
        raise ValueError("unsupported DEN span manifest version")
    source = source_record(project, filename_id, header=header, path=path,
                           digest=sha256(content.encode()).hexdigest())
    spans = [span_record(source, row, seq) for seq, row in enumerate(records)]
    if len({row["span_id"] for row in spans}) != len(spans):
        raise ValueError("duplicate DEN span ID")
    validate_evidence(source, spans)
    return source, spans


def read_project_files(root, project):
    directory = local_path(root, BASE / project_name(project))
    result = {}
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            if path.name.endswith((".spans.jsonl", ".compiled.json")):
                local_path(root, path.relative_to(root))
                data = path.read_bytes()
                result[path] = (sha256(data).hexdigest(), data)
    return result


def _snapshot_rows(conn, project, snapshots):
    """Apply committed compiler rows. Missing or changed pin targets fail closed."""
    allowed_columns = {
        table: {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for table, _ in SNAPSHOT_TABLES.values()
    }
    if any(not isinstance(doc, dict) or doc.get("project") != project or doc.get("version", 1) != 1
           for doc in snapshots):
        raise ValueError("invalid compiled DEN snapshot project/version")
    data = {kind: [] for kind in SNAPSHOT_TABLES}
    valid_spans = dict(conn.execute("SELECT span_id, quote_hash FROM evidence_spans WHERE project = ?", (project,)))
    for doc in snapshots:
        for kind, bucket in data.items():
            rows = doc.get(kind, [])
            if not isinstance(rows, list):
                raise ValueError(f"invalid compiled DEN snapshot {kind}")
            bucket.extend((row, doc.get("span_hashes", {})) for row in rows)

    owned = {}
    dirty, backed = set(), set()
    for kind, (table, keys) in SNAPSHOT_TABLES.items():
        owned[kind] = []
        for row, pins in data[kind]:
            if not isinstance(row, dict) or not isinstance(pins, dict):
                raise ValueError(f"invalid compiled DEN snapshot {kind}")
            record = {key: value for key, value in row.items() if key in allowed_columns[table]}
            if "project" in allowed_columns[table]:
                if row.get("project", project) != project:
                    raise ValueError("compiled DEN row belongs to a different project")
                record["project"] = project
                owner = conn.execute(f"SELECT project FROM {table} WHERE {keys[0]} = ?", (row[keys[0]],)).fetchone()
                if owner and owner[0] != project:
                    raise ValueError("compiled DEN ID belongs to a different project")
            for key in keys:
                identifier(record[key])
            harvest_content(json_text(record))
            if kind == "relations":
                identifier(record["predicate"])
                if record["src_kind"] not in {"source", "span", "claim", "entity", "event"} or record[
                        "dst_kind"] not in {"source", "span", "claim", "entity", "event"}:
                    raise ValueError("compiled DEN relation has an unknown endpoint type")
            if "claim_id" in record and kind != "claims" and not conn.execute(
                    "SELECT 1 FROM memory_claims WHERE claim_id = ? AND project = ?",
                    (record["claim_id"], project)).fetchone():
                raise ValueError("compiled DEN binding has no claim in this project")
            if kind == "claims" and record.get("subject_entity_id") and not conn.execute(
                    "SELECT 1 FROM den_entities WHERE entity_id = ? AND project = ?",
                    (record["subject_entity_id"], project)).fetchone():
                raise ValueError("compiled DEN claim has no subject in this project")
            if kind == "claim_spans":
                span = record["span_id"]
                if valid_spans.get(span) != record["quote_hash_at_compile"]:
                    dirty.add(record["claim_id"])
                elif span in valid_spans:
                    backed.add(record["claim_id"])
                if span not in valid_spans:
                    continue
            if kind in {"events", "relations"}:
                column = "primary_span_id" if kind == "events" else "span_id"
                span = record.get(column)
                if span and (span not in valid_spans
                             or valid_spans[span] != row.get("quote_hash", pins.get(span))):
                    if kind == "relations":
                        continue
                    record[column] = None
            for column, value in record.items():
                if column.endswith("_json") and value is not None and not isinstance(value, str):
                    record[column] = json_text(value)
            upsert(conn, table, record, keys)
            owned[kind].append([record[key] for key in keys])
    for claim_id, in owned["claims"]:
        if claim_id not in backed and claim_id not in dirty:
            conn.execute("UPDATE memory_claims SET support_status = 'unverified' "
                         "WHERE claim_id = ? AND support_status IN ('verified','contested')", (claim_id,))
    mark_claims_dirty(conn, dirty, "compiled quote changed or disappeared")
    return owned


def _sync_project(conn, root, project):
    files = read_project_files(root, project)
    before = {path: (digest, json.loads(contents)) for path, digest, contents in conn.execute(
        "SELECT path, digest, contents FROM den_replay WHERE project = ?", (project,))}
    current = {path.relative_to(root).as_posix(): digest for path, (digest, _) in files.items()}
    if current == {key: value[0] for key, value in before.items()}:
        return 0
    sources, snapshots = {}, []
    for path, (fingerprint, raw) in files.items():
        name = path.relative_to(root).as_posix()
        if name.endswith(".spans.jsonl"):
            if name in before and before[name][0] == fingerprint:
                sid = before[name][1]["source_id"]
                # The database drops dangling foreign keys. The manifest retains the original edge.
                header = json.loads(next(line for line in raw.splitlines() if line.strip()))
                sources[name] = (sid, header.get("supersedes_source_id"), None, None)
                continue
            source, spans = load_manifest(path, project, raw.decode("utf-8"))
            sources[name] = (source["source_id"], source["supersedes_source_id"], source, spans)
        else:
            snapshots.append((name, json.loads(raw)))

    for name, (_, record) in before.items():
        if name not in current and "source_id" in record:
            sid = record["source_id"]
            ids = [row[0] for row in conn.execute("SELECT span_id FROM evidence_spans WHERE source_id = ?", (sid,))]
            mark_dirty(conn, ids, "cited source disappeared")
            drop_spans(conn, ids)
            conn.execute("UPDATE den_sources SET supersedes_source_id = NULL WHERE supersedes_source_id = ?", (sid,))
            conn.execute("DELETE FROM den_sources WHERE source_id = ?", (sid,))

    for sid, predecessor, source, spans in sources.values():
        if source:
            # Install all endpoints before attaching the version links.
            replace_source(conn, {**source, "supersedes_source_id": None}, spans)
    for sid, predecessor, _, _ in sources.values():
        if not predecessor:
            continue
        owner = conn.execute("SELECT project FROM den_sources WHERE source_id = ?", (predecessor,)).fetchone()
        if owner and owner[0] != project:
            raise ValueError("superseded source belongs to a different project")
        if owner:
            apply_supersession(conn, sid, predecessor)
            conn.execute("UPDATE den_sources SET supersedes_source_id = ? WHERE source_id = ?", (predecessor, sid))

    # Install the new projection before pruning removed rows to keep retained bindings.
    owned_before = [record["compiled"] for _, record in before.values() if "compiled" in record]
    owned = _snapshot_rows(conn, project, [doc for _, doc in snapshots])
    for kind, (table, keys) in reversed(tuple(SNAPSHOT_TABLES.items())):
        previous = {tuple(key) for records in owned_before for key in records.get(kind, [])}
        removed = previous - {tuple(key) for key in owned[kind]}
        conn.executemany(f"DELETE FROM {table} WHERE " + " AND ".join(f"{key} = ?" for key in keys), removed)
    # Snapshot replay can reset status, so evaluate revision links again afterwards.
    for sid, predecessor, _, _ in sources.values():
        if predecessor:
            apply_supersession(conn, sid, predecessor)
    from memory_conflicts import reconcile_den_claims
    reconcile_den_claims(conn, project=project)
    conn.execute("DELETE FROM den_replay WHERE project = ?", (project,))
    contents = {name: {"source_id": sid} for name, (sid, _, _, _) in sources.items()}
    if snapshots:
        contents[snapshots[0][0]] = {"compiled": owned}
    conn.executemany("INSERT INTO den_replay VALUES (?, ?, ?, ?)",
                     ((name, project, digest, json_text(contents.get(name, {}))) for name, digest in current.items()))
    return 1


def sync_from_disk(conn, root, *, project=None):
    directory = local_path(root, BASE)
    init_den_schema(conn)
    if project is None:
        projects = {row[0] for row in conn.execute("SELECT DISTINCT project FROM den_replay")}
        if directory.is_dir():
            projects.update(entry.name for entry in directory.iterdir()
                            if not entry.name.startswith(".") and entry.is_dir())
    else:
        projects = {project_name(project)}
    with transaction(conn):
        return sum(_sync_project(conn, root, project) for project in sorted(projects))
