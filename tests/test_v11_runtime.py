"""Independent feature switches on an ephemeral vault using the product policies."""
import json
import os
import unittest
from unittest.mock import patch
import test_upgrade_v1 as fixtures


class P0(unittest.TestCase):
    rule = fixtures.Upgrade.rule

    def setUp(self):
        fixtures.Upgrade.setUp(self)
        env = patch.dict(os.environ, AMH_V11="all", AMH_DELIVERY="{}", AMH_RECEIPT_CAPABLE="")
        env.start()
        self.addCleanup(env.stop)
        self.args = dict(task="blueprint", agent="codex", project="demo", session_key="same",
                         retrieval="lexical", record_log=False, explain=True)

    def pack(self, **overrides):
        return self.m.context_pack(dict(self.args, **overrides))

    def test_clean_core_default_and_emergency_rollback(self):
        with patch.dict(os.environ):
            os.environ.pop("AMH_WORKSPACE_LOCK", None)
            os.environ.pop("AMH_V11", None)
            self.assertIs(self.m.v11.enabled(), True)
            for mode in ("", "on", "all", "binding", "1", "true"):
                with self.subTest(mode=mode), patch.dict(os.environ, AMH_V11=mode):
                    self.assertIs(self.m.v11.enabled(), True)
            for mode in ("off", "0", "false", "legacy"):
                with self.subTest(mode=mode), patch.dict(os.environ, AMH_V11=mode):
                    self.assertIs(self.m.v11.enabled(), False)
                    with patch.dict(os.environ, AMH_WORKSPACE_LOCK="locked"):
                        self.assertIs(self.m.v11.enabled(), True)
            with patch.dict(os.environ, AMH_V11="unknown", AMH_WORKSPACE_LOCK="locked"):
                with self.assertRaisesRegex(ValueError, "^unsupported AMH_V11 mode$"):
                    self.m.v11.enabled()

    def test_exposure_paired_repro_and_toggle_rollback(self):
        self.rule("blueprint original", "doc", type="decision")
        for _ in range(10):
            self.assertIn("doc", self.pack(record_log=True)["source_ids"])
        for agent in ("codex", "antigravity"):
            with patch.dict(os.environ, AMH_V11="off"):
                self.assertNotIn("doc", self.pack(agent=agent)["source_ids"])
            result = self.pack(agent=agent)
            self.assertIn("doc", result["source_ids"])
            self.assertEqual(1, result["filtered_summary"]["legacy_exposure_only_count"])
        original = result["items"][0]["source_revision"]
        self.rule("blueprint corrected", "doc", type="decision")
        result = self.pack(record_log=True, agent="antigravity")
        self.assertNotEqual(original, result["items"][0]["source_revision"])
        self.assertIn("corrected", result["content"])
        with patch.dict(os.environ, AMH_V11="off"):
            self.assertNotIn("doc", self.pack()["source_ids"])
            self.assertIn("doc", self.pack(include_demoted=True)["source_ids"])
        self.rule("blueprint corrected", "doc", type="decision", status="recalled")
        self.assertNotIn("doc", self.pack(include_demoted=True)["source_ids"])
        denied = self.m.get_memory(dict(id="doc", expected_revision=original, project="demo"))
        self.assertEqual("deny", denied["access"])
        self.assertNotIn("item", denied)

    def test_no_implicit_client_confirmation_and_no_tiny_header_phantoms(self):
        self.rule()
        for budget in (1, 6, 80, 160):
            with self.subTest(budget=budget):
                r = self.m.call_tool("memory.context_pack", dict(self.args, budget_tokens=budget,
                                      record_log=True, receipt_capable=True, injected_bytes=7))
                parts = [v["text"] for v in r["content"]]
                meta = json.loads(parts[-1])
                self.assertEqual("reload_required", meta["action"])
                self.assertTrue(meta["rules_incomplete"])
                expected = ["rule_budget"] if budget == 160 else ["rule_budget", "header_budget"]
                self.assertEqual(expected, meta["rules_incomplete_reasons"])
                self.assertNotIn("receipt_capable", meta)
                self.assertIsNone(meta["injected_bytes"])
                self.assertEqual(len(parts[-1].encode()), meta["metadata_bytes"])
                self.assertLessEqual(meta["content_bytes"], budget)
                self.assertEqual([], meta["source_ids"])
                self.assertEqual([], meta["items"])
                if budget >= 4:
                    self.assertTrue(parts[0].startswith(("STOP", "Required memory rules incomplete.")))
                else:
                    self.assertEqual("reload_required", json.loads(parts[0])["action"])
        entry = json.loads((self.root / "logs/packs.ndjson").read_text().splitlines()[-1])
        for key in ("engine_version", "entry_point", "content_bytes", "metadata_bytes",
                    "rules_incomplete_reasons", "action"):
            self.assertEqual(meta[key], entry[key])
        self.assertEqual({}, entry["source_hashes"])
        self.assertEqual([], entry["delivery_items"])

    def test_scope_failure_never_advances_delta_or_authorizes_partial_read(self):
        self.rule("primary", "one")
        self.rule("secondary " * 42, "two")
        self.rule("blueprint hidden", "doc", type="decision")
        failed = self.pack(mode="auto_recall", budget_tokens=1100)
        self.assertIn("rule_budget", failed["rules_incomplete_reasons"])
        self.assertEqual({}, failed["delivery"]["seen"])
        self.assertFalse(failed["source_ids"])
        self.assertNotIn("primary", failed["content"])
        self.assertNotIn("hidden", failed["content"])
        with patch.dict(os.environ, AMH_DELIVERY=json.dumps(failed["delivery"])):
            ok = self.pack(mode="auto_recall")
        self.assertFalse(ok["rules_incomplete"])
        self.assertEqual(["doc", "one", "two"], ok["source_ids"])
        with patch.dict(os.environ, AMH_DELIVERY=json.dumps(ok["delivery"])):
            self.assertFalse(self.pack(mode="auto_recall")["source_ids"])
            self.rule("updated", "two")
            changed = self.pack(mode="auto_recall")
            self.assertTrue(changed["reset_required"])
            self.assertIn("updated", changed["content"])

    def test_legacy_blind_exposures_cannot_hide_a_required_rule(self):
        self.rule("required private mandate", "locked", sensitivity="confidential")
        self.rule("blueprint ordinary", "doc", type="decision")
        with patch.dict(os.environ, AMH_V11="off"):
            for _ in range(10):
                self.assertIn("locked", self.pack(record_log=True)["source_ids"])
            self.assertNotIn("locked", self.pack()["source_ids"])
        r = self.pack()
        self.assertEqual("reload_required", r["action"])
        self.assertIn("rule_unavailable", r["rules_incomplete_reasons"])
        self.assertNotIn("ordinary", r["content"])
        self.assertEqual([], r["source_ids"])
        self.rule("blueprint ordinary reference", "locked", type="decision", sensitivity="confidential")
        self.assertNotIn("locked", self.pack()["source_ids"])

    def test_rule_count_limit(self):
        for i in range(101):
            self.rule("rule", "must" + str(i))
        r = self.pack(budget_tokens=12000)
        self.assertIn("rule_count", r["rules_incomplete_reasons"])
        self.assertEqual("reload_required", r["action"])
        self.assertEqual([], r["source_ids"])

    def test_long_rule_uses_complete_authored_text_and_exact_budget(self):
        text = "x" * 1500 + " except payments"
        self.rule(text, summary="partial")
        for mode in (None, "auto_recall"):
            pack = self.pack(mode=mode)
            self.assertEqual(1, pack["content"].count(text))
            size = pack["content_bytes"]
            self.assertIn(text, self.pack(mode=mode, budget_tokens=size)["content"])
            blocked = self.pack(mode=mode, budget_tokens=size-1)
            self.assertEqual(["rule_budget"], blocked["rules_incomplete_reasons"])
            self.assertEqual("reload_required", blocked["action"])
        self.rule(text, agent_visibility={"codex": False})
        self.assertEqual(["rule_unavailable"], self.pack()["rules_incomplete_reasons"])

    def test_unavailable_rule_remains_blocked(self):
        for body, sensitivity in (
                                  ("private mandate", "confidential"), ("", "project-public")):
            with self.subTest(sensitivity=sensitivity, size=len(body)):
                self.rule(body, sensitivity=sensitivity)
                r = self.pack(budget_tokens=6000)
                self.assertIn("rule_unavailable", r["rules_incomplete_reasons"])
                self.assertTrue(r["rules_incomplete"])
                self.assertFalse(r["items"])
                self.assertNotIn("private mandate", r["content"])

    def test_single_task_query_no_profile_dump(self):
        self.rule("blueprint target", "target", type="decision")
        self.rule("sqlite mcp decision vector", "noise", type="knowledge_node")
        self.rule("profile user preference", "profile", type="profile", scope="global",
                  folder="profile", project="")
        self.rule("mandatory", "must")
        with patch.dict(os.environ, AMH_V11="off"):
            self.assertIn("noise", self.pack()["source_ids"])
        with patch.dict(os.environ, AMH_V11="on"):
            self.assertNotIn("noise", self.pack()["source_ids"])
        with patch.object(self.m, "merged_candidates", wraps=self.m.merged_candidates) as find:
            r = self.pack()
        self.assertEqual(2, find.call_count)
        self.assertEqual(["must", "target"], r["source_ids"])
        self.assertEqual("brief", next(i for i in r["items"] if i["id"] == "target")["render_kind"])
        for task in ("", "!!!", "the a", "xylophone"):
            self.assertEqual(["must"], self.pack(task=task)["source_ids"])
        self.assertIn("profile", self.pack(task="profile")["source_ids"])

    def test_brief_keeps_conditions_and_no_truncated_claim(self):
        self.rule("blueprint only in v3", "target", type="decision", applicability="interface v3")
        self.rule("blueprint " + ("yes " * 160) + "except v3", "long", type="decision")
        result = self.pack()
        kinds = {i["id"]: i for i in result["items"]}
        self.assertEqual("compact", kinds["long"]["render_kind"])
        self.assertNotIn("yes yes", result["content"])
        self.assertIn("interface v3", result["content"])
        self.assertIn("blueprint only in v3", result["content"])
        self.assertEqual("L1", kinds["target"]["level"])
        args = dict(id="long", expected_revision=kinds["long"]["source_revision"],
                    project="demo", record_log=False)
        self.assertIn("except v3", self.m.get_memory(args)["item"]["body"])
        self.rule("blueprint no", "long", type="decision")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.m.get_memory(args)

    def test_external_opt_in_and_restricted_data(self):
        self.rule("blueprint confidential detail", "locked", type="decision", sensitivity="confidential")
        self.rule("blueprint raw payload", "src", "sources/web", type="source",
                  title="blueprint evidence", sensitivity="public", trust_tier="T3_EXTERNAL_RAW")
        for mode in (None, "auto_recall"):
            p = self.pack(mode=mode)
            self.assertEqual(["locked"], p["source_ids"])
            self.assertNotIn("confidential detail", p["content"])
            self.assertIsNone(p["items"][0]["source_revision"])
        p = self.pack(mode="auto_recall", task="blueprint sources")
        self.assertEqual("external_stub", next(i["render_kind"] for i in p["items"] if i["id"] == "src"))
        self.assertNotIn("raw payload", p["content"])

    def test_observe_does_not_create_activity_in_strict_mode(self):
        self.rule("blueprint 已复核", "d", type="decision")
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        r = self.m.call_tool("memory.context_pack", dict(self.args, strict_read=True, record_log=True))
        text, meta = [v["text"] for v in r["content"]]
        info = json.loads(meta)
        self.assertEqual(len(text.encode()), info["content_bytes"])
        self.assertEqual(len(meta.encode()), info["metadata_bytes"])
        self.assertEqual("strict_read", info["entry_point"])
        self.assertFalse(info["receipt_available"])
        after = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_inline_answer_survives_later_pointers(self):
        self.rule("definitive answer", "answer", title="blueprint", type="decision")
        first = self.pack()
        for n in range(6):
            self.rule("x" * 700, "large%d" % n, title="blueprint", type="decision")
        pack = self.pack(budget_tokens=first["content_bytes"])
        self.assertEqual(["answer"], pack["source_ids"])
        self.assertIn("definitive answer", pack["content"])
        self.assertEqual("L1", pack["items"][0]["level"])

    def test_scoped_task_read_dream_and_status(self):
        self.m.task_post(dict(agent="codex", task_id="shared", project="other", note="foreign"))
        with self.assertRaises(PermissionError):
            self.m.call_tool("memory.task_read", dict(agent="codex", task_id="shared", project="demo"))
        with self.assertRaises(PermissionError):
            self.pack(task_id="shared")
        import test_memory_native_task as native
        fixture = native.NativeTaskTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        offer = native.native.next_job(fixture.root, fixture.m)
        for action in ("read", "refine", "submit"):
            with self.subTest(action=action), self.assertRaises(PermissionError):
                fixture.m.call_tool("memory.dream_" + action, dict(project="foreign",
                    run_id=offer["run_id"], input_hash=offer["input_hash"], queries=["previous notes"], response={}))
        with patch.dict(os.environ, AMH_AUTO_PROJECT_POLICY="bound"):
            for name in ("episodes_status", "dream_next", "process_captures", "capture_link", "capture_text"):
                with self.assertRaises(PermissionError):
                    self.m.call_tool("memory." + name, dict(agent="codex"))

    def test_bound_policy_does_not_infer_project(self):
        self.rule("blueprint", "local", type="decision")
        with patch.dict(os.environ, AMH_AUTO_PROJECT_POLICY="bound"), patch.object(
                self.m, "project_for_cwd", side_effect=AssertionError("heuristic resolution")):
            args = dict(project=None, cwd=str(self.root / "projects/demo"), agent="codex")
            self.assertEqual("deny", self.m.get_memory(dict(args, id="local"))["access"])
            self.assertEqual([], self.m.search_memories(dict(args, query="blueprint"))["items"])
            self.assertEqual([], self.pack(**args)["source_ids"])
