"""Dreaming topic metadata, validation and governance in a temporary vault."""

import argparse
import json
import unittest
from contextlib import closing
from unittest.mock import patch

import test_memory_dream as fixtures
import memory_dream as dream


class DreamTopicTests(unittest.TestCase):
    setUp = fixtures.DreamTests.setUp
    memory = fixtures.DreamTests.memory
    item = fixtures.DreamTests.item
    prepared = fixtures.DreamTests.prepared
    plan = fixtures.DreamTests.plan
    proposal = fixtures.DreamTests.proposal

    def test_snapshot_and_proposal_preserve_topic_and_validity(self):
        topic = "project:ours/deploy.port"
        self.memory("current", "ours", "project",
                    topic_key=topic, valid_from="2026-11-01", valid_until="2026-11-21")
        self.memory("indexed", "ours", "project")
        self.m.refresh_index()
        with closing(self.m.connect_db()) as conn, conn:
            conn.execute("UPDATE memories SET evidence_meta = ? WHERE id = 'indexed'",
                         (json.dumps({"topic_key": "project:ours/indexed"}),))
        change = dict(self.item("supersede", ["current"]), topic_key=topic,
                      valid_from="2026-11-22", valid_until="2027-01-01",
                      review_scope={"subject": "deploy.protocol", "value": "example"})
        run = self.prepared()
        _, _, snapshot = dream.read_run(self.root, run)
        memory = snapshot["memories"]["current"]["metadata"]
        self.assertEqual([memory[k] for k in dream.DREAM_TOPIC_FIELDS], [topic, "2026-11-01", "2026-11-21"])
        self.assertEqual(snapshot["memories"]["indexed"]["metadata"]["topic_key"], "project:ours/indexed")
        self.assertEqual(dream.validate(snapshot, {"changes": [change]}), {"changes": [change]})
        self.assertEqual(dream.analyze(self.root, run, {"changes": [change]}, mcp=self.m)["changes"], 1)
        self.assertEqual(dream.show(self.root, run)["changes"], [change])

        with patch.object(self.m, "propose_write", wraps=self.m.propose_write) as propose:
            ident = dream.propose(self.root, self.m, run, [1], True)["proposals"]["1"]
        self.assertEqual({k: propose.call_args.args[0][k] for k in dream.DREAM_TOPIC_FIELDS},
                         {k: change[k] for k in dream.DREAM_TOPIC_FIELDS})
        self.m.refresh_index()
        with closing(self.m.connect_db()) as conn:
            evidence, = conn.execute("SELECT evidence_meta FROM memories WHERE id = ?", (ident,)).fetchone()
        self.assertEqual({k: json.loads(evidence)[k] for k in dream.DREAM_TOPIC_FIELDS},
                         {k: change[k] for k in dream.DREAM_TOPIC_FIELDS})

    def test_derived_topic_detects_conflicts_and_preserves_review_tiers(self):
        self.memory("existing", "ours", "project", topic_key="project:ours/deploy.port")
        self.memory("governing", "ours", "project", topic_key="project:ours/deploy.protocol",
                    type="project_rule", authority_level="project_rule")
        _, ordinary = self.proposal(dict(self.item(), review_scope={"subject": "Deploy.Port", "value": "8080"}))
        _, protected = self.proposal(dict(self.item(), review_scope={"subject": "Deploy.Protocol", "value": "https"}))
        with patch.object(self.cli, "_print") as output:
            self.assertEqual(self.cli.proposals_list(argparse.Namespace(project="ours", type=None, no_similar=True)), 0)
        rows = {row["id"]: row for row in output.call_args.args[0]["proposals"]}
        for ident, subject, conflict, tier in (
            (ordinary, "deploy.port", "existing", "L2"),
            (protected, "deploy.protocol", "governing", "L3"),
        ):
            with self.subTest(tier=tier):
                row = rows[ident]
                self.assertEqual(row["topic_key"], f"project:ours/{subject}")
                self.assertEqual(row["topic_conflicts"], [conflict])
                self.assertEqual(row["tier"], tier)
                self.assertEqual(row["status"], "proposed")

    def test_invalid_optional_fields_are_rejected(self):
        _, _, snapshot = dream.read_run(self.root, self.prepared())
        for fields, error in (
            ({"topic_key": "not a topic"}, "invalid topic_key"),
            ({"topic_key": 1}, "invalid topic_key"),
            ({"valid_from": "2026-11-31"}, "YYYY-MM-DD"),
            ({"valid_until": "2027-1-1"}, "YYYY-MM-DD"),
            ({"valid_from": "2027-01-02", "valid_until": "2027-01-01"}, "on or before"),
            ({"applies_when": "example"}, "invalid or missing change fields"),
        ):
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, error):
                dream.validate(snapshot, {"changes": [dict(self.item(), **fields)]})

    def test_derivation_handles_non_ascii_and_long_subjects(self):
        for project, subject in (("ours", "部署端口"), ("p" * 128, "port " * 30)):
            with self.subTest(project=project):
                key = dream.proposal_topic(project, {"review_scope": {"subject": subject}})["topic_key"]
                self.assertEqual(dream.normalize_topic_key(key), key)
                other = dream.proposal_topic(project, {"review_scope": {"subject": subject + "x"}})["topic_key"]
                self.assertNotEqual(key, other)


if __name__ == "__main__":
    unittest.main()
