"""Join native task results to matching client evidence without storing content."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from memory_events import HASH, digest, encode, read_file
from memory_trace import append_pack, open_pack_log

LOG = "completed.ndjson"

ERRORS = {"timeout", "client_error", "blocked", "malformed", "stale"}


def result_path(folder, task):
    if not re.fullmatch(r"job_[0-9a-f]{32}", task):
        raise ValueError("bad task id")
    return Path(folder) / (task + ".json")


def check_name(row):
    return "artifact." + digest(encode(row))[:54]


def seal(folder, row):
    append_pack(folder, dict(pack_id=row["pack_id"], sha256=digest(encode(row))), filename=LOG)


class Completions:
    """Read the commit log before receipt replay. In-flight writes stay pending."""
    def __init__(self, folder, prior=None):
        raw = b""
        if folder:
            try:
                with open_pack_log(Path(folder).resolve(), filename=LOG) as f:
                    raw = f.read()
            except FileNotFoundError:
                pass
        pos = prior["bytes"] if prior else 0
        if prior and (type(pos) != int or not 0 <= pos <= len(raw)
                      or digest(raw[:pos]) != prior["sha256"]):
            raise ValueError("task evidence prefix changed")
        self.head = dict(bytes=len(raw), sha256=digest(raw))
        self.pending = set((prior or {}).get("pending", []))
        self.seals = {}
        offset = 0
        for line in raw.splitlines(keepends=True):
            offset += len(line)
            row = json.loads(line)
            key = row["pack_id"]
            if key in self.seals or not HASH.fullmatch(row["sha256"]):
                raise ValueError("invalid task commit")
            self.seals[key] = row["sha256"], offset
            if offset > pos:
                self.pending.add(offset)

    @property
    def cursor(self):
        return dict(self.head, pending=sorted(self.pending))


def verified(pack, attempts, folder, seal_hash):
    """Check exact scope, revision, receipt, declared use, behavior and result."""
    if pack["agent"] not in ("codex", "antigravity") or type(pack["probe"]) is not bool:
        raise ValueError("bad task scope")
    raw = read_file(result_path(folder, pack["task_id"])) if folder else b""
    if digest(raw) != seal_hash:
        raise ValueError("task record changed")
    row = json.loads(raw)
    if (row["task_id"] != pack["task_id"] or row["pack_id"] != pack["pack_id"]
            or row["recipient"] != pack["agent"] or row["probe"] is not pack["probe"]
            or not HASH.fullmatch(row["contract"])):
        raise ValueError("task evidence mismatch")
    if row["status"] in ERRORS and not attempts and set(row) == {
            "status", "contract", "task_id", "pack_id", "recipient", "probe"}:
        return row
    if (row["status"] != "checked"
            or not all(HASH.fullmatch(row[k]) for k in ("artifact", "observed", "required",
                       "observed_result", "expected_result", "challenge", "response"))
            or any(type(row[k]) is not bool for k in ("claimed", "fields_match", "received",
                                                       "adopted", "passed"))):
        raise ValueError("invalid native result")
    ack = row["challenge"] == row["response"]
    adopted = ack and row["claimed"] and row["observed"] == row["required"]
    passed = row["fields_match"] and row["observed_result"] == row["expected_result"]
    if (row["received"] != ack or row["adopted"] != adopted or row["passed"] != passed
            or set(attempts) != ({1} if ack else set())):
        raise ValueError("unsubstantiated native result")
    if ack:
        receipt = attempts[1]
        item, = pack["delivery_items"]
        if (receipt["task_id"] != pack["task_id"] or receipt["received"] != {item["id"]: item["revision"]}
                or receipt["injected_bytes"] != pack["content_bytes"]
                or receipt["stage"] != ("outcome" if adopted else "received")
                or (adopted and (receipt["check"] != check_name(row)
                                 or receipt["success"] != passed or receipt["used"] != receipt["received"]))):
            raise ValueError("inconsistent native receipt")
    return row


def summarize(packs, jobs):
    groups = defaultdict(Counter)
    for pid in packs.keys() & jobs.keys():
        row, pack = jobs[pid], packs[pid]
        c = groups[pack["agent"], pack["probe"]]
        c["tasks"] += 1
        c[row["status"]] += 1
        if row["status"] == "checked":
            c["received"] += row["received"]
            c["claimed"] += row["claimed"]
            c["behavior_verified"] += row["adopted"]
            c["passed" if row["passed"] else "failed"] += 1
            c["adopted_and_passed"] += row["adopted"] and row["passed"]
    return [dict(client=agent, probe=probe, **c, missing_receipts=c["tasks"]-c["received"],
                 outcome_unknown=c["tasks"]-c["checked"],
                 success_rate=c["passed"]/c["checked"] if c["checked"] else None)
            for (agent, probe), c in sorted(groups.items())]
