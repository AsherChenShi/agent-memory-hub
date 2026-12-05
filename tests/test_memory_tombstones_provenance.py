import argparse
from contextlib import closing
import json
import shutil
import unittest
from unittest.mock import patch

import test_memory_dream as fixture
import test_memory_foundation as foundation

import memory_dream as dream
import memory_episodes as episodes
import memory_evolve as evolve
import memory_native_task as native
from memory_provenance import RootProvenance, resolve_root_provenance
from memory_review import active_pool, rank_candidates
from memory_tombstones import LEDGER, TombstoneBlocked, active_tombstones
from memory_trace import append_pack


class TombstoneProvenanceTests(unittest.TestCase):
    memory = foundation.FoundationTests.memory
    item = fixture.DreamTests.item
    prepared = fixture.DreamTests.prepared
    plan = fixture.DreamTests.plan
    proposal = fixture.DreamTests.proposal

    def setUp(self):
        fixture.DreamTests.setUp(self)
        self.output = []
        self.cli._print = self.output.append

    def propose(self, **changes):
        return self.m.propose_write({
            "title": "Current test command", "body": "Use python unittest for this project.",
            "type": "procedural", "topic_key": "testing/command", "project": "ours",
            "evidence_refs": ["src_1"], **changes,
        })["proposal_id"]

    def reject(self, ident):
        self.assertEqual(0, self.cli.proposals_reject(argparse.Namespace(id=ident, reason="Outdated.")))

    def recall(self, ident):
        self.assertEqual(0, self.cli.memory_recall(argparse.Namespace(id=ident, reason="Outdated.", json=True)))

    def approve(self, ident, *, override=False):
        return self.cli.proposals_approve(argparse.Namespace(id=ident, target=None, by="test",
                                                            override_tombstone=override))

    def test_reject_blocks_identical_body_and_old_evidence_after_cleanup(self):
        ident = self.propose()
        self.reject(ident)
        record = json.loads((self.root / LEDGER).read_text())
        self.assertEqual((ident, "rejected", ["src_1"]),
                         (record["memory_id"], record["action"], record["excluded_evidence_refs"]))
        (self.root / f"inbox/rejected/{ident}.md").unlink()
        for changes in (
            dict(body="Use python  unittest\nfor this project.", title="Another title", topic_key="testing/other",
                 evidence_refs=["src_2"]),
            dict(body="Use the unittest runner.", evidence_refs=["./sources/web/src_1.md"]),
            dict(body="Use the unittest runner.", evidence_refs=[]),
        ):
            with self.subTest(changes=changes), self.assertRaises(TombstoneBlocked) as blocked:
                self.propose(**changes)
            self.assertEqual(ident, blocked.exception.details["tombstoned_id"])
        self.assertTrue(self.propose(body="Use the unittest runner.", evidence_refs=["src_1", "src_2"]))
        self.assertTrue(self.propose(override_tombstone=True))
        self.assertTrue(self.propose(project="other"))

    def test_mcp_returns_structured_error_and_requires_a_boolean_override(self):
        ident = self.propose()
        self.reject(ident)
        args = {"title": "Current test command", "type": "procedural", "body": "Reworded claim.", "project": "ours"}
        request = {"id": 1, "method": "tools/call", "params": {"name": "memory.propose_write", "arguments": args}}
        data = self.m.handle_mcp(request)["error"]["data"]
        self.assertEqual(("TOMBSTONE_BLOCKED", ident, "rejected", "Outdated."),
                         (data["code"], data["tombstoned_id"], data["action"], data["reason"]))
        self.assertIn("override_tombstone", data["hint"])
        with self.assertRaisesRegex(ValueError, "must be a boolean"):
            self.propose(override_tombstone="false")

    def test_rejection_excludes_ancestor_roots_and_other_rejected_evidence(self):
        ancestor = self.memory("prop_ancestor", "ours", "project", evidence_refs=["src_1"])
        first = self.propose(evidence_refs=["prop_ancestor"])
        self.reject(first)
        ancestor.unlink()
        (self.root / f"inbox/rejected/{first}.md").unlink()
        second = self.propose(body="Second rejected claim.", evidence_refs=["src_2"])
        self.reject(second)
        with self.assertRaises(TombstoneBlocked):
            self.propose(body="Combined old evidence.", evidence_refs=["src_1", "src_2"])
        self.assertTrue(self.propose(body="Independent evidence.", evidence_refs=["src_1", "src_3"]))

    def test_recall_blocks_older_dream_plan_and_pending_proposal(self):
        change = dict(self.item(), topic_key="testing/command")
        original = self.propose(evidence_refs=["s1:e1"])
        self.assertEqual(0, self.approve(original))
        stale_run = self.plan(change)
        _, pending = self.proposal(change)
        self.recall(original)
        with self.assertRaisesRegex(TombstoneBlocked, original):
            dream.propose(self.root, self.m, stale_run, [1], True)
        self.assertEqual(1, self.approve(pending))
        self.assertEqual("TOMBSTONE_BLOCKED", self.output[-1]["error"])
        fresh = self.prepared()
        _, status, snapshot = dream.read_run(self.root, fresh)
        self.assertNotIn(original, snapshot["memories"])
        self.assertEqual({"s1:e1": [original]}, status["excluded_events"])
        self.assertNotIn("tombstones", snapshot)
        with self.assertRaisesRegex(TombstoneBlocked, original):
            dream.analyze(self.root, fresh, {"changes": [change]}, mcp=self.m)
        reopened = dream.propose(self.root, self.m, stale_run, [1], True, override_tombstone=True)["proposals"]["1"]
        self.assertNotEqual(reopened, original)
        self.assertEqual(1, self.approve(reopened))
        self.assertEqual(0, self.approve(reopened, override=True))

    def test_native_submit_rechecks_recall_under_lock(self):
        shutil.copy2(foundation.ROOT / "policies/inference.yaml", self.root / "policies/inference.yaml")
        policy = self.m.load_policy()
        policy["agents"]["codex"]["cloud_processing"] = True
        self.m.load_policy = lambda: policy
        original = self.propose(evidence_refs=["s1:e1"])
        self.assertEqual(0, self.approve(original))
        job = native.next_job(self.root, self.m)
        self.recall(original)
        with self.assertRaises(TombstoneBlocked):
            native.submit(self.root, self.m, job["run_id"], job["input_hash"], {"changes": [self.item()]})
        directory, status, _ = dream.read_run(self.root, job["run_id"])
        self.assertEqual("prepared", status["state"])
        self.assertFalse((directory / "plan.json").exists())

    def test_legacy_artifacts_and_active_superseding_successor(self):
        rejected = self.propose()
        self.reject(rejected)
        (self.root / LEDGER).unlink()
        with self.assertRaises(TombstoneBlocked):
            self.propose()
        old = self.memory("prop_legacy", "ours", "project", status="recalled", superseded_by="prop_current",
                          topic_key="testing/command", evidence_refs=["src_2"])
        self.memory("prop_current", "ours", "project")
        self.assertEqual([rejected], [record["memory_id"] for record in active_tombstones(
            self.root, self.m.split_frontmatter)])
        self.assertTrue(self.propose(body="Updated claim", evidence_refs=["src_2"]))
        old.write_text(old.read_text().replace("prop_current", "prop_missing"))
        with self.assertRaisesRegex(TombstoneBlocked, "prop_legacy"):
            self.propose(body="Updated claim", evidence_refs=["src_2"])

    def test_rejection_rollback_restores_ledger_and_proposal(self):
        ident = self.propose()
        with patch.object(self.m, "_refresh_index", side_effect=[OSError("fixture index failure"), {}]):
            status = self.cli.proposals_reject(argparse.Namespace(id=ident, reason="Outdated."))
        self.assertEqual(1, status)
        self.assertTrue((self.root / f"inbox/proposals/{ident}.md").exists())
        self.assertFalse((self.root / LEDGER).exists())
        self.assertFalse((self.root / f"inbox/rejected/{ident}.md").exists())

    def test_echo_blocks_context_packs_and_linked_tool_results_as_evidence(self):
        template = json.loads(self.source.read_text())
        records = [
            ("injected", "user_message", "<agent-memory-auto-recall>internal notes</agent-memory-auto-recall>", {}),
            ("pack", "assistant_message", "# Agent Memory Context Pack\n\nPreviously recalled notes", {}),
            ("call", "tool_call", '{"query":"testing"}', {"tool_call_id": "call1", "tool_name": "mcp__agent_memory__memory_search"}),
            ("result", "tool_result", '{"items":[]}', {"tool_call_id": "call1"}),
            ("explicit", "tool_result", '{"method":"memory.search","result":[]}', {"tool_call_id": "call1"}),
            ("manual", "user_message", "I used memory.search yesterday.", {}),
        ]
        rows = [dict(template, session_id="s2", event_id=ident, kind=kind, content=content, **meta)
                for ident, kind, content, meta in records]
        self.source.write_text(episodes.serialize_jsonl(rows))
        episodes.import_episode(self.root, self.source, "ours", "project-public")
        _, _, snapshot = dream.read_run(self.root, self.prepared())
        selected = {event["event_id"]: event for event in snapshot["events"]}
        for ident in ("injected", "pack", "call", "result", "explicit"):
            self.assertTrue(selected[ident]["is_recall_echo"])
            self.assertEqual("[Memory recall omitted]", selected[ident]["content"])
            for refs in ([f"s2:{ident}"], ["s1:e1", f"s2:{ident}"]):
                with self.subTest(refs=refs), self.assertRaisesRegex(ValueError, "RECALL_FEEDBACK_LOOP"):
                    dream.validate(snapshot, {"changes": [dict(self.item(), evidence_refs=refs)]})
        self.assertNotIn("is_recall_echo", selected["manual"])
        self.assertEqual(set(), resolve_root_provenance(
            self.root, {"project": "ours", "evidence_refs": ["s2:result"]}, mcp=self.m))

    def test_consolidation_preserves_evidence_and_counts_one_independent_root(self):
        self.memory("prop_a", "ours", "project", evidence_refs=["src_1"])
        self.memory("prop_b", "ours", "project", evidence_refs=["prop_a", "./sources/web/src_1.md"])
        change = self.item("merge", ["prop_a", "prop_b"])
        change["title"] = "Canonical test command"
        _, ident = self.proposal(change)
        self.assertEqual(0, self.approve(ident))
        path = self.root / self.output[-1]["to"]
        metadata, _ = self.m.split_frontmatter(path.read_text())
        self.assertEqual(["prop_a", "prop_b"], metadata["derived_from"])
        self.assertEqual({"src_1", "prop_a", "./sources/web/src_1.md", "s1:e1"}, set(metadata["evidence_refs"]))
        self.assertEqual({"src_1"}, resolve_root_provenance(self.root, ["prop_a", "prop_b", "src_1"]))
        self.assertEqual({"src_1", "s1:e1"}, resolve_root_provenance(self.root, metadata, mcp=self.m))
        self.assertEqual([], active_tombstones(self.root, self.m.split_frontmatter))
        with closing(self.m.connect_db()) as conn:
            pool = list(active_pool(conn, self.m, "ours", "codex"))
            matches = rank_candidates(conn, self.m, pool, [change["title"]],
                                      provenance=RootProvenance(self.root, self.m.split_frontmatter))
        self.assertEqual(2, matches[0]["distinct_root_evidence_count"])

    def test_superseding_on_the_same_source_preserves_one_root(self):
        previous = self.memory("prop_old", "ours", "project", evidence_refs=["src_1"],
                               topic_key="testing/command")
        change = {"operation": "supersede", "targets": {
            "prop_old": {"path": previous.relative_to(self.root).as_posix(),
                         "hash": episodes.digest(previous.read_bytes())},
        }}
        self.m.refresh_index()
        ident = self.m.propose_write({
            "title": "Updated test command", "body": "Run the interpreter from the repo.",
            "type": "procedural", "topic_key": "testing/command", "project": "ours",
            "evidence_refs": ["prop_old", "sources/web/src_1.md"],
        }, reviewed_change={"change_plan": json.dumps(change)})["proposal_id"]
        self.assertEqual(0, self.approve(ident))
        self.assertEqual({"src_1"}, resolve_root_provenance(self.root, [ident], mcp=self.m))
        self.assertEqual([], active_tombstones(self.root, self.m.split_frontmatter))

    def test_renewal_rejects_self_lineage_and_recall_count_alone(self):
        note = self.memory("prop_echo", "ours", "project", evidence_refs=["prop_echo"],
                           derived_from=["prop_echo"], last_validated_at="2020-01-01")
        self.memory("prop_supported", "ours", "project", evidence_refs=["src_1"], last_validated_at="2020-01-01")
        for suffix in ("a", "b", "c"):
            append_pack(self.root, {"pack_id": suffix, "source_ids": ["prop_echo", "prop_supported"]})
        preview = evolve.renew(self.root, self.m, min_helpful=0)
        self.assertEqual([("prop_supported", 1)], [(item["id"], item["distinct_root_evidence_count"])
                                                for item in preview["eligible"]])
        applied = evolve.renew(self.root, self.m, min_helpful=0, apply=True)
        self.assertEqual(["wiki/nodes/prop_supported.md"], applied["updated_paths"])
        self.assertIn("2020-01-01", note.read_text())
