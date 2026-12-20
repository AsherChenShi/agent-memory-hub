"""Replayable recall feedback. JSONL is authoritative and SQLite is derived."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
import re
import unicodedata
from uuid import uuid4

from memory_episodes import HARVEST_ORIGIN, digest, identifier, local_path, private_write, read_events, vault_lock
import memory_security
import memory_security_state
from memory_semantics import PROCEDURAL_TYPES, procedure_metadata
from memory_trace import append_pack, pack_records, references
from memory_trajectories import command, evidence_ref, trace_cases
from memory_views import CANONICAL
from secret_scan import scan_text

LEGACY_LOG = "logs/memory-feedback.ndjson"
FEEDBACK_LOG = "logs/feedback.jsonl"
RECALL_LOG = "logs/recalls.jsonl"
VERDICTS = ("helpful", "misleading")
AGENTS = {"codex", "claude_code", "antigravity", "gemini_cli", "workbuddy", "hermes"}
BUCKETS = ("human_helpful", "human_misleading", "agent_helpful", "agent_misleading",
           "followup_gets", "pack_exposures", "verified_agent_helpful")
LOOKBACK = timedelta(hours=1)
MAX_AGENT_BOOST = 2.0
DEFAULT_LOW_UTILITY_EXPOSURES = 10
POSITIVE_SIGNALS = ("human_helpful", "agent_helpful", "followup_gets")


def pack_threshold(config):
    value = config.get("low_utility_pack_exposures", DEFAULT_LOW_UTILITY_EXPOSURES)
    if type(value) is not int or value < 1:
        raise ValueError("low_utility_pack_exposures must be a positive integer")
    return value


def pack_rule(item):
    return item.get("type") == "preference" or memory_security.high_authority(item)


def stamp(value):
    try:
        time = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return time.replace(tzinfo=timezone.utc) if time.tzinfo is None else time
    except (AttributeError, ValueError):
        return None


def records(root, relative):
    path = local_path(root, relative)
    if path.is_file():
        with path.open("rb") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(event, dict):
                    yield event


def append(root, relative, events):
    if not events:
        return
    path = local_path(root, relative)
    history = path.read_bytes().decode("utf-8", errors="replace") if path.exists() else ""
    if history and not history.endswith("\n"):
        history += "\n"
    private_write(path, history + "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events))


def event(memory_id, verdict, actor, source, *, agent=None, evidence=None, session_key=None,
          created_at=None, **extra):
    created_at = created_at or datetime.now(timezone.utc).isoformat()
    return dict(memory_id=memory_id, verdict=verdict, signal=verdict, actor_kind=actor,
                signal_source=source, agent=agent, evidence=evidence, session_key=session_key,
                created_at=created_at, updated_at=created_at, **extra)


def event_keys(entry):
    ident, verdict, actor = (entry[key] for key in ("memory_id", "verdict", "actor_kind"))
    if actor == "telemetry":
        return [(ident, actor, entry.get("agent"), entry.get("session_key"))]
    keys = []
    if isinstance(entry.get("recall_handle"), str):
        keys.append((ident, "recall_ticket", entry["recall_handle"]))
    if actor == "agent":
        session = entry.get("session_key")
        day = stamp(entry["created_at"]).astimezone(timezone.utc).date().isoformat()
        keys.append((ident, actor, session or day, verdict))
        if entry.get("transition"):
            keys.append((ident, entry["signal_source"], entry["transition"]))
    return keys


def feedback_events(root):
    seen = set()
    for relative in (LEGACY_LOG, FEEDBACK_LOG):
        for row in records(root, relative):
            actor = row.get("actor_kind", "human")
            verdict = row.get("verdict", row.get("signal"))
            ident = row.get("memory_id", row.get("id"))
            created = row.get("created_at", row.get("updated_at"))
            if (not isinstance(ident, str) or not ident or not stamp(created)
                    or actor not in ("human", "agent", "telemetry")
                    or verdict not in (("followup_get",) if actor == "telemetry" else VERDICTS)
                    or any(row.get(key) is not None and not isinstance(row[key], str)
                           for key in ("session_key", "agent", "transition", "signal_source", "evidence"))):
                continue
            entry = {**row, "memory_id": ident, "actor_kind": actor, "verdict": verdict,
                     "signal": verdict, "created_at": created, "updated_at": created,
                     "signal_source": row.get("signal_source")}
            keys = event_keys(entry)
            if not seen.intersection(keys):
                seen.update(keys)
                yield entry


def pending_events(root, events):
    seen = {key for entry in feedback_events(root) for key in event_keys(entry)}
    for entry in events:
        keys = event_keys(entry)
        if not seen.intersection(keys):
            seen.update(keys)
            yield entry


def record(root, events, relative=FEEDBACK_LOG):
    """Caller holds the vault lock. Retries replay the same event keys."""
    pending = list(pending_events(root, events))
    append(root, relative, pending)
    return pending


def recalls(root):
    seen = set()
    # The existing pack audit is also a recall source, including legacy packs.
    for source in (records(root, RECALL_LOG), pack_records(root)):
        for row in source:
            key = row.get("recall_id") or row.get("pack_id")
            if isinstance(key, str) and key not in seen:
                seen.add(key)
                if "telemetry_source_ids" in row:
                    row = {**row, "source_ids": row["telemetry_source_ids"]}
                yield row


def recall_ids(row):
    hashes = row.get("source_hashes")
    shared = {ident for ident, info in hashes.items()
              if isinstance(info, dict) and info.get("layer") == "team"} if isinstance(hashes, dict) else set()
    return set(references(row.get("source_ids"))) - shared - set(references(row.get("team_ids")))


def log_recall(root, args, agent, project, source_ids, tool, *, recall_id=None, pack_usage=None):
    if (not source_ids and not pack_usage) or not isinstance(agent, str) or scan_text(agent):
        return
    if project and (not isinstance(project, str) or scan_text(project)
                    or any(unicodedata.category(char).startswith("C") for char in project)):
        return
    session = valid_session(args.get("session_key"), strict=False)
    entry = dict(recall_id=recall_id or uuid4().hex, source_ids=sorted(set(source_ids)),
                 agent=agent, project=project, session_key=session, tool=tool,
                 created_at=datetime.now(timezone.utc).isoformat())
    if pack_usage:
        entry.update(pack_usage)
    with vault_lock(root):
        append_pack(root, entry, filename="recalls.jsonl")


def valid_session(value, *, strict=True):
    if value is not None:
        try:
            key = identifier(value)
            if any(hit["rule"] != "high_entropy" for hit in scan_text(key)):
                raise ValueError("Likely secret in session key")
            return key
        except ValueError:
            if strict:
                raise ValueError("Invalid feedback session key") from None
    return None


def canonical(row, root=None):
    if row is None or not row["path"].startswith(CANONICAL):
        return False
    return root is None or (root / row["path"]).resolve() == root / row["path"]


def pack_reference_ids(row):
    if "pack_reference_ids" in row:
        return set(references(row["pack_reference_ids"]))
    # Historical audit entries identify injected redacted stubs by warning.
    explanations = row.get("explanations")
    return {
        entry.get("id") for entry in (explanations if isinstance(explanations, list) else ())
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
        and "reference_only" in references(entry.get("warnings")) and entry.get("layer") != "team"
    } & recall_ids(row)


class PackActivity:
    """Recall and engagement history used to decide default-pack eligibility."""

    def __init__(self, root, threshold, canonical_agent):
        self.threshold = threshold
        self.exposures = Counter()
        self.references = defaultdict(Counter)
        self.engaged = set()
        self.reference_engaged = defaultdict(set)
        seen_references = set()
        for row in recalls(root):
            if row.get("delegation_jti"):
                continue
            if row.get("tool", "context_pack") != "context_pack":
                self.exposures.update(recall_ids(row))
                continue
            refs = pack_reference_ids(row)
            allowed = set(references(row["pack_allowed_ids"])) if "pack_allowed_ids" in row else recall_ids(row) - refs
            self.exposures.update(allowed)
            self._count_references(row, refs, canonical_agent, seen_references)
        # Older recalls.jsonl rows can precede a matching audit with stub detail.
        for row in pack_records(root):
            if not row.get("delegation_jti"):
                self._count_references(row, pack_reference_ids(row), canonical_agent, seen_references)
        for row in feedback_events(root):
            if row["verdict"] not in {"helpful", "followup_get"}:
                continue
            ident = row["memory_id"]
            self.engaged.add(ident)
            agent = row.get("agent")
            key = canonical_agent(agent) if agent and row["actor_kind"] != "human" else None
            self.reference_engaged[key].add(ident)

    def _count_references(self, row, refs, canonical_agent, seen):
        agent = row.get("agent")
        if not isinstance(agent, str) or not agent or agent.startswith("["):
            return
        agent = canonical_agent(agent)
        pack_id = row.get("recall_id") or row.get("pack_id")
        for ident in refs:
            key = (pack_id, agent, ident)
            if key not in seen:
                self.references[agent][ident] += 1
                seen.add(key)

    def reason(self, item, agent):
        ident = item["id"]
        if item.get("pack_pin") is True:
            return None
        if item["access"] == "reference":
            if (self.references[agent][ident] >= self.threshold and ident not in self.reference_engaged[None]
                    and ident not in self.reference_engaged[agent]):
                return "blind_reference"
        elif (item["access"] == "allow" and self.exposures[ident] >= self.threshold
              and ident not in self.engaged and not pack_rule(item)):
            return "low_utility"
        return None

    def candidate_ids(self):
        return {ident for counts in (self.exposures, *self.references.values())
                for ident, count in counts.items() if count >= self.threshold}


def validate_text(scan, value, field, minimum=1):
    if (not isinstance(value, str) or not minimum <= len(value.strip()) <= len(value) <= 400
            or any(unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in value)):
        raise ValueError(f"{field} must be a single line of {minimum} to 400 characters")
    credential = re.search(
        r"(?i)(?:\b(?:api[_-]?key|password|passwd|secret|access[_-]?token|auth[_-]?token|token)"
        r"\s*=\s*[\w+/=-]{8,}|[?&](?:token|key|password|secret|signature|auth|access_token)=)", value)
    if scan(value) or credential:
        raise ValueError(f"{field} contains a likely secret")
    return value.strip()


def authorization(mcp, agent):
    return agent in AGENTS and mcp.agent_policy(agent, allow_fallback=False).get("write_mode") == "proposal_only"


def authorize_ticket(root, args, agent, ident, project, session, verdict, *, rate_actor=None):
    memory_security_state.limit_feedback(root, rate_actor or agent, session, ident, verdict)
    if "recall_id" in args:
        handle, ticket_session = memory_security_state.check_ticket(
            root, args["recall_id"], agent=agent, project=project, session=session, target=ident)
        return {"recall_handle": handle, "session_key": ticket_session}
    if args.get("strict_recall") or os.environ.get("AGENT_MEMORY_STRICT_RECALL", "").lower() in {"1", "true", "yes"}:
        raise ValueError("A valid recall_id is required in strict recall mode")
    return {"session_key": session}


def verified(mcp, conn, args):
    agent = mcp.canonical_agent_id(args.get("agent") or "codex")
    if not authorization(mcp, agent):
        raise PermissionError("Feedback requires a registered proposal-only agent")
    ident = identifier(args.get("id"))
    verdict = args.get("verdict")
    if verdict not in VERDICTS:
        raise ValueError("Invalid feedback verdict")
    evidence = validate_text(mcp.secret_scan_text, args.get("evidence"), "Evidence", minimum=10)
    session = valid_session(args.get("session_key"))
    task = args.get("task")
    if task is not None:
        task = validate_text(mcp.secret_scan_text, task, "Task")
    row = conn.execute("SELECT * FROM memories WHERE id = ?", (ident,)).fetchone()
    if not canonical(row, mcp.ROOT) or row["status"] != "active" or mcp.authorize(row, agent) != "allow":
        raise PermissionError("Feedback target is unavailable")
    project = mcp.feedback_project(args, row)
    authorization_fields = authorize_ticket(mcp.ROOT, args, agent, ident, project, session, verdict)
    return event(ident, verdict, "agent", "agent_verified", agent=agent, evidence=evidence,
                 task=task, **authorization_fields)


def followup(root, row, agent, args, *, from_pack_history=False):
    ident = row["id"]
    session = valid_session(args.get("session_key"), strict=False)
    project = args.get("project") or row["project"]
    now = datetime.now(timezone.utc)
    candidates = []
    for entry in (() if from_pack_history else recalls(root)):
        time = stamp(entry.get("created_at"))
        if (time and now - LOOKBACK <= time <= now and not entry.get("delegation_jti")
                and entry.get("agent") == agent and ident in recall_ids(entry)
                and (not entry.get("project") or entry["project"] == project or
                     (not project and row["scope"] == "global"))
                and (not session or not entry.get("session_key") or entry["session_key"] == session)):
            candidates.append((time, entry))
    if not candidates and not from_pack_history:
        return []
    pack_id = None
    if candidates:
        _, latest = max(candidates, key=lambda pair: (bool(session and pair[1].get("session_key") == session), pair[0]))
        session = valid_session(latest.get("session_key"), strict=False)
        if latest.get("tool") == "context_pack":
            pack_id = latest.get("recall_id")
    with vault_lock(root):
        if not session:
            for entry in feedback_events(root):
                if (entry["actor_kind"] == "telemetry" and entry["memory_id"] == ident
                        and entry.get("agent") == agent and entry.get("window") is True
                        and now - LOOKBACK <= stamp(entry["created_at"]) <= now):
                    return []
        return record(root, [event(ident, "followup_get", "telemetry", "followup_get",
                                   agent=agent, session_key=session or uuid4().hex, window=not session, pack_id=pack_id)])


def init_db(conn):
    # The original aggregate table remains available to legacy consumers.
    columns = ", ".join(f"{key} INTEGER NOT NULL DEFAULT 0" for key in BUCKETS)
    conn.execute(f"CREATE TABLE IF NOT EXISTS memory_feedback_buckets (memory_id TEXT PRIMARY KEY, {columns})")


def tally(root):
    totals, updated, helpful_dates = defaultdict(Counter), {}, {}
    for entry in feedback_events(root):
        ident, actor, verdict = (entry[key] for key in ("memory_id", "actor_kind", "verdict"))
        if actor == "telemetry":
            totals[ident]["followup_gets"] += 1
            continue
        totals[ident][f"{actor}_{verdict}"] += 1
        date = stamp(entry["created_at"])
        if ident not in updated or date > stamp(updated[ident]):
            updated[ident] = entry["created_at"]
        if verdict == "helpful" and actor == "human":
            helpful_dates[ident] = max(helpful_dates.get(ident, ""), date.date().isoformat())
        if (verdict == "helpful" and actor == "agent" and (entry.get("evidence") or "").strip()
                and entry["signal_source"] in {"agent_verified", "episode_verified"}):
            totals[ident]["verified_agent_helpful"] += 1
    for entry in recalls(root):
        if not entry.get("delegation_jti") and entry.get("tool", "context_pack") == "context_pack":
            for ident in recall_ids(entry):
                totals[ident]["pack_exposures"] += 1
    return totals, updated, helpful_dates


def replay(root, conn):
    totals, updated, dates = tally(root)
    tables = {
        "memory_feedback": {ident: (counts["human_helpful"] + counts["agent_helpful"],
                                    counts["human_misleading"] + counts["agent_misleading"], updated[ident])
                            for ident, counts in totals.items() if ident in updated},
        "memory_helpful_recall": {ident: (day,) for ident, day in dates.items()},
        "memory_feedback_buckets": {ident: tuple(counts[key] for key in BUCKETS)
                                    for ident, counts in totals.items()},
    }
    for table, rows in tables.items():
        if rows != {row[0]: tuple(row[1:]) for row in conn.execute(f"SELECT * FROM {table}")}:
            conn.execute(f"DELETE FROM {table}")
            if rows:
                placeholders = ", ".join("?" for _ in range(1 + len(next(iter(rows.values())))))
                conn.executemany(f"INSERT INTO {table} VALUES ({placeholders})",
                                 ((ident, *values) for ident, values in rows.items()))


def buckets(row):
    keys = row.keys()
    return {key: (row[key] or 0) if key in keys else 0 for key in BUCKETS}


def demoted(counts):
    return (counts["human_misleading"] > counts["human_helpful"]
            or (counts["human_helpful"] == 0 and counts["agent_misleading"] >= 2
                and counts["agent_misleading"] > counts["agent_helpful"]))


def protects_from_decay(counts):
    return not demoted(counts) and (counts["human_helpful"] > 0 or (
        counts["human_misleading"] == 0 and counts["agent_helpful"] > counts["agent_misleading"]))


def effective_score(counts):
    positive = 0
    if counts["human_misleading"] <= counts["human_helpful"]:
        positive = (min(MAX_AGENT_BOOST, 0.35 * counts["agent_helpful"])
                    + min(0.6, 0.15 * counts["followup_gets"]))
    return round(counts["human_helpful"] - counts["human_misleading"]
                 + positive - min(MAX_AGENT_BOOST, 0.35 * counts["agent_misleading"]), 6)


def corrections(root, targets, operation, transition):
    now = datetime.now(timezone.utc)
    exposed = set()
    for entry in recalls(root):
        time = stamp(entry.get("created_at"))
        if time and not entry.get("delegation_jti") and now - timedelta(days=14) <= time <= now:
            exposed.update(recall_ids(entry))
    return [event(ident, "misleading", "agent", "lifecycle_correction", agent="lifecycle",
                  evidence=f"{operation} by {transition}", session_key=transition, transition=transition)
            for ident in sorted(set(targets) & exposed)]


def lineage(mcp, meta, targets, transition, operation):
    refs = {ref.removeprefix("memory:") for ref in
            references(meta.get("derived_from")) + references(meta.get("evidence_refs"))
            if ref.startswith("memory:")}
    # A merge confirms reuse of the reviewed source notes themselves.
    if operation == "merge":
        refs.update(targets)
    else:
        refs.difference_update(targets)
    if not refs:
        return []
    mcp._refresh_index()
    with closing(mcp.connect_db()) as conn:
        sources = []
        for ident in sorted(refs):
            row = conn.execute("SELECT path FROM memories WHERE id = ? AND status = 'active'",
                               (ident,)).fetchone()
            if canonical(row, mcp.ROOT):
                sources.append(ident)
    return [event(ident, "helpful", "agent", "lineage_reuse", agent="lifecycle",
                  evidence=f"{operation} reused memory in {transition}", session_key=transition,
                  transition=transition) for ident in sources]


def attributed_episodes(root, mcp, conn, project=None, *, procedure_ids=None):
    base = local_path(root, "sources/conversations")
    projects = [identifier(project)] if project is not None else []
    if project is None and base.is_dir():
        projects = [path.name for path in sorted(base.iterdir())
                    if path.is_dir() and not path.is_symlink() and any(path.glob("*.jsonl"))]
    exposures = defaultdict(list)
    for recall in recalls(root):
        time = stamp(recall.get("created_at"))
        agent = recall.get("agent")
        if (time and isinstance(agent, str) and not recall.get("delegation_jti")):
            exposures[mcp.canonical_agent_id(agent)].append((time, recall))
    for name in projects:
        events = read_events(root, name, include_harvest=procedure_ids is not None)
        unresolved = {case["result_ref"] for case in trace_cases(events)["unresolved"]} if procedure_ids is not None else set()
        calls = {(e["session_id"], e.get("tool_call_id")): e for e in events if e["kind"] == "tool_call"}
        for result in events:
            if result["kind"] != "tool_result" or "exit_code" not in result or result.get("is_recall_echo"):
                continue
            session = result["session_id"]
            call = calls.get((session, result.get("tool_call_id")))
            if not call or call.get("is_recall_echo"):
                continue
            names = [entry.get("tool_name", "") for entry in (call, result)]
            if any(re.search(r"memory[._]feedback$", name, re.I) for name in names):
                continue
            agent = mcp.canonical_agent_id(call.get("agent") or result.get("agent") or "codex")
            agents = {mcp.canonical_agent_id(entry["agent"]) for entry in (call, result) if entry.get("agent")}
            if len(agents) > 1 or not authorization(mcp, agent):
                continue
            # The human-invoked local analyzer reads imported evidence in place.
            # The feedback stores only event references and the exit code.
            if any(entry["sensitivity"] == "secret" for entry in (call, result)):
                continue
            start, end = stamp(call["timestamp"]), stamp(result["timestamp"])
            if start > end:
                continue
            content = call["content"] + "\n" + result["content"]
            matched = set()
            for time, recall in exposures[agent]:
                recall_session = recall.get("session_key")
                same_session = recall_session == session
                if result.get("origin") == HARVEST_ORIGIN and recall_session:
                    from memory_harvester import session_key
                    same_session = same_session or session_key(agent, recall_session) == session
                if (recall.get("project") not in (None, "", name) or time > start
                        or (not same_session if recall_session else start - time > LOOKBACK)):
                    continue
                matched.update(recall_ids(recall))
            if procedure_ids is not None:
                matched.intersection_update(procedure_ids)
            for ident in sorted(matched):
                explicit = re.search(r"(?<![\w.-])" + re.escape(ident) + r"(?![\w.-])", content)
                row = conn.execute("SELECT * FROM memories WHERE id = ?", (ident,)).fetchone()
                if (not canonical(row, root) or row["status"] != "active" or row["project"] not in ("", None, name)
                        or mcp.authorize(row, agent) != "allow"):
                    continue
                entry = json.loads(row["evidence_meta"] or "{}").get("script_entry") if procedure_ids is not None else None
                script_matched = (isinstance(entry, str) and "/" in entry
                                  and re.search(r"(?<![\w./-])" + re.escape(entry) + r"(?![\w./-])", command(call)))
                if explicit or script_matched:
                    yield ident, name, agent, result, evidence_ref(result) in unresolved


def episode_candidates(root, mcp, conn, project=None):
    candidates = {}
    for ident, name, agent, result, _ in attributed_episodes(root, mcp, conn, project):
        session = result["session_id"]
        code = result["exit_code"]
        verdict = "misleading" if code else "helpful"
        key = (ident, session)
        # A verified failure wins when a session contains both outcomes.
        if key in candidates and (not code or candidates[key]["verdict"] == "misleading"):
            continue
        candidates[key] = event(
            ident, verdict, "agent", "episode_verified", agent=agent, session_key=session,
            evidence=f"Episode {session}/{result['event_id']}: tool exited {code}", project=name,
        )
    return list(pending_events(root, candidates.values()))


def skill_candidates(root, mcp, *, project=None):
    """Assess reuse and execution evidence locally, without recording feedback or edits."""
    if project is not None:
        identifier(project)
    mcp.require_agent_access()
    with vault_lock(root):
        mcp.refresh_index()
        with closing(mcp.connect_db()) as conn:
            rows = {row["id"]: row for row in conn.execute(
                "SELECT * FROM memories WHERE status = 'active' AND sensitivity <> 'secret' "
                "AND type IN ('runbook', 'pitfall', 'procedural') ORDER BY id")
                    if canonical(row, root) and (project is None or row["project"] in ("", None, project))}
            outcomes = defaultdict(list)
            if rows:
                for ident, _, _, result, unresolved in attributed_episodes(root, mcp, conn, project, procedure_ids=rows):
                    outcomes[ident].append((result, unresolved))
    totals, _, _ = tally(root)
    hits = Counter(ident for recall in recalls(root) if not recall.get("delegation_jti") for ident in recall_ids(recall))
    promotions, revisions = [], []
    for ident, row in rows.items():
        counts = totals[ident]
        verified = counts["human_helpful"] + counts["verified_agent_helpful"]
        misleading = counts["human_misleading"] + counts["agent_misleading"]
        failed = [evidence_ref(result) for result, unresolved in outcomes[ident] if unresolved]
        successes = {result["session_id"] for result, _ in outcomes[ident] if result["exit_code"] == 0}
        contract = procedure_metadata(json.loads(row["evidence_meta"] or "{}"))
        item = {"id": ident, "path": row["path"], "title": row["title"], "type": row["type"],
                "recall_hits": hits[ident], "verified_helpful": verified, "misleading": misleading,
                "successful_sessions": len(successes), "failure_refs": failed,
                "structured": {"trigger", "steps", "verify_cmd"} <= contract.keys()}
        if misleading or failed:
            revisions.append(item | {"next": "review evidence and propose a revision"})
        elif hits[ident] >= 3 and verified >= 2:
            promotions.append(item | {"next": f"agent-memory-cli hygiene export-skill {ident}"})
    return {"examined": len(rows), "promotion_candidates": promotions, "revision_candidates": revisions}


def review_episodes(root, mcp, *, project=None, apply=False, if_preview=None):
    """Preview episode attribution or record the reviewed candidate revision."""
    import memory_changes

    mcp.require_agent_access(write=apply)
    with vault_lock(root):
        if apply:
            memory_changes.recover(root)
        mcp._refresh_index()
        with closing(mcp.connect_db()) as conn, conn:
            candidates = episode_candidates(root, mcp, conn, project)
            revision = digest(json.dumps([
                {key: value for key, value in entry.items() if key not in {"created_at", "updated_at"}}
                for entry in candidates
            ], sort_keys=True))
            if if_preview is not None and (not apply or if_preview != revision):
                raise ValueError("Episode feedback candidates changed. Preview again before applying.")
            if apply and record(root, candidates):
                mcp.replay_memory_feedback(conn)
    return {"applied": apply, "project": project, "candidates": candidates, "preview_revision": revision}
