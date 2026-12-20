"""Regression tests for scope review and evidence-preserving task recall."""
import json
import os
import unittest
from unittest.mock import patch

import test_upgrade_v1 as fixtures


class Recall(unittest.TestCase):
    rule = fixtures.Upgrade.rule

    def setUp(self):
        fixtures.Upgrade.setUp(self)
        env = patch.dict(os.environ, AMH_V11="all", AMH_DELIVERY="{}", AMH_RECEIPT_CAPABLE="")
        env.start()
        self.addCleanup(env.stop)
        self.args.update(agent="codex", task="冰川测量", mode=None, explain=True)

    def pack(self, **kw):
        return self.m.context_pack(dict(self.args, **kw))

    def private_rule(self, **kw):
        attrs = dict(scope="global", project="", sensitivity="local-private",
                     title="冰川测量：采样工作流", authority_level="inferred",
                     source_trust="user-provided")
        self.rule("冰川测量 private condition", "private", "wiki/project-rules", **(attrs | kw))

    def test_unbound_inferred_is_review_only_for_both_clients_and_sections(self):
        self.private_rule()
        self.rule("verified", "required")
        self.rule("冰川测量", "target", type="decision")
        for agent, mode in (("codex", None), ("antigravity", "auto_recall")):
            for include in (True, False):
                pack = self.pack(agent=agent, mode=mode, include_demoted=include, strict_read=True)
                self.assertEqual(1, pack["invalid_scope_count"])
                self.assertNotIn("SCOPE_REVIEW", pack["content"])
                self.assertFalse(pack["rules_incomplete"])
                self.assertNotIn("private condition", json.dumps(pack, ensure_ascii=False))
                self.assertNotIn("采样工作流", pack["content"])
                self.assertEqual(["required", "target"], pack["source_ids"])
                self.assertNotIn("private", {i["id"] for i in pack["items"]})
        unrelated = self.pack(task="astronomy")
        self.assertEqual(1, unrelated["invalid_scope_count"])
        self.assertNotIn("SCOPE_REVIEW", unrelated["content"])
        self.assertEqual(["required"], unrelated["source_ids"])

    def test_history_and_inferred_scope_cannot_hide_mandatory_rule(self):
        self.private_rule()
        self.rule("necessary", "required")
        with patch.dict(os.environ, AMH_V11="off"):
            for _ in range(10):
                self.pack(record_log=True)
        pack = self.pack(record_log=True)
        self.assertEqual(["required"], pack["source_ids"])
        log = json.loads((self.root / "logs/packs.ndjson").read_text().splitlines()[-1])
        self.assertEqual(1, log["invalid_scope_count"])
        self.assertNotIn("private", log["source_hashes"])
        self.assertNotIn("private", log["pack_reference_ids"])
        for attrs in (dict(authority_level="hard_rule"), dict(authority_level="project_rule"),
                      dict(type="rule"), dict(type="hard_rule"), dict(project="demo", scope="project"),
                      dict(authority_level="trusted_source")):
            with self.subTest(attrs=attrs):
                self.private_rule(**attrs)
                failed = self.pack(task="unrelated", mode="auto_recall")
                self.assertEqual(["rule_unavailable"], failed["rules_incomplete_reasons"])
                self.assertEqual("reload_required", failed["action"])
                self.assertFalse(failed["delivery"]["seen"])
                self.assertFalse(failed["source_ids"])

    def test_bound_private_only_blocks_its_own_project(self):
        self.private_rule(project="demo", scope="project")
        self.assertTrue(self.pack()["rules_incomplete"])
        self.assertFalse(self.pack(project="other")["rules_incomplete"])
        self.private_rule(sensitivity="project-public", authority_level="hard_rule")
        self.assertIn("private condition", self.pack(task="unrelated")["content"])

    def test_refused_or_unreadable_mandatory_rule_fails_closed_until_repaired(self):
        path = self.rule("required", "law", valid_until="broken")
        for _ in range(2):
            pack = self.pack(record_log=True)
            self.assertEqual(["rule_unavailable"], pack["rules_incomplete_reasons"])
            self.assertEqual("reload_required", pack["action"])
            self.assertFalse(self.pack(project="other", record_log=True)["rules_incomplete"])
        self.rule("required", "law")
        self.assertIn("required", self.pack(record_log=True)["content"])
        path.write_bytes(b"\xff")
        self.assertEqual(["rule_unavailable"], self.pack(record_log=True)["rules_incomplete_reasons"])
        path.unlink()
        self.assertFalse(self.pack(record_log=True)["rules_incomplete"])

    def test_explicit_t0_long_preference_uses_full_rule_text_once(self):
        self.rule("冰川测量 " + "x" * 710 + " only upstream", "pref", type="preference",
                  trust_tier=self.m.security.T0)
        pack = self.pack(mode="auto_recall", budget_tokens=3000)
        self.assertEqual(1, pack["content"].count("only upstream"))
        self.assertNotIn("only upstream", pack["content"].split("<recalled-reference-data")[-1])
        self.assertIn("rule_budget", self.pack(budget_tokens=500)["rules_incomplete_reasons"])

    def test_preference_is_optional_when_actual_rule_exactly_fits(self):
        self.rule("mandatory", "law")
        size = self.pack(budget_tokens=1800)["content_bytes"]
        self.rule("冰川测量 " * 30, "optional", type="preference")
        result = self.pack(budget_tokens=size)
        self.assertFalse(result["rules_incomplete"])
        self.assertEqual(["law"], result["source_ids"])
        self.assertEqual("reload_required", self.pack(budget_tokens=size - 1)["action"])

    def test_chinese_and_mixed_prompt_uses_visible_headers_only(self):
        self.rule("确切结论", "visible", title="冰川测量指南", type="knowledge_node")
        self.rule("其他", "trigger", title="条件", type="decision", applies_when="alpine")
        self.rule("冰川测量", "locked", title="冰川测量", type="decision", sensitivity="confidential")
        self.rule("禁止", "retired", title="冰川测量", type="decision", status="recalled")
        self.rule("不相关", "foreign", "projects/other", title="冰川测量", type="decision", project="other")
        self.rule("unpublished", "draft", title="冰川测量", type="decision", status="proposed")
        self.rule("不可见", "hidden", title="冰川测量", type="decision", agent_visibility={"codex": False})
        self.rule("无关", "general", title="项目工作", type="decision")
        task = "请把alpine冰川测量的资料整理好"
        for logged in (True, False):
            p = self.pack(task=task, record_log=logged)
            self.assertEqual(["locked", "trigger", "visible"], p["source_ids"])
            self.assertIn("确切结论", p["content"])
            self.assertNotIn("不可见", p["content"])
            self.assertEqual("reference", p["items"][-1]["access"])

    def test_invalid_scope_unrelated_to_path_topic_or_sensitivity(self):
        self.rule("冰川测量 hidden", "invalid", "wiki/decisions", authority_level="inferred",
                  project="", scope="global", topic_key="other", sensitivity="public", pack_pin=True)
        pack = self.pack()
        self.assertEqual(1, pack["invalid_scope_count"])
        self.assertFalse(pack["rules_incomplete"])
        self.assertEqual([], pack["source_ids"])
        self.assertNotIn("hidden", pack["content"])

    def test_complete_boundary_and_budget_fallback(self):
        detail = "a" * 580 + " except north"
        self.rule(detail, "note", "wiki/nodes", type="knowledge_node", title="冰川测量",
                  applies_when="glacier", applicability="sampling", verification_kind="verified")
        result = self.pack()
        self.assertEqual(1, result["content"].count("except north"))
        self.assertEqual("summary", result["items"][0]["render_kind"])
        short = self.pack(budget_tokens=650)
        self.assertEqual("compact", short["items"][0]["render_kind"])
        for field in ("glacier", "sampling", "verified"):
            self.assertIn(field, short["content"])
        self.assertNotIn("aaaa", short["content"])
        self.assertEqual(result["items"][0]["source_revision"], short["items"][0]["source_revision"])

    def test_incomplete_or_unsafe_detail_stays_a_pointer(self):
        for body in ("a" * 601, "界" * 201, "a" * 710 + " except north"):
            self.rule(body, "note", "wiki/nodes", type="knowledge_node", title="冰川测量")
            p = self.pack()
            self.assertEqual("compact", p["items"][0]["render_kind"])
            self.assertNotIn("aaaa", p["content"])

    def test_long_task_is_not_echoed_in_focused_markdown(self):
        task = "冰川测量 " * 55
        self.rule("brief", "sample", type="decision", title="冰川测量")
        p = self.pack(task=task)
        self.assertEqual(task, p["task"])
        self.assertIn("Task: (see request)", p["content"])
        self.assertIn("brief", p["content"])
        with patch.dict(os.environ, AMH_V11="off"):
            self.assertIn(task, self.pack(task=task)["content"])

    def test_hook_reserves_space_for_answers_not_just_pointers(self):
        for n in range(4):
            self.rule("n" * 710, str(n), "wiki/nodes", type="decision", title="冰川测量")
        self.rule("ready", "brief", type="decision", title="冰川测量")
        p = self.pack(mode="auto_recall")
        self.assertEqual(2, sum(x["render_kind"] == "compact" for x in p["items"]))
        self.assertIn("ready", p["content"])
        self.assertEqual(5, len(self.pack()["items"]))
        self.assertEqual(5, len(self.pack(mode="auto_recall", task="冰川测量 来源")["items"]))

    def test_trusted_clipped_preference_never_becomes_rule(self):
        self.rule("冰川测量 " + "x" * 710, "pref", type="preference")
        self.rule("required", "law")
        p = self.pack(mode="auto_recall")
        self.assertFalse(p["rules_incomplete"])
        self.assertIn("required", p["content"])
        self.assertNotIn("xxxx", p["content"])
        self.assertEqual(["law"], p["source_ids"])

    def test_native_ranking_enforces_validity(self):
        self.rule("样地", "partial", type="decision", title="冰川")
        self.rule("样地", "expired", type="decision", title="冰川测量", valid_until="2021-01-01")
        self.assertEqual(["partial"], self.pack(task="关注冰川测量的样地")["source_ids"])

    def test_t0_preference_appears_only_once(self):
        self.rule("冰川测量 唯一条件", "pref", type="preference")
        pack = self.pack(mode="auto_recall")
        self.assertEqual(1, pack["content"].count("唯一条件"))
        self.assertNotIn("唯一条件", pack["content"].split("<recalled-reference-data")[-1])
