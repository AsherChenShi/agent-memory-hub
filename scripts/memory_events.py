"""Private, content-addressed client evidence. No commands or model content."""
from collections import defaultdict
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import stat

from memory_outcomes import summarize
from memory_v11 import enabled

HASH = re.compile(r"[0-9a-f]{64}")
CLIENT_ENTRIES = ("mcp", "auto_recall", "local")


def read_file(path):
    if path.resolve() != path or path.is_symlink():
        raise ValueError("unsafe input path")
    if not path.exists():
        return b""
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("unsafe log")
    return path.read_bytes()


def stream(path, faults):
    for line in read_file(path).splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError
            yield row
        except (ValueError, UnicodeError):
            faults["invalid_rows"] += 1


def evidence(path, digest):
    if not isinstance(digest,str) or not HASH.fullmatch(digest):
        raise ValueError("invalid proof digest")
    body = read_file(path/digest)
    if not body or hashlib.sha256(body).hexdigest()!=digest:
        raise ValueError("proof is missing or changed")
    return json.loads(body)


def authorized_revisions(pack):
    """Modern delivery revisions, or exact legacy file hashes for allow-listed sources only."""
    for key in ("pack_allowed_ids", "pack_reference_ids"):
        if not isinstance(pack.get(key, []), list) or not all(isinstance(i, str) for i in pack.get(key, [])):
            raise ValueError("invalid source scope")
    allowed=set(pack.get("pack_allowed_ids", [])) - set(pack.get("pack_reference_ids", []))
    allowed.intersection_update(pack["source_ids"])
    if "delivery_items" in pack:
        return [item for item in pack["delivery_items"]
                if item["id"] in allowed and HASH.fullmatch(item["revision"])]
    return [dict(id=ident,revision=source["hash"],source_revision=source["hash"])
            for ident,source in pack.get("source_hashes",{}).items()
            if ident in allowed and isinstance(source,dict) and source.get("layer","personal")=="personal"
            and isinstance(source.get("hash"),str) and HASH.fullmatch(source["hash"])]


def observed_items(pack):
    """Only client-visible, versioned personal items. A pointer can be received, never adopted."""
    if (pack.get("rules_incomplete") is not False or "delivery_items" not in pack
            or pack.get("entry_point") not in CLIENT_ENTRIES or pack.get("delegation_jti")):
        return {}
    items = {}
    for item in authorized_revisions(pack):
        if (item.get("render_kind") not in ("summary", "rule", "brief", "compact")
                or not isinstance(item.get("source_revision"), str)
                or not HASH.fullmatch(item["source_revision"])):
            continue
        if item["id"] in items:
            raise ValueError("ambiguous delivery revision")
        items[item["id"]] = item
    return items


def validate_observation(pack, row):
    """A rendered revision identifies delivery. A file revision is only for expansion."""
    legacy = ("entry_point" not in pack or
              ("delivery_items" not in pack and "feedback_handle_hash" not in pack))
    if "injected_bytes" in row:
        count = row["injected_bytes"]
        if legacy or row.get("schema") != 2 or type(count) is not int or not 0 <= count < 2**63:
            raise ValueError("invalid client byte measurement")
    if legacy:
        # Older packs may have a known render class even without entry metadata.
        for item in authorized_revisions(pack):
            if (item["id"] in row.get("used", {}) and "render_kind" in item
                    and item["render_kind"] not in ("summary", "rule", "brief")):
                raise ValueError("pointer-only adoption")
        return
    items = observed_items(pack)
    for ident, revision in row["received"].items():
        if ident not in items or items[ident]["revision"] != revision:
            raise ValueError("no matching client delivery revision")
        if ident in row.get("used", {}) and items[ident]["render_kind"] == "compact":
            raise ValueError("a compact pointer cannot prove adoption")


def validate_receipt(row, pack, folder):
    if (not isinstance(row["received"], dict) or
            "used" in row and (not isinstance(row["used"], dict) or not row["used"])):
        raise ValueError("invalid delivery or adoption map")
    if "used" not in row and (
            {"result_hash", "success", "check", "exit_code"} & row.keys()
            or (row.get("probe") and "schema" not in row)):
        raise ValueError("unbound evidence")
    if enabled():
        validate_observation(pack, row)
    receipt = evidence(folder, row["receipt_hash"])
    if receipt != {key:row[key] for key in ("pack_id","recipient","received")}:
        raise ValueError("receipt content mismatch")
    if "success" in row or row.get("used"):
        result = evidence(folder,row["result_hash"])
        if (not isinstance(result,dict) or result.get("receipt_hash") != row["receipt_hash"]
                or result.get("used") != row["used"] or result.get("success") is not row.get("success")):
            raise ValueError("result content mismatch")
        if "success" in row and (not isinstance(result.get("check"),str) or not result["check"].strip()):
            raise ValueError("missing acceptance check")
        if result.get("probe", False) is not row.get("probe", False) or type(row.get("probe", False)) is not bool:
            raise ValueError("invalid evidence group")
        if "exit_code" in result or "exit_code" in row:
            code = result.get("exit_code")
            if (type(code) is not int or type(row.get("exit_code")) is not int or row["exit_code"] != code or row.get("check") != result.get("check")
                    or (code == 0) is not row.get("success")):
                raise ValueError("result status mismatch")
    return summarize([dict(pack,delivery_items=authorized_revisions(pack))],[row])


LEGACY = "receipts.jsonl"
EVENTS = "events.v2.jsonl"
STAGES = ("received", "adopted", "outcome")
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def stage(row):
    return "outcome" if "success" in row else ("adopted" if "used" in row else "received")


def validate_identity(row, pack):
    task = row.get("task_id")
    if "task_id" in row:
        attempt = row.get("attempt_id", 1)
        if (not isinstance(task, str) or not TASK_ID.fullmatch(task)
                or type(attempt) is not int or attempt < 1
                or pack.get("task_id", task) != task):
            raise ValueError("invalid task or attempt")
    elif "attempt_id" in row:
        raise ValueError("attempt requires task")
    group = row.get("probe", False)
    if type(group) is not bool or pack.get("probe", group) is not group:
        raise ValueError("invalid evidence group")


def check_time(value):
    if not isinstance(value, str) or dt.datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is None:
        raise ValueError("expected timestamp with offset")


class History:
    """Reduce a pack's immutable snapshots. An outcome includes adoption and delivery."""

    def __init__(self):
        self.attempts = {}
        self.head = None
        self.seen = set()
        self.injected_bytes = None

    def advances(self, row):
        if self.attempts:
            first = next(iter(self.attempts.values()))
            if (any(row.get(k) != first.get(k) for k in ("pack_id", "recipient", "received", "task_id"))
                    or row.get("probe", False) is not first.get("probe", False)):
                raise ValueError("conflicting delivery")
        if (enabled() and self.injected_bytes is not None
                and self.injected_bytes != row.get("injected_bytes", self.injected_bytes)):
            raise ValueError("conflicting client byte measurement")
        previous = self.attempts.get(row.get("attempt_id", 1))
        if not previous:
            return True
        if any(previous[k] != row[k] for k in ("used", "check", "exit_code", "success")
               if k in previous and k in row):
            raise ValueError("conflicting evidence")
        if stage(previous) == stage(row) == "outcome" and previous["result_hash"] != row["result_hash"]:
            raise ValueError("conflicting outcome")
        return STAGES.index(stage(row)) > STAGES.index(stage(previous))

    def apply(self, row, pack, folder, legacy):
        validate_identity(row, pack)
        if legacy:
            if "task_id" in row or "attempt_id" in row or "schema" in row:
                raise ValueError("unbound legacy metadata")
            key = digest(encode(row))
        else:
            key = digest(encode({k: v for k, v in row.items() if k != "event_id"}))
            if (row["schema"] != 2 or key != row["event_id"] or stage(row) != row["stage"]
                    or ("task_id" in row and "attempt_id" not in row)):
                raise ValueError("invalid event")
            check_time(row["occurred_at"])
            check_time(row["recorded_at"])
        if key in self.seen:
            return False
        if not legacy and row["previous_hash"] != self.head:
            raise ValueError("broken receipt chain")
        validate_receipt(row, pack, folder)
        if not self.advances(row) or (legacy and self.attempts):
            raise ValueError("inconsistent receipt history")
        if enabled() and "injected_bytes" in row:
            self.injected_bytes = row["injected_bytes"]
        self.seen.add(key)
        self.head = key
        self.attempts[row.get("attempt_id", 1)] = row
        return True


class Journal:
    """Read one immutable snapshot for both rolling counts and newly arrived outcomes."""

    def __init__(self, proofs, faults, previous=None):
        self._heads = {}
        self.pending = defaultdict(set)
        self.entries = defaultdict(list)
        if proofs is None:
            if previous:
                raise ValueError("missing proof directory for prior monitor")
            return
        if Path(proofs).is_symlink():
            raise ValueError("unsafe proof folder")
        self.folder = Path(proofs).resolve()
        for name in (LEGACY, EVENTS):
            content = read_file(self.folder / name)
            prior = (previous or {}).get(name)
            offset = prior["bytes"] if prior else 0
            if prior and (type(offset) is not int or not 0 <= offset <= len(content)
                          or digest(content[:offset]) != prior["sha256"]):
                raise ValueError("receipt journal prefix changed")
            self._heads[name] = dict(bytes=len(content), sha256=digest(content))
            self.pending[name].update((prior or {}).get("pending", []))
            position = 0
            for line in content.splitlines(keepends=True):
                position += len(line)
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict) or not isinstance(row.get("pack_id"), str):
                        raise ValueError
                    self.entries[row["pack_id"]].append((row, name, position))
                    if position > offset:
                        self.pending[name].add(position)
                except (ValueError, UnicodeError):
                    faults["invalid_rows"] += 1

    @property
    def cursor(self):
        return {name: dict(head, pending=sorted(self.pending[name]))
                for name, head in self._heads.items()}

    def replay(self, key, pack, *, commit=True):
        state, arrivals = History(), []
        entries = self.entries.get(key, ())
        for row, name, position in entries:
            fresh = position in self.pending[name]
            if state.apply(row, pack, self.folder, name == LEGACY) and fresh and "success" in row:
                arrivals.append(row)
        # Never consume an unreadable proof or a not-yet-visible pack. Only a
        # complete, verified chain may advance the cursor past these positions.
        if commit:
            for _, name, position in entries:
                self.pending[name].discard(position)
        return state, arrivals
