"""The reported delivery must agree with the final context, even at byte boundaries."""
import json
import os
import unittest
from unittest.mock import patch
import test_upgrade_v1 as fixtures


class RenderTests(unittest.TestCase):
    def setUp(self):
        fixtures.Upgrade.setUp(self)
        # Load the real policies, but measure only the fixture documents.
        files = self.m.iter_indexable_files
        self.m.iter_indexable_files = lambda: (
            p for p in files() if p.relative_to(self.root).parts[0] != "policies")
    rule = fixtures.Upgrade.rule

    @staticmethod
    def shortest_pack_size(pack):
        # An omitted item can be retried under a shorter heading.
        if "## Task Memory" in pack["content"]:
            return pack["estimated_tokens"]
        headings = ("Relevant Decisions", "Known Pitfalls", "Project Context")
        return pack["estimated_tokens"] - next(
            len(h) - min(map(len, headings)) for h in headings if "## "+h in pack["content"])

    def pack(self, budget, **overrides):
        opts = dict(self.args, explain=True, record_log=True, agent="codex", include_demoted=True,
                    budget_tokens=budget, task="architecture rationale")
        opts.update(overrides)
        result = self.m.context_pack(opts)
        self.assertLessEqual(len(result["content"].encode()), budget)
        self.assertEqual(result["estimated_tokens"], len(result["content"].encode()))
        self.assertEqual(sorted(i["id"] for i in result["items"]), result["source_ids"])
        for key in result["source_ids"]:
            self.assertIn(chr(96) + key + chr(96), result["content"])
        return result

    def external(self):
        self.rule("architecture rationale", "t3", "sources/web", type="source",
                  title="architecture rationale", sensitivity="public", trust_tier="T3_EXTERNAL_RAW")

    def test_external_first_small_budget(self):
        self.external()
        r = self.pack(700)
        self.assertNotIn("t3", r["source_ids"])
        self.assertEqual(1, r["filtered_summary"]["budget_omitted_count"])
        self.assertFalse(r["items"])
        self.assertNotIn("compact reference", r["content"])

    def test_external_after_rule_no_phantom_id(self):
        self.rule()
        self.external()
        for n in (905, 910, 915, 920, 925, 930, 935, 945, 1100):
            with self.subTest(n=n):
                r = self.pack(n)
                sent = "t3" in r["source_ids"]
                self.assertEqual(sent, "Reference Stub" in r["content"])
                self.assertEqual(int(not sent), r["filtered_summary"]["budget_omitted_count"])
                if sent:
                    raw = next(i for i in r["items"] if i["id"] == "t3")
                    self.assertEqual(("external_stub","L0"), (raw["render_kind"],raw["level"]))

    def test_missing_hard_rule_is_never_compacted_in_either_mode(self):
        body = "必须使用 pnpm，不要使用 npm。" * 60
        self.rule(body, authority_level="hard_rule", summary=body)
        for mode in (None, "auto_recall"):
            for n in (400, 1100):
                with self.subTest(mode=mode,n=n):
                    r = self.pack(n, mode=mode)
                    self.assertTrue(r["rules_incomplete"])
                    self.assertNotIn("tool", r["source_ids"])
                    self.assertNotIn("compact reference", r["content"])
                    self.assertEqual(1, r["filtered_summary"]["budget_omitted_count"])
            full = self.pack(6000, mode=mode)
            self.assertIn("必须使用 pnpm", full["content"])
            self.assertFalse(full["rules_incomplete"])

    def test_compact_boundary_replay_and_expansion(self):
        summary = "architecture rationale 中文说明 " * 16
        self.rule(summary, "design", "wiki/nodes", type="decision", title="architecture rationale",
                  authority_level="accepted_decision", summary=summary)
        for mode in (None,"auto_recall"):
            with self.subTest(mode=mode), patch.dict(os.environ, AMH_DELIVERY="{}"):
                full = self.pack(1800, mode=mode)
                self.assertIn("中文说明", full["content"])
                edge = full["estimated_tokens"]
                self.assertLess(edge, 1999)
                for n in (edge, edge+1):
                    self.assertIn("中文说明", self.pack(n, mode=mode)["content"])
                compact = self.pack(edge-1, mode=mode)
                self.assertIn("compact reference", compact["content"])
                self.assertEqual(1, compact["filtered_summary"]["budget_compacted_count"])
                self.assertEqual(0, compact["filtered_summary"]["budget_omitted_count"])
                i = compact["items"][0]
                self.assertEqual(("compact","L0"), (i["render_kind"], i["level"]))
                self.assertNotEqual(full["items"][0]["revision"], i["revision"])
                row = json.loads((self.root/"logs/packs.ndjson").read_text().splitlines()[-1])
                self.assertEqual("compact", row["delivery_items"][0]["render_kind"])
                limit = self.shortest_pack_size(compact)
                self.assertNotIn("design", self.pack(limit-1, mode=mode)["source_ids"])
                self.assertIn("design", self.pack(limit, mode=mode)["source_ids"])
                if mode:
                    os.environ["AMH_DELIVERY"] = json.dumps(compact["delivery"])
                    self.assertFalse(self.pack(edge-1, mode=mode)["items"])
                    self.assertIn("中文说明", self.pack(edge, mode=mode)["content"])

    def test_restricted_references_are_never_compacted(self):
        text = "architecture rationale " * 45
        self.rule(text, "private", "wiki/nodes", type="decision", title="architecture rationale",
                  sensitivity="confidential", summary=text)
        for mode in (None,"auto_recall"):
            r = self.pack(1600, mode=mode)
            self.assertEqual("reference", r["items"][0]["access"])
            self.assertEqual("reference", r["items"][0]["render_kind"])
            self.assertNotIn(text, r["content"])
            small = self.pack(self.shortest_pack_size(r)-1, mode=mode)
            self.assertNotIn("compact reference", small["content"])
            self.assertFalse(small["source_ids"])
