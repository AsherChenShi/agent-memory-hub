"""Aggregate local usage without opening transcripts or touching a vault's derived state."""
from collections import Counter, defaultdict
import argparse
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import os
from statistics import median
import memory_runtime_lock as locks
import memory_task_audit as tasks

from memory_episodes import private_write
from memory_feedback import LOOKBACK, stamp
from memory_events import (CLIENT_ENTRIES, HASH, Journal, authorized_revisions, evidence,
                           observed_items, read_file, stream, validate_receipt)
from memory_v11 import enabled
from memory_workboard import DIRECTORY

ZONE = dt.timezone(dt.timedelta(hours=8))


def handoffs(root, start, end, faults):
    counts = Counter(published=0, read=0, acknowledged=0, expired_without_ack=0)
    folder = root/DIRECTORY/"handoffs"
    if folder.resolve()!=folder:
        raise ValueError("unsafe handoff folder")
    for file in folder.glob("*.json"):
        try:
            row=json.loads(read_file(file))
            if not isinstance(row,dict):
                raise ValueError
            birth, expiry=stamp(row["published_at"]), stamp(row["expires_at"])
            if not start <= birth < end:
                continue
            delivered=stamp(row.get("delivered_at"))
            if expiry <= birth or (delivered and not birth<=delivered<expiry):
                raise ValueError
            receipt=row.get("receipt")
            if receipt is not None:
                fields=("task_id","recipient","delivery_version","evidence_hashes")
                if (not delivered or not delivered <= stamp(receipt["acknowledged_at"]) < expiry
                        or not HASH.fullmatch(row["delivery_version"]) or not row["evidence_hashes"]
                        or any(not HASH.fullmatch(v) for v in row["evidence_hashes"].values())
                        or any(row[k]!=receipt[k] for k in fields)):
                    raise ValueError
            counts["published"]+=1
            counts["read"]+=bool(delivered and delivered<end)
            ack=bool(receipt and stamp(receipt["acknowledged_at"])<end)
            counts["acknowledged"]+=ack
            counts["expired_without_ack"]+=bool(not ack and expiry<=end)
        except (KeyError,TypeError,ValueError,AttributeError):
            faults["invalid_handoffs"]+=1
    return dict(counts)


class Snapshot:
    """Resolve each pack's evidence group before selecting any calendar window."""

    def __init__(self, vault, end, proofs, cursor=None, task_cursor=None):
        path = vault / "logs/packs.ndjson"
        if not path.is_file():
            raise ValueError("pack log unavailable")
        self.faults = Counter()
        self.done = tasks.Completions(proofs, task_cursor)
        self.new_jobs = {}
        self.unsealed = set()
        self.journal = Journal(proofs, self.faults, cursor)
        self.packs = {}
        self.probes = set()
        self.quarantine = set()
        self.histories = {}
        self.jobs = {}
        self.arrivals = []
        self.handles = defaultdict(set)
        self.sensitive_feedback = defaultdict(list)
        invalid = set()
        for row in stream(path, self.faults):
            when = stamp(row.get("created_at"))
            key = row.get("pack_id")
            ids = row.get("source_ids")
            if not (when and isinstance(key, str) and key and isinstance(row.get("agent"), str)
                    and (row.get("project") is None or isinstance(row["project"], str))
                    and isinstance(ids, list) and all(isinstance(i, str) for i in ids)):
                self.faults["invalid_rows"] += 1
                continue
            if when >= end or row.get("delegation_jti"):
                continue
            handle = row.get("feedback_handle_hash")
            if isinstance(handle, str) and HASH.fullmatch(handle):
                self.handles[handle].add(key)
            if key in self.packs and self.packs[key] != row:
                invalid.add(key)
            try:
                authorized_revisions(row)
                if enabled():
                    observed_items(row)
            except (TypeError, KeyError, ValueError, AttributeError):
                self.faults["invalid_rows"] += 1
                invalid.add(key)
            self.packs[key] = row
        for key in invalid:
            del self.packs[key]
            self.faults["conflicting_pack_ids"] += 1
            self.quarantine.add(key)
        for key, pack in self.packs.items():
            try:
                if type(pack.get("probe", False)) is not bool:
                    raise ValueError("invalid evidence group")
                native = pack.get("task_adapter") == "native-v1"
                waiting = native and key not in self.done.seals
                if waiting and end - stamp(pack["created_at"]) >= dt.timedelta(seconds=300):
                    self.unsealed.add(key)
                state, fresh = self.journal.replay(key, pack, commit=not waiting)
                if waiting:
                    if pack["agent"] not in ("codex", "antigravity") or type(pack.get("probe")) is not bool:
                        raise ValueError("invalid native task")
                    self.jobs[key] = dict(status="unknown")
                    if state.attempts and key in self.unsealed:
                        self.faults["orphaned_receipts"] += 1
                elif native:
                    seal, pos = self.done.seals[key]
                    self.jobs[key] = tasks.verified(pack, state.attempts, self.journal.folder, seal)
                    if pos in self.done.pending:
                        self.new_jobs[key] = self.jobs[key]
                        self.done.pending.remove(pos)
                if not waiting and state.attempts:
                    self.histories[key] = state.attempts
                    self.arrivals.extend(fresh)
                if pack.get("probe") or any(r.get("probe") for r in state.attempts.values()):
                    self.probes.add(key)
            except (KeyError, TypeError, AttributeError, ValueError):
                self.faults["invalid_receipts"] += 1
                self.quarantine.add(key)
            if key in self.probes or key in self.quarantine:
                for ident in pack["source_ids"]:
                    self.sensitive_feedback[pack["agent"], ident].append(pack)

    def ambiguous_feedback(self, row):
        when = stamp(row["created_at"])
        session = row.get("session_key")
        for pack in self.sensitive_feedback.get((row.get("agent"), row.get("memory_id")), ()):
            age = when - stamp(pack["created_at"])
            if age < dt.timedelta():
                continue
            if session and session == pack.get("session_key"):
                return True
            if age <= LOOKBACK and (not session or not pack.get("session_key") or row.get("window")):
                return True
        return False


def task_summary(packs, histories, faults):
    """An explicit task is project-scoped. The highest numbered attempt is authoritative."""
    tasks = defaultdict(lambda: defaultdict(set))
    unattributed = 0
    for key, pack in packs.items():
        attempts = histories.get(key)
        if not attempts or "task_id" not in next(iter(attempts.values())):
            unattributed += 1
            continue
        for number, row in attempts.items():
            group = tasks[(pack.get("project"), row["task_id"])][number]
            if "success" in row:
                group.add(row["success"])
    outcomes = Counter()
    for attempts in tasks.values():
        latest = max(attempts)
        results = attempts[latest]
        conflicts = sum(len(values) > 1 for values in attempts.values())
        if conflicts:
            faults["conflicting_attempts"] += conflicts
        outcomes["attempts"] += len(attempts)
        outcomes["retried_tasks"] += latest > 1
        if len(results) == 1:
            passed = True in results
            outcomes["task_passed" if passed else "task_failed"] += 1
            if passed and {False} in attempts.values():
                outcomes["recovered_tasks"] += 1
    passed, failed = outcomes["task_passed"], outcomes["task_failed"]
    return dict(tasks=len(tasks), attempts=outcomes["attempts"], retried_tasks=outcomes["retried_tasks"],
                recovered_tasks=outcomes["recovered_tasks"], unattributed_packs=unattributed,
                task_passed=passed, task_failed=failed,
                task_outcome_unknown=unattributed + len(tasks) - passed - failed,
                task_success_rate=passed / (passed + failed) if passed + failed else None)


def observations(packs, histories):
    """Aggregate natural outputs only. No task, memory, project or arbitrary client strings."""
    groups = defaultdict(list)
    received_tasks, used_tasks = set(), set()
    for key, pack in packs.items():
        client = pack["agent"] if pack["agent"] in ("codex", "antigravity") else "other"
        point = pack.get("entry_point")
        entry = point if point in CLIENT_ENTRIES + ("strict_read", "delegated") else "unknown"
        attempts = histories.get(key, {})
        groups[client, entry].append((pack, attempts))
        items = observed_items(pack)
        for row in attempts.values():
            if not row.get("task_id") or not pack.get("project"):
                continue
            for ident in row["received"].keys() & items.keys():
                scope = (pack["agent"], pack["project"], ident, items[ident]["source_revision"],
                         row["task_id"])
                received_tasks.add(scope)
                if ident in row.get("used", {}):
                    used_tasks.add(scope)

    entries = []
    for (client, point), records in sorted(groups.items()):
        eligible = confirmed = received = adopted = 0
        sizes = {"content_bytes": [], "metadata_bytes": [], "injected_bytes": []}
        reasons = Counter()
        for pack, attempts in records:
            items = observed_items(pack)
            ack = bool("delivery_items" in pack and attempts)
            received += ack
            adopted += ack and any(r.get("used") for r in attempts.values())
            if items and pack.get("receipt_capable") is True:
                eligible += 1
                confirmed += ack
            for field in ("content_bytes", "metadata_bytes"):
                if type(pack.get(field)) is int and pack[field] >= 0:
                    sizes[field].append(pack[field])
            if ack:
                count = next((r["injected_bytes"] for r in attempts.values()
                              if "injected_bytes" in r), None)
                if count is not None:
                    sizes["injected_bytes"].append(count)
            if pack.get("rules_incomplete") is True:
                codes = pack.get("rules_incomplete_reasons")
                known = [name for name in ("rule_count", "rule_budget", "header_budget", "rule_unavailable")
                         if isinstance(codes, list) and name in codes]
                reasons.update(known or ["unknown"])
        entries.append(dict(
            client=client, entry_point=point, server_output=len(records),
            client_received=received, client_received_unknown=len(records) - received,
            agent_adopted=adopted, receipt_eligible=eligible, eligible_received=confirmed,
            receipt_rate=confirmed / eligible if eligible else None,
            capability_unknown=sum(type(p.get("receipt_capable")) is not bool for p, _ in records),
            unsupported=sum(p.get("receipt_capable") is False for p, _ in records),
            rules_incomplete_reasons=dict(reasons),
            **{field: dict(samples=len(values), unknown=len(records)-len(values),
                           median=median(values) if values else None)
               for field, values in sizes.items()}))
    return dict(entry_points=entries, independent_task_revisions_received=len(received_tasks),
                independent_task_revisions_adopted=len(used_tasks))


def measure(vault, start, end, *, proofs=None, snapshot=None):
    """Count delivery by pack, checks by task and attempt, handoffs separately."""
    if start.tzinfo is None or end.tzinfo is None or end <= start:
        raise ValueError("use increasing timezone-aware bounds")
    vault = Path(vault).resolve()
    snapshot = snapshot or Snapshot(vault, end, proofs)
    faults = snapshot.faults.copy()
    log = vault / "logs"

    def eligible(row):
        when = stamp(row.get("created_at"))
        if not when:
            faults["invalid_rows"] += 1
            return False
        return start <= when < end and not row.get("delegation_jti")

    packs = {k: p for k, p in snapshot.packs.items() if eligible(p)}
    natural = {k: p for k, p in packs.items() if k not in snapshot.probes and k not in snapshot.quarantine}
    pointers = {(key, item["id"]) for key, pack in natural.items()
                for item in authorized_revisions(pack) if item.get("render_kind") == "compact"}
    expanded = set()
    linked = set()
    for row in stream(log/"recalls.jsonl", faults):
        key = row.get("recall_id")
        if not isinstance(key, str) or key not in packs or row.get("tool") != "context_pack" or not eligible(row):
            continue
        if row.get("agent") == packs[key]["agent"] and row.get("project") == packs[key].get("project"):
            linked.add(key)
    positives, negative, unique = set(), set(), set()
    events, probe_events = Counter(), Counter()
    for row in stream(log/"feedback.jsonl", faults):
        if not eligible(row):
            continue
        signature = tuple(row.get(k) for k in ("actor_kind", "agent", "signal_source", "memory_id",
                                               "session_key", "verdict", "created_at", "recall_handle"))
        if any(x is not None and not isinstance(x, str) for x in signature):
            faults["invalid_rows"] += 1
            continue
        if signature in unique:
            continue
        unique.add(signature)
        handle = hashlib.sha256((row.get("recall_handle") or "").encode()).hexdigest()
        keys = snapshot.handles.get(handle, set())
        if keys & snapshot.quarantine or (keys & snapshot.probes and len(keys) > 1):
            faults["ambiguous_feedback"] += 1
            continue
        key = next(iter(keys)) if len(keys) == 1 else None
        kind = row.get("verdict")
        if kind == "followup_get" and isinstance(row.get("pack_id"), str):
            key = row["pack_id"]
            if key in snapshot.quarantine:
                continue
        if kind != "followup_get" and (kind not in ("helpful", "misleading") or
                                       row.get("actor_kind") not in ("human", "agent")):
            continue
        if key in snapshot.probes or row.get("probe") is True:
            probe_events[kind] += 1
            continue
        # The legacy followup writer has no ticket. Neither a shared session
        # nor a shared source can prove that a mixed event belongs to a user.
        if key is None and snapshot.ambiguous_feedback(row):
            events["unattributed"] += 1
            continue
        events[kind] += 1
        if kind == "followup_get":
            ident, when = row.get("memory_id"), stamp(row["created_at"])
            # A pinned server event wins. Legacy events need an unambiguous
            # session and source within the same follow-up window.
            candidates = [key] if key else [k for k, i in pointers if i == ident
                          and natural[k].get("session_key") == row.get("session_key")]
            matches = [k for k in candidates if (k, ident) in pointers
                       and natural[k]["agent"] == row.get("agent")
                       and dt.timedelta() <= when - stamp(natural[k]["created_at"]) <= LOOKBACK]
            if len(matches) == 1:
                expanded.add((matches[0], ident))
            continue
        if key not in natural:
            continue
        pack = natural[key]
        if (row.get("actor_kind") == "agent" and row.get("recall_handle") and
                row.get("agent") == pack["agent"] and row.get("session_key") == pack.get("session_key")
                and row.get("memory_id") in {i["id"] for i in authorized_revisions(pack)}
                and stamp(row["created_at"]) >= stamp(pack["created_at"])
                and row.get("signal_source") == "agent_verified" and row.get("evidence")):
            (positives if kind == "helpful" else negative).add(key)
    valid, probes = Counter(), Counter()
    received = set()
    for key in packs.keys() & snapshot.histories.keys():
        attempts = snapshot.histories[key]
        current = attempts[max(attempts)]
        bucket = probes if key in snapshot.probes else valid
        bucket["delivered"] += 1
        bucket["adopted"] += any(r.get("used") for r in attempts.values())
        if "success" in current:
            bucket["verified" if current["success"] else "failed"] += 1
        received.add(key)
    counts=len(packs)
    costs=sorted(row["estimated_tokens"] for row in natural.values()
                 if type(row.get("estimated_tokens")) is int and row["estimated_tokens"]>=0)
    warnings = [p["conflict_warnings"] for p in natural.values()
                if type(p.get("conflict_warnings")) is int and p["conflict_warnings"] >= 0]
    omissions = [s.get("budget_omitted_count") for p in natural.values()
                 if isinstance((s := p.get("filtered_summary")), dict)
                 and type(s.get("budget_omitted_count")) is int]
    empty_after_omission = sum(
        1 for p in natural.values()
        if not p["source_ids"]
        and isinstance((s := p.get("filtered_summary")), dict)
        and type(s.get("budget_omitted_count")) is int
        and s.get("budget_omitted_count") > 0
    )
    natural_packs = len(natural)
    # Preserve the historical all-traffic counter. Only exact client receipts enter
    # the observed funnel, never feedback tickets or legacy file hashes.
    confirmed = received | positives | negative
    natural_received = confirmed & natural.keys()
    natural_adopted = valid["adopted"]
    if enabled():
        natural_received = {key for key in received & natural.keys() if "delivery_items" in natural[key]}
        natural_adopted = sum(any(r.get("used") for r in snapshot.histories[key].values())
                              for key in natural_received)
    judged = valid["verified"] + valid["failed"]
    funnel = dict(
        server_output=natural_packs,
        server_output_with_sources=sum(bool(p["source_ids"]) for p in natural.values()),
        client_received=len(natural_received),
        client_received_unknown=natural_packs - len(natural_received),
        agent_adopted=natural_adopted,
        agent_adoption_unknown=natural_packs - natural_adopted,
        **task_summary(natural, snapshot.histories, faults),
        memory_net_benefit="unknown",
    )
    result=dict(start=start.isoformat(),end_exclusive=end.isoformat(),packs=counts,
        calendar_dates_touched=len({stamp(p["created_at"]).astimezone(ZONE).date() for p in packs.values()}),
        with_sources=sum(bool(p["source_ids"]) for p in packs.values()),matched_service_logs=len(linked),
        with_session=sum(bool(p.get("session_key")) for p in packs.values()),
        with_revisions=sum("delivery_items" in p and bool(authorized_revisions(p)) for p in packs.values()),
        with_legacy_hashes=sum("delivery_items" not in p and bool(authorized_revisions(p)) for p in packs.values()),
        with_eligible_memory=sum(bool(authorized_revisions(p)) for p in packs.values()),
        instrumented_packs=sum("feedback_handle_hash" in p for p in packs.values()),
        packs_with_conflict_warning=sum(w > 0 for w in warnings),
        conflict_warnings=sum(warnings), conflict_status_unknown=natural_packs-len(warnings),
        packs_with_budget_omissions=sum(n > 0 for n in omissions),
        budget_omitted_total=sum(n for n in omissions if n > 0),
        packs_empty_after_budget_omission=empty_after_omission,
        rules_incomplete=sum(p.get("rules_incomplete") is True for p in natural.values()),
        rules_unknown=sum("rules_incomplete" not in p for p in natural.values()),
        bytes_p95=costs[math.ceil(.95*len(costs))-1] if costs else None,bytes_samples=len(costs),
        unattributed_feedback=events["unattributed"],
        compact_pointers=len(pointers), expanded_pointers=len(expanded),
        pointer_expansion_rate=len(expanded)/len(pointers) if pointers else None,
        task_unsealed=len(snapshot.unsealed & packs.keys()),
        followup_gets=events["followup_get"],helpful_events=events["helpful"],
        misleading_events=events["misleading"],linked_helpful_packs=len(positives),linked_misleading_packs=len(negative),
        delivery_confirmed=len(confirmed),delivery_unknown=counts-len(confirmed),
        used_with_proof=valid["adopted"],passed=valid["verified"],failed=valid["failed"],
        probes=dict(delivered=probes["delivered"], used=probes["adopted"],
                    passed=probes["verified"], failed=probes["failed"],
                    server_output=len(packs.keys() & snapshot.probes),
                    helpful_events=probe_events["helpful"], misleading_events=probe_events["misleading"],
                    followup_gets=probe_events["followup_get"]),
        quarantined_packs=len(packs.keys() & snapshot.quarantine),
        outcome_unknown=natural_packs-judged,success_rate=valid["verified"]/judged if judged else None,
        funnel=funnel,
        handoffs=handoffs(vault,start,end,faults),faults=dict(faults))
    if snapshot.jobs:
        result["client_tasks"] = tasks.summarize(packs, snapshot.jobs)
    if enabled():
        result.update(observations(natural, snapshot.histories))
    return result


def run(vault, out, *, now, proofs=None):
    vault=Path(vault).resolve()
    out=Path(out)
    if out.is_symlink() or out.resolve().is_relative_to(vault):
        raise ValueError("store aggregates separately from the vault")
    out=out.resolve()
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    if out.stat().st_mode & 0o077:
        raise ValueError("monitor output must be a private directory")
    if not (out/".gitignore").exists() and not any(out.iterdir()):
        private_write(out/".gitignore","*\n",overwrite=False)
    fd=os.open(out/"monitor.lock",os.O_CREAT|os.O_RDWR|getattr(os,"O_NOFOLLOW",0),0o600)
    with os.fdopen(fd,"a+b") as lock:
        locks.flock(lock,locks.LOCK_EX)
        try:
            return publish(vault,out,now,proofs)
        finally:
            locks.flock(lock,locks.LOCK_UN)


def publish(vault, out, now, proofs):
    clock = now.astimezone(ZONE)
    start = clock - dt.timedelta(days=7)
    latest = out / "latest.json"
    previous = json.loads(read_file(latest) or b"{}")
    since = clock - dt.timedelta(days=1)
    if previous:
        since = stamp(previous["as_of"])
        if not since or since > clock:
            raise ValueError("invalid monitor clock")
        if since == clock:
            return previous
    cursor = previous.get("receipt_cursor")
    snapshot = Snapshot(vault, clock, proofs, cursor, previous.get("task_cursor"))
    week = measure(vault, start, clock, snapshot=snapshot)
    delta = measure(vault, since, clock, snapshot=snapshot)
    prior = previous.get("window", {})
    # The week is a pack cohort. New checks use the committed journal position,
    # including checks for packs that have already aged out of that cohort.
    if cursor is not None:
        arrivals = Counter((r.get("probe", False), r["success"]) for r in snapshot.arrivals)
        for probe, bucket in ((False, delta), (True, delta["probes"])):
            bucket["passed"] = arrivals[probe, True]
            bucket["failed"] = arrivals[probe, False]
        judged = delta["passed"] + delta["failed"]
        delta["success_rate"] = delta["passed"] / judged if judged else None
    alerts = [k for k in ("misleading_events", "rules_incomplete", "conflict_warnings", "failed") if delta[k]]
    if delta["funnel"]["server_output"] and not delta["funnel"]["server_output_with_sources"]:
        alerts.append("no_sources")
    if delta["packs_empty_after_budget_omission"]:
        alerts.append("budget_starved")
    if cursor is None and "failed" not in alerts and week["failed"] > prior.get("failed", 0):
        alerts.append("failed")
    if (delta["probes"]["failed"] or
            (cursor is None and week["probes"]["failed"] > prior.get("probes", {}).get("failed", 0))):
        alerts.append("probe_failed")
    # Late completions must alert exactly once, independent of pack creation.
    if snapshot.jobs:
        delta["client_tasks"] = tasks.summarize(snapshot.packs, snapshot.new_jobs)
    for group in delta.get("client_tasks", []):
        if group["missing_receipts"]:
            alerts.append("task_missing_receipt")
        if group.get("failed"):
            alerts.append("task_failed")
    if any(not previous or stamp(snapshot.packs[key]["created_at"]) + dt.timedelta(seconds=300) > since
           for key in snapshot.unsealed):
        alerts.append("task_unsealed")
    alerts = list(dict.fromkeys(alerts))
    if week["faults"] and week["faults"]!=prior.get("faults"):
        alerts.append("faults")
    if week["handoffs"]["expired_without_ack"]>prior.get("handoffs",{}).get("expired_without_ack",0):
        alerts.append("expired_without_ack")
    first_judged = bool(week["passed"]+week["failed"]) and not (prior.get("passed") or prior.get("failed"))
    if first_judged:
        alerts.append("first_judged_outcome")
    status = "no_activity" if not week["funnel"]["server_output"] else (
        "no_judged_outcomes" if week["funnel"]["task_success_rate"] is None else "measured")
    report = dict(schema=2, as_of=clock.isoformat(), window=week, since_last_check=delta,
                  status=status, alerts=alerts, receipt_cursor=snapshot.journal.cursor)
    if snapshot.done.seals:
        report["task_cursor"] = snapshot.done.cursor
    raw=json.dumps(report,sort_keys=True,indent=2)+"\n"
    private_write(out/(clock.date().isoformat()+".json"),raw)
    private_write(latest,raw)
    return report


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--vault",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--proofs",type=Path)
    args=p.parse_args()
    print(json.dumps(run(args.vault,args.out,now=dt.datetime.now(ZONE),proofs=args.proofs),indent=2))
