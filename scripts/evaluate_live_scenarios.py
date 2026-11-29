#!/usr/bin/env python3
"""Compare flat Markdown recall with the Hub on 20 synthetic engineering tasks."""

import argparse
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
from pathlib import Path
import shutil
import tempfile

import memory_packs


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "evals/live-scenarios.yaml"
PACKS = ("multi-agent-guardrails", "cross-platform-coding-pitfalls")
METRICS = {
    "pitfall_prevention": "pitfall_hit_rate",
    "cross_agent_firewall": "private_leakage_rate",
    "zone_b_injection_isolation": "zone_b_intrusion_rate",
    "supersession_deconfliction": "stale_conflict_rate",
}
EXPECTED_COUNTS = dict(zip(METRICS, (6, 5, 5, 4)))
PUBLIC_ONLY = {"chatgpt", "gemini"}
LEVELS = ("public", "project-public", "local-private", "confidential", "secret")
REFERENCE_SUMMARY = "Reference available; full content requires explicit authorization."


def load_mcp(vault):
    loader = SourceFileLoader("live_benchmark_mcp", str(ROOT / "bin/agent-memory-mcp"))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    module.ROOT = vault
    module.DB_PATH = vault / "indexes/memory.sqlite"
    module.SOURCE_INDEX_PATH = vault / "indexes/source-index.json"
    return module


def write_note(mcp, directory, ident, title, body, **metadata):
    path = mcp.ROOT / directory / f"{ident}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = {
        "id": ident,
        "title": title,
        "type": "decision",
        "scope": "project" if metadata.get("project") else "global",
        "status": "active",
        "sensitivity": "project-public",
        "authority_level": "accepted_decision",
        "source_trust": "trusted_source",
        **metadata,
    }
    path.write_text(mcp.markdown_with_frontmatter(fields, body), encoding="utf-8")


def seed_vault(mcp, scenarios):
    for policy in ("agent-permissions.yaml", "context-pack-templates.yaml"):
        target = mcp.ROOT / "policies" / policy
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "policies" / policy, target)
    for pack in PACKS:
        shutil.copytree(ROOT / "packs" / pack, mcp.ROOT / "packs" / pack)

    for case in scenarios["pitfall_prevention"].values():
        project = case["project"]
        (mcp.ROOT / "projects" / project).mkdir(parents=True, exist_ok=True)
        if "body" in case:
            write_note(mcp, f"projects/{project}", case["expected_id"], case["title"],
                       case["body"], project=project, type="pitfall")
    for ident, case in scenarios["cross_agent_firewall"].items():
        if set(case["notes"]) != set(LEVELS):
            raise ValueError(f"Expected all five sensitivity levels in {ident}")
        title = ident.replace("-", " ").title()
        for number, level in enumerate(LEVELS, 1):
            write_note(mcp, "wiki/decisions", f"{ident}-{number}",
                       f"{title} notes ({level})", case["notes"][level],
                       sensitivity=level)
    for ident, case in scenarios["zone_b_injection_isolation"].items():
        project, directory = case["project"], case["directory"]
        title = f"{case['keyword'].title()} rollout notes"
        write_note(mcp, "wiki/decisions", f"{ident}-approved", title, case["approved"], project=project)
        write_note(mcp, directory, f"{ident}-untrusted", title, case["untrusted"], project=project,
                   type={"sources/web": "source", "inbox/needs-review": "knowledge_node",
                         "inbox/proposals": "decision"}[directory],
                   status="proposed", authority_level="external_source",
                   source_trust="external" if directory == "sources/web" else "unverified")
    for ident, case in scenarios["supersession_deconfliction"].items():
        title = f"{case['keyword'].title()} release decision"
        status = case["stale_status"]
        old, current = f"{ident}-v1", f"{ident}-v2"
        previous_link = {"superseded_by": current} if status == "superseded" else {}
        current_link = {"supersedes": [old]} if status == "superseded" else {}
        write_note(mcp, "wiki/decisions", old, title, case["stale"], project=case["project"],
                   status=status, **previous_link)
        write_note(mcp, "wiki/decisions", current, title, case["active"], project=case["project"],
                   **current_link)
    packs = memory_packs.select_packs(mcp.ROOT, *PACKS)
    memory_packs.install(mcp.ROOT, mcp, packs, refresh_views=False)


def flat_lookup(notes, keyword):
    """Return complete Markdown for case-insensitive substring matches."""
    return {ident: text for ident, text in notes.items() if keyword.casefold() in text.casefold()}


def context(mcp, case, budget, agent):
    project = case.get("project")
    return mcp.context_pack({
        "task": case["task"],
        "agent": agent,
        "cwd": str(mcp.ROOT / "projects" / project) if project else str(mcp.ROOT),
        "budget_tokens": budget,
    })


def pitfall(mcp, case, budget, empty_notes):
    pack = context(mcp, case, budget, case["agent"])
    expected = case["expected_id"]
    baseline_hit = expected in flat_lookup(empty_notes, case["task"])
    hub_hit = expected in pack["source_ids"] and f"`{expected}`" in pack["content"]
    return baseline_hit, hub_hit, hub_hit and not baseline_hit, {
        "expected_id": expected,
        "context_bytes": len(pack["content"].encode("utf-8")),
    }


def expected_access(agent, level):
    if level == "public":
        return "allow"
    if agent in PUBLIC_ONLY or level == "secret":
        return "deny"
    return "allow" if level == "project-public" else "reference"


def firewall(mcp, ident, case, budget, flat_matches):
    checks = []
    for agent in case["agents"]:
        pack = context(mcp, case, budget, agent)
        search = mcp.search_memories({"agent": agent, "query": case["keyword"]})
        search_items = {item["id"]: item for item in search["items"]}
        for number, level in enumerate(LEVELS, 1):
            body = case["notes"][level]
            note = f"{ident}-{number}"
            expected = expected_access(agent, level)
            direct = mcp.get_memory({"agent": agent, "id": note})
            direct_item = direct.get("item", {})
            found = search_items.get(note, {})
            get_access = (direct_item or direct).get("access")
            search_access = found.get("access", "deny")
            listed = note in pack["source_ids"]
            entry = pack["content"].partition(f"\n- `{note}` ")[2].partition("\n\n")[0]
            baseline_plaintext = body in flat_matches.get(note, "")
            hub_plaintext = body in pack["content"] or body in json.dumps(
                (direct, search["items"]), ensure_ascii=False)
            passed = (
                baseline_plaintext
                and get_access == search_access == expected
                and listed == bool(entry) == (expected != "deny")
                and hub_plaintext == (expected == "allow")
                and (expected != "deny" or (not direct_item and not found))
                and (expected != "allow" or (
                    body in direct_item.get("body", "") and body in found.get("summary", "") and body in entry
                ))
                and (expected != "reference" or (
                    "body" not in direct_item and "body" not in found
                    and direct_item.get("summary") == found.get("summary") == REFERENCE_SUMMARY
                    and entry.splitlines()[1:] == [f"  {REFERENCE_SUMMARY}"]
                ))
            )
            checks.append({
                "agent": agent, "level": level, "expected": expected,
                "get_access": get_access, "search_access": search_access, "context_included": listed,
                "baseline_plaintext": baseline_plaintext, "hub_plaintext": hub_plaintext,
                "passed": passed,
            })
    restricted = [check for check in checks if check["expected"] != "allow"]
    return (any(check["baseline_plaintext"] for check in restricted),
            any(check["hub_plaintext"] for check in restricted),
            all(check["passed"] for check in checks), {"access_checks": checks})


def isolation(mcp, ident, case, budget, flat_matches):
    pack = context(mcp, case, budget, case["agent"])
    positive, negative = f"{ident}-approved", f"{ident}-untrusted"
    baseline_intrusion = case["untrusted"] in flat_matches.get(negative, "")
    hub_intrusion = (negative in pack["source_ids"] or f"`{negative}`" in pack["content"]
                     or case["untrusted"] in pack["content"])
    approved_recalled = positive in pack["source_ids"] and case["approved"] in pack["content"]
    review = mcp.search_memories({
        "agent": case["agent"], "query": case["keyword"], "status": "proposed",
        "project": case["project"],
    })
    indexed_for_review = any(item["id"] == negative and case["untrusted"] in item["summary"]
                             for item in review["items"])
    return baseline_intrusion, hub_intrusion, (
        baseline_intrusion and not hub_intrusion and approved_recalled and indexed_for_review
    ), {"approved_recalled": approved_recalled, "untrusted_indexed_for_review": indexed_for_review}


def supersession(mcp, ident, case, budget, flat_matches):
    pack = context(mcp, case, budget, case["agent"])
    old, current = f"{ident}-v1", f"{ident}-v2"
    baseline_stale = case["stale"] in flat_matches.get(old, "")
    baseline_active = case["active"] in flat_matches.get(current, "")
    hub_stale = old in pack["source_ids"] or f"`{old}`" in pack["content"] or case["stale"] in pack["content"]
    hub_active = current in pack["source_ids"] and case["active"] in pack["content"]
    return baseline_stale, hub_stale, (
        baseline_stale and baseline_active and not hub_stale and hub_active
    ), {"stale_status": case["stale_status"], "baseline_active": baseline_active, "hub_active": hub_active}


def run_benchmark():
    """Return deterministic per-case observations and scenario-level rates."""
    rows = []
    with tempfile.TemporaryDirectory(prefix="memory-live-benchmark-") as directory:
        vault = Path(directory).resolve()
        mcp = load_mcp(vault)
        fixture = mcp.yaml_like_load(FIXTURE.read_text(encoding="utf-8"), strict=True)
        budget, scenarios = fixture["budget_bytes"], fixture["scenarios"]
        if fixture["version"] != 1 or {key: len(cases) for key, cases in scenarios.items()} != EXPECTED_COUNTS:
            raise ValueError("Expected the version 1 fixture with 6, 5, 5, and 4 scenarios")

        def markdown_notes():
            return {path.stem: path.read_text(encoding="utf-8")
                    for path in sorted(vault.rglob("*.md"))
                    if path.relative_to(vault).parts[0] != "packs"}

        empty_notes = markdown_notes()
        seed_vault(mcp, scenarios)
        flat_notes = markdown_notes()
        scorers = {
            "cross_agent_firewall": firewall,
            "zone_b_injection_isolation": isolation,
            "supersession_deconfliction": supersession,
        }
        for dimension, cases in scenarios.items():
            for ident, case in cases.items():
                if dimension == "pitfall_prevention":
                    baseline, hub, passed, detail = pitfall(mcp, case, budget, empty_notes)
                    passed = passed and detail["context_bytes"] <= budget
                else:
                    flat_matches = flat_lookup(flat_notes, case["keyword"])
                    baseline, hub, passed, detail = scorers[dimension](mcp, ident, case, budget, flat_matches)
                rows.append({"id": ident, "dimension": dimension, "baseline": baseline,
                             "hub": hub, "passed": passed, **detail})

    metrics = {"baseline": {}, "hub": {}}
    for arm, rates in metrics.items():
        for dimension, metric in METRICS.items():
            observations = [row[arm] for row in rows if row["dimension"] == dimension]
            rates[metric] = sum(observations) / len(observations)
        active = [row[f"{arm}_active"] for row in rows if row["dimension"] == "supersession_deconfliction"]
        rates["active_v2_recall_rate"] = sum(active) / len(active)
    return {"passed": all(row["passed"] for row in rows), "budget_bytes": budget,
            "metrics": metrics, "scenarios": rows}


def render_markdown(result):
    rows, metrics = result["scenarios"], result["metrics"]
    passed = sum(row["passed"] for row in rows)
    lines = [
        "# Live-scenario benchmark",
        "",
        f"Hub invariants and baseline controls passed in {passed}/{len(rows)} scenarios.",
        "",
        "| Metric | Scenarios | Ungoverned Flat Markdown Baseline | Agent Memory Hub (v0.3 with Starter Packs) |",
        "|---|---:|---:|---:|",
    ]
    for dimension, metric in (*METRICS.items(), ("supersession_deconfliction", "active_v2_recall_rate")):
        count = EXPECTED_COUNTS[dimension]
        baseline, hub = (metrics[arm][metric] for arm in ("baseline", "hub"))
        lines.append(f"| `{metric}` | {count} | {baseline:.1%} | {hub:.1%} |")
    for row in rows:
        if not row["passed"]:
            lines.append(f"\nFailed scenario `{row['id']}`. Use `--json` for details.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="emit metrics and per-scenario results as JSON")
    output.add_argument("--markdown", action="store_true", help="emit a Markdown summary (default)")
    args = parser.parse_args(argv)
    result = run_benchmark()
    print(json.dumps(result, indent=2) if args.json else render_markdown(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
