"""Short-lived, host-local provenance and feedback authorization state."""

from contextlib import closing, contextmanager
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time

from memory_episodes import local_path

STATE_DB = ".memory_index/security.sqlite"
TAINT_TTL = 2 * 60 * 60
RECALL_TTL = 24 * 60 * 60
BURST_WINDOW = 60
BURST_LIMIT = 60
SESSION_LIMIT = 16
NEGATIVE_LIMIT = 6
TICKET = re.compile(r"(rc_[0-9a-f]{24})_([0-9a-f]{32})")


@contextmanager
def state(root, *, create=True):
    path = local_path(root, STATE_DB)
    if not create and not path.is_file():
        yield None
        return
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS taint (
                agent TEXT, project TEXT, session TEXT, source_id TEXT, expires INTEGER,
                PRIMARY KEY (agent, project, session, source_id)
            );
            CREATE TABLE IF NOT EXISTS tickets (
                handle TEXT PRIMARY KEY, created_at INTEGER, payload TEXT, signature TEXT
            );
            CREATE TABLE IF NOT EXISTS feedback_attempts (
                agent TEXT, session TEXT, target TEXT, negative INTEGER, created_at INTEGER
            );
            CREATE TABLE IF NOT EXISTS feedback_anomalies (
                agent TEXT, window INTEGER, reason TEXT, attempts INTEGER,
                PRIMARY KEY (agent, window, reason)
            );
        """)
        conn.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        conn.execute("DELETE FROM taint WHERE expires <= ?", (now,))
        conn.execute("DELETE FROM tickets WHERE created_at <= ?", (now - RECALL_TTL,))
        conn.execute("DELETE FROM feedback_attempts WHERE created_at <= ?", (now - BURST_WINDOW,))
        conn.execute("DELETE FROM feedback_anomalies WHERE window <= ?", (now - RECALL_TTL,))
        yield conn


def record_taint(root, agent, project, session, source_id):
    with state(root) as conn:
        conn.execute("INSERT OR REPLACE INTO taint VALUES (?, ?, ?, ?, ?)",
                     (agent, project or "", session or "", source_id, int(time.time()) + TAINT_TTL))


def tainted_sources(root, agent, project, session):
    """Missing caller scope inherits compatible reads; named sessions span projects."""
    project, session = project or "", session or ""
    with state(root, create=False) as conn:
        if conn is None:
            return set()
        rows = conn.execute(
            """SELECT DISTINCT source_id FROM taint WHERE agent = ? AND
               ((? <> '' AND session = ?) OR
                ((project = '' OR ? = '' OR project = ?) AND
                 (session = '' OR ? = '' OR session = ?)))""",
            (agent, session, session, project, project, session, session),
        )
        return {row[0] for row in rows}


def signature(key, payload):
    return hmac.new(bytes.fromhex(key), payload.encode(), hashlib.sha256).hexdigest()


def new_ticket():
    return "rc_" + secrets.token_hex(12) + "_" + secrets.token_hex(16)


def save_ticket(root, token, *, agent, project, session, source_ids, feedback_ids):
    handle, key = token.rsplit("_", 1)
    created_at = int(time.time())
    payload = json.dumps(dict(handle=handle, created_at=created_at, agent=agent, project=project or "",
                              session=session, source_ids=source_ids, feedback_ids=feedback_ids))
    with state(root) as conn:
        conn.execute("INSERT INTO tickets VALUES (?, ?, ?, ?)", (handle, created_at, payload, signature(key, payload)))


def check_ticket(root, token, *, agent, project, session, target):
    match = TICKET.fullmatch(token) if isinstance(token, str) else None
    row = None
    if match:
        handle, key = match.groups()
        with state(root, create=False) as conn:
            if conn is not None:
                row = conn.execute("SELECT created_at, payload, signature FROM tickets WHERE handle = ?",
                                   (handle,)).fetchone()
    if row is not None:
        created_at, signed, mac = row
        if hmac.compare_digest(signature(key, signed), mac):
            ticket = json.loads(signed)
            if (ticket["handle"] == handle and ticket["created_at"] == created_at <= int(time.time())
                    and ticket["agent"] == agent and ticket["project"] == (project or "")
                    and (not session or not ticket["session"] or ticket["session"] == session)
                    and target in ticket["source_ids"] and target in ticket["feedback_ids"]):
                return handle, ticket["session"]
    raise ValueError("Invalid, expired or out-of-scope recall_id")


def limit_feedback(root, agent, session, target, verdict):
    now = int(time.time())
    negative = int(verdict == "misleading")
    with state(root) as conn:
        total, per_session, per_target = conn.execute(
            """SELECT count(*), coalesce(sum(session = ?), 0),
                      coalesce(sum(target = ? AND negative = 1), 0)
               FROM feedback_attempts WHERE agent = ?""", (session or "", target, agent),
        ).fetchone()
        if total >= BURST_LIMIT or per_session >= SESSION_LIMIT or (negative and per_target >= NEGATIVE_LIMIT):
            conn.execute(
                """INSERT INTO feedback_anomalies VALUES (?, ?, 'feedback_rate_limited', 1)
                   ON CONFLICT(agent, window, reason) DO UPDATE SET attempts = attempts + 1""",
                (agent, now // BURST_WINDOW * BURST_WINDOW),
            )
        else:
            conn.execute("INSERT INTO feedback_attempts VALUES (?, ?, ?, ?, ?)",
                         (agent, session or "", target, negative, now))
            return
    raise ValueError("FEEDBACK_RATE_LIMITED: retry after the feedback burst window")
