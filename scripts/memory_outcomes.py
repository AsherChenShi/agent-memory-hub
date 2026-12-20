"""Private, operator-supplied evidence joins. No automatic attribution to a model."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
from memory_trace import pack_records


def summarize(records, receipts):
    packs = {p["pack_id"]: p for p in records if "delivery_items" in p and not p.get("delegation_jti")}
    counts = Counter(outputs=len(packs), delivered=0, adopted=0, verified=0, failed=0)
    seen, usage, reuse = set(), [], []
    for row in receipts:
        pid = row["pack_id"]
        pack = packs.get(pid)
        if not pack or pid in seen or row["recipient"] != pack["agent"]:
            raise ValueError("receipt scope mismatch or duplicate")
        seen.add(pid)
        sent = {i["id"]: i["revision"] for i in pack["delivery_items"]}
        received, used = row["received"], row.get("used", {})
        if (not received or not received.items() <= sent.items() or not used.items() <= received.items()
                or not re.fullmatch("[0-9a-f]{64}", row["receipt_hash"])):
            raise ValueError("unverified delivery")
        counts["delivered"] += 1
        counts["adopted"] += bool(used)
        if "success" in row:
            if (not used or type(row["success"]) is not bool or not re.fullmatch("[0-9a-f]{64}", row["result_hash"])):
                raise ValueError("outcome without evidence")
            counts["verified" if row["success"] else "failed"] += 1
            for ident in used:
                source = next(i for i in pack["delivery_items"] if i["id"] == ident)
                if source.get("source_revision"):
                    reuse.append(dict(memory_id=ident, source_revision=source["source_revision"],
                                      agent=row["recipient"], session=pack.get("session_key"),
                                      success=row["success"], result_hash=row["result_hash"]))
        if "tokens" in row:
            tokens = row["tokens"]
            if type(tokens) is not int or tokens < 0:
                raise ValueError("invalid usage")
            usage.append(tokens)
    return dict(counts, unknown_delivery=len(packs)-len(seen),
                unknown_outcome=len(packs)-counts["verified"]-counts["failed"],
                bytes=sum(p["estimated_tokens"] for p in packs.values()),
                measured_tokens=sum(usage) if usage else None, missing_usage=len(packs)-len(usage),
                observations=reuse)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("receipts", type=Path)
    result = summarize(pack_records(Path(__file__).resolve().parents[1]), json.loads(p.parse_args().receipts.read_text(encoding="utf-8")))
    result.pop("observations")
    print(json.dumps(result, indent=2))


def assess_reuse(candidates, observations, current):
    """Eligible for human review only. One result cannot count twice."""
    eligible = {i["id"]: i for i in candidates["promotion_candidates"] if i["structured"]}
    report = {"review": [], "paused": [i["id"] for i in candidates["revision_candidates"]], "insufficient": []}
    for ident in sorted(eligible):
        records = [r for r in observations if r["memory_id"] == ident and r["session"]
                   and current.get(ident) == r["source_revision"]]
        if any(not r["success"] for r in records):
            report["paused"].append(ident)
        elif any(a["agent"] != b["agent"] and a["session"] != b["session"]
                 and a["result_hash"] != b["result_hash"] for a in records for b in records):
            report["review"].append(ident)
        else:
            report["insufficient"].append(ident)
    return report


def skill_review(root, mcp, project, receipts):
    from contextlib import closing
    from memory_episodes import vault_lock
    from memory_feedback import skill_candidates
    with vault_lock(root):
        candidates = skill_candidates(root, mcp, project=project)
        outcomes = summarize(pack_records(root), receipts)
        with closing(mcp.connect_db()) as db:
            current = dict(db.execute("""SELECT id,file_hash FROM memories m JOIN files f ON m.path=f.path
                WHERE m.status='active' AND (m.project=? OR m.scope='global')""", (project,)))
        return assess_reuse(candidates, outcomes["observations"], current)
