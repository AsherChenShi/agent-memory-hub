"""Read-only recall quality and lifecycle metrics for the personal vault."""
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
import json
import sqlite3

import memory_feedback
from memory_episodes import local_path
from memory_provenance import markdown_notes
from memory_startup import startup_size_report
from memory_tombstones import LEDGER, parse_ledger
from memory_trace import TERMINAL_STATUSES


def pack_suppressions(root, mcp, *, conn=None):
    activity = mcp.pack_activity()
    candidates = activity.candidate_ids()
    if not candidates:
        return []
    if conn is None:
        # Standalone metrics use the same indexing and access rules, without modifying the vault.
        with closing(sqlite3.connect(":memory:")) as ephemeral:
            ephemeral.row_factory = sqlite3.Row
            mcp._populate_index(ephemeral)
            return _pack_suppressions(root, mcp, ephemeral, activity, candidates)
    return _pack_suppressions(root, mcp, conn, activity, candidates)


def _pack_suppressions(root, mcp, conn, activity, candidates):
    agents = {mcp.canonical_agent_id(agent) for agent in mcp.load_policy().get("agents", {})}
    agents.update(activity.references)
    agents.add("codex")
    results = []
    for row in conn.execute(
        """SELECT id, path, title, type, authority_level, agent_visibility, status, scope,
                  sensitivity, project, evidence_meta FROM memories WHERE status = 'active' ORDER BY id"""
    ):
        ident = row["id"]
        if ident not in candidates or (root / row["path"]).resolve() != root / row["path"]:
            continue
        evidence = json.loads(row["evidence_meta"] or "{}")
        if not mcp.memory_conflicts.valid_on(evidence, date.today().isoformat()):
            continue
        reasons = {}
        for agent in sorted(agents):
            access = mcp.authorize(row, agent)
            candidate = {"id": ident, "type": row["type"], "authority_level": row["authority_level"],
                         "access": access, "pack_pin": evidence.get("pack_pin")}
            reason = activity.reason(candidate, agent)
            if reason:
                reasons.setdefault(reason, {})[agent] = (
                    activity.references[agent][ident] if reason == "blind_reference" else activity.exposures[ident]
                )
        if reasons:
            results.append({
                **{key: row[key] for key in ("id", "title", "path")},
                "auto_demoted_from_pack": True,
                "threshold": activity.threshold,
                "reasons": reasons,
            })
    return results


def recall_health(root, mcp, *, conn=None):
    feedback, _, _ = memory_feedback.tally(root)
    totals = Counter()
    for counts in feedback.values():
        totals.update(counts)
    helpful = totals["human_helpful"] + totals["agent_helpful"]
    misleading = totals["human_misleading"] + totals["agent_misleading"]
    recalled = Counter()
    events = pack_events = 0
    for recall in memory_feedback.recalls(root):
        events += 1
        if not recall.get("delegation_jti") and recall.get("tool", "context_pack") == "context_pack":
            pack_events += 1
        recalled.update(memory_feedback.recall_ids(recall))
    total_recalled = sum(recalled.values())
    top = sorted(((ident, counts) for ident, counts in feedback.items()
                  if counts["human_misleading"] or counts["agent_misleading"]),
                 key=lambda entry: (-entry[1]["human_misleading"] - entry[1]["agent_misleading"], entry[0]))[:10]
    recent = []
    verified = Counter()
    for entry in memory_feedback.feedback_events(root):
        if entry["actor_kind"] == "agent" and entry.get("evidence"):
            recent.append(entry)
            if entry["signal_source"] in {"agent_verified", "episode_verified"}:
                verified[entry["verdict"]] += 1
    recent.sort(key=lambda entry: memory_feedback.stamp(entry["created_at"]), reverse=True)
    recent = recent[:20]
    low_utility = []
    threshold = memory_feedback.pack_threshold(mcp.load_staleness_config())
    wanted = {ident for ident, count in recalled.items() if count >= threshold}
    wanted.update(entry["memory_id"] for entry in recent)
    notes = {}
    if wanted:
        for directory in ("agents", "profile", "projects", "wiki"):
            for path, meta, _ in markdown_notes(root, mcp.split_frontmatter, directory, recursive=True):
                ident = str(meta["id"])
                if ident not in wanted or meta.get("sensitivity") == "secret":
                    continue
                link = {"id": ident, "path": path.relative_to(root).as_posix(), "title": meta.get("title") or ident}
                notes[ident] = link
                counts = feedback.get(ident, Counter())
                rules = dict(meta, authority_level=meta.get("authority_level") or meta.get("authority"))
                if (meta.get("status", "active") == "active" and recalled[ident] >= threshold
                        and meta.get("pack_pin") is not True and not memory_feedback.pack_rule(rules)
                        and not any(counts[key] for key in memory_feedback.POSITIVE_SIGNALS)):
                    low_utility.append({**link, "recalls": recalled[ident]})
    return {
        'helpful': helpful, 'misleading': misleading, 'recall_events': events,
        'context_pack_events': pack_events,
        'agent_verified_helpful': verified["helpful"], 'agent_verified_misleading': verified["misleading"],
        'total_recalled_entries': total_recalled,
        **{key: totals[key] for key in memory_feedback.BUCKETS if key != "verified_agent_helpful"},
        'misleading_recall_rate': misleading / max(1, helpful + misleading),
        'misleading_per_recall': misleading / max(1, total_recalled),
        'recent_auto_feedback': [
            {**notes.get(entry["memory_id"], {"id": entry["memory_id"]}),
             **{key: entry.get(key) for key in ("verdict", "agent", "evidence", "signal_source", "created_at")}}
            for entry in recent
        ],
        'low_utility_recalls': sorted(low_utility, key=lambda item: (-item["recalls"], item["id"])),
        'auto_suppressed_from_pack': pack_suppressions(root, mcp, conn=conn),
        'top_misleading': [
            {'id': ident, 'helpful': counts["human_helpful"] + counts["agent_helpful"],
             'misleading': counts["human_misleading"] + counts["agent_misleading"], 'recalls': recalled[ident]}
            for ident, counts in top
        ],
    }

def lifecycle_health(root, mcp, today):
    # A current Markdown record wins over a retained tombstone of the same ID.
    # A tombstone also preserves lifecycle history for notes no longer present.
    path = local_path(root, LEDGER)
    try:
        ledger = parse_ledger(path.read_text(encoding='utf-8')) if path.is_file() else {}
        tombstones = {}
        for record in ledger.values():
            ident, action = record['memory_id'], record['action']
            if action in TERMINAL_STATUSES:
                day = mcp._parse_day(record.get('created_at')) or date.min
                tombstones[ident] = max(tombstones.get(ident, (date.min, '')), (day, action))
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError('Invalid tombstone ledger') from error

    items = tombstones.copy()
    statuses = ('active', 'superseded', 'recalled', 'rejected')
    # Read rejected records first so a canonical copy takes precedence.
    for directory in ('inbox/rejected', 'agents', 'profile', 'projects', 'wiki'):
        for _, meta, _ in markdown_notes(root, mcp.split_frontmatter, directory, recursive=True):
            status = meta.get('status', 'active')
            if status not in (('rejected',) if directory == 'inbox/rejected' else statuses):
                continue
            ident = str(meta['id'])
            day = mcp._parse_day(meta.get(f'{status}_at'))
            if day is None:
                tombstone_day, action = tombstones.get(ident, (None, None))
                day = tombstone_day if action == status else None
            items[ident] = (day or mcp._parse_day(meta.get('updated_at')) or date.min, status)

    counts = Counter(status for _, status in items.values())
    cutoff = today - timedelta(days=29)
    recent = Counter(status for day, status in items.values()
                     if status in TERMINAL_STATUSES and cutoff <= day <= today)
    total = len(items)
    churn = sum(counts[status] for status in TERMINAL_STATUSES)
    return {
        'lifecycle_counts': {status: counts[status] for status in statuses},
        'lifecycle_ratios': {status: counts[status] / max(1, total) for status in statuses},
        'total_lifecycle_items': total, 'tombstones': len(ledger),
        'churn_rate': churn / max(1, total),
        'churn_count_30d': sum(recent.values()),
        'churn_rate_30d': sum(recent.values()) / max(1, total),
        'churn_counts_30d': {status: recent[status] for status in statuses if status in TERMINAL_STATUSES},
    }


def analyze(root, mcp, *, home=None, conn=None):
    return {**recall_health(root, mcp, conn=conn), **lifecycle_health(root, mcp, date.today()),
            'startup_sizes': startup_size_report(root, home=home)}


def summary(report):
    print(f"Misleading recall {report['misleading_recall_rate']:.1%} of feedback "
          f"({report['misleading']} misleading, {report['helpful']} helpful, "
          f"{report['total_recalled_entries']} logged recalls).")
    print(f"Human +{report['human_helpful']}/−{report['human_misleading']} · "
          f"Agent +{report['agent_helpful']}/−{report['agent_misleading']} · "
          f"{report['followup_gets']} deep-read follow-ups.")
    for item in report["low_utility_recalls"]:
        print(f"Low-utility recall {item['id']} · {item['recalls']} exposures")
    for item in report["auto_suppressed_from_pack"]:
        print(f"Automatically excluded from default packs: {item['id']} ({', '.join(item['reasons'])})")
    print(f"Lifecycle churn {report['churn_rate']:.1%} overall, {report['churn_rate_30d']:.1%} in the last 30 days.")
    print(f"{len(report['startup_sizes']['truncation_warnings'])} startup size warning(s).")
