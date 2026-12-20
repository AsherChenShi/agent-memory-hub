"""Accept a local client delivery, adoption or check snapshot. No commands or transcripts."""
import argparse
from collections import Counter
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys

import memory_runtime_lock as locks
from memory_episodes import private_write
from memory_events import (EVENTS, Journal, authorized_revisions, check_time, digest, encode,
                           read_file, stage, stream, validate_identity, validate_observation, validate_receipt)
from memory_outcomes import summarize
from memory_v11 import enabled


def build(message, pack):
    validate_identity(message, pack)
    if "occurred_at" in message:
        check_time(message["occurred_at"])
    receipt = {key: message[key] for key in ("pack_id", "recipient", "received")}
    if not isinstance(receipt["received"], dict):
        raise ValueError("expected a map of received id to revision")
    objects = {}

    def store(obj):
        raw = encode(obj)
        key = digest(raw)
        objects[key] = raw
        return key

    row = dict(receipt, schema=2, receipt_hash=store(receipt), probe=message.get("probe", False))
    if enabled() and "injected_bytes" in message:
        row["injected_bytes"] = message["injected_bytes"]
    if "task_id" in message:
        row.update(task_id=message["task_id"], attempt_id=message.get("attempt_id", 1))
    if {"used", "exit_code", "check"} & message.keys():
        used = message.get("used")
        if not isinstance(used, dict) or not used:
            raise ValueError("missing adoption evidence")
        result = dict(receipt_hash=row["receipt_hash"], used=used, probe=row["probe"])
        if "exit_code" in message or "check" in message:
            code, check = message.get("exit_code"), message.get("check")
            if (type(code) is not int or not -255 <= code <= 255 or not isinstance(check, str)
                    or not re.fullmatch(r"[a-z][a-z0-9_.-]{1,63}", check)):
                raise ValueError("expected a check name and integer exit status")
            result.update(check=check, success=code == 0, exit_code=code)
        row.update(result, result_hash=store(result))
    summarize([dict(pack, delivery_items=authorized_revisions(pack))], [row])
    if enabled():
        validate_observation(pack, row)
    return row, objects


def save(vault, folder, message):
    vault, folder = Path(vault).resolve(), Path(folder)
    if folder.is_symlink() or folder.resolve().is_relative_to(vault):
        raise ValueError("receipts must stay outside the vault")
    folder = folder.resolve()
    required = {"pack_id", "recipient", "received"}
    optional = {"used", "check", "exit_code", "probe", "task_id", "attempt_id", "occurred_at"}
    if enabled():
        optional.add("injected_bytes")
    if (not isinstance(message, dict) or not required <= message.keys() or
            message.keys() - required - optional or not isinstance(message["pack_id"], str)):
        raise ValueError("invalid client receipt")
    packs = [row for row in stream(vault/"logs/packs.ndjson", Counter())
             if row.get("pack_id") == message["pack_id"]]
    if not packs or any(row != packs[0] for row in packs) or packs[0].get("delegation_jti"):
        raise ValueError("ambiguous or unknown delivery")
    pack = packs[0]
    row, objects = build(message, pack)
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    if folder.stat().st_mode & 0o077:
        raise ValueError("receipt directory must be private")
    fd = os.open(folder/"receipts.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "a+b") as lock:
        locks.flock(lock, locks.LOCK_EX)
        faults = Counter()
        journal = Journal(folder, faults)
        if faults:
            raise ValueError("invalid receipt journal")
        state, _ = journal.replay(row["pack_id"], pack)
        if enabled() and state.injected_bytes is not None:
            row.setdefault("injected_bytes", state.injected_bytes)
        if not state.advances(row):
            if "injected_bytes" in message and state.injected_bytes is None:
                raise ValueError("add a measurement on the initial receipt or a new stage")
            return "unchanged"
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        row.update(stage=stage(row), previous_hash=state.head, recorded_at=now,
                   occurred_at=message.get("occurred_at", now))
        row["event_id"] = digest(encode(row))
        for key, data in objects.items():
            if not (folder/key).exists():
                private_write(folder/key, data, overwrite=False)
        validate_receipt(row, pack, folder)
        path = folder / EVENTS
        history = read_file(path)
        if history and not history.endswith(b"\n"):
            history += b"\n"
        private_write(path, history + encode(row) + b"\n")
    return "recorded"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", type=Path, required=True)
    parser.add_argument("--proofs", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(save(args.vault, args.proofs, json.loads(sys.stdin.buffer.read(65537))))
    except (KeyError, ValueError, OSError, TypeError, AttributeError):
        parser.error("invalid, duplicate or unsafe evidence")
