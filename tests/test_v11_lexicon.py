"""End-to-end lexical checks on temporary notes, including generated proposals."""
from contextlib import closing
import json
import os
import unittest
from unittest.mock import patch

import test_upgrade_v1 as fixtures


class Lexicon(unittest.TestCase):
    rule = fixtures.Upgrade.rule

    def setUp(self):
        fixtures.Upgrade.setUp(self)
        env = patch.dict(os.environ, AMH_V11="all", AMH_DELIVERY="{}", AMH_RECEIPT_CAPABLE="")
        env.start()
        self.addCleanup(env.stop)
        self.args.update(agent="codex", task="请查阅环礁航标的水深", explain=True)

    def pack(self, **kwargs):
        return self.m.context_pack(self.args | kwargs)

    def search(self, text, **kwargs):
        return self.m.search_memories(dict(agent="codex", project="demo", query=text,
                                           retrieval="lexical", record_log=False, explain=True) | kwargs)["items"]

    def generated(self, text, **metadata):
        result = self.m.propose_write(dict(title="航道记录", project="demo", type="knowledge_node",
                                          body=text, sensitivity="project-public", agent="codex",
                                          task="tasktrail\n第二行", **metadata))
        pending = self.root / result["path"]
        meta, body = self.m.split_frontmatter(pending.read_text())
        pending.unlink()
        # Simulate just the state transition. The separate CLI test exercises
        # real ingestion, approval, re-index, recall and revocation.
        meta.update(status="active", approved_by="human")
        path = self.root / "wiki/nodes" / pending.name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.m.markdown_with_frontmatter(meta, body))
        return path, meta["id"]

    def test_template_does_not_count_as_search_evidence_or_appear_in_pack(self):
        path, key = self.generated("碧色方位浮标 beacon", invalidated_when="能见度不足")
        original = path.read_bytes()
        for keyword in ("approve", "reject", "proposals", "approval", "canonical", "tasktrail",
                        "codex", "proposed", "provenance", "summary", "detail", "review"):
            with self.subTest(keyword=keyword):
                self.assertFalse(self.search(keyword))
                self.assertFalse(self.pack(task=keyword)["source_ids"])
        for mode in ("auto_recall", None):
            result = self.pack(task="beacon approve", mode=mode)
            self.assertEqual([key], result["source_ids"])
            self.assertEqual(1, result["content"].count("碧色方位浮标"))
            self.assertIn("能见度不足", result["content"])
            self.assertNotIn("agent-memory-cli", result["content"])
            self.assertNotIn("approve", result["explanations"][0]["matched_terms"])
        note = self.m.get_memory(dict(id=key, project="demo", agent="codex"))["item"]
        self.assertIn("agent-memory-cli proposals approve", note["body"])
        self.assertEqual(original, path.read_bytes())

    def test_warm_recall_uses_indexed_authored_text_for_explanations(self):
        _, key = self.generated("航道 beacon")
        self.m.refresh_index()
        with patch.object(self.m.memory_lexicon, "authored", side_effect=AssertionError("reparsed")):
            hit, = self.search("beacon approve")
            self.assertEqual(["beacon"], hit["explanation"]["matched_terms"])
            self.assertEqual([key], self.pack(task="beacon", record_log=True)["source_ids"])

    def test_real_approval_topic_and_manual_sections_are_not_filtered(self):
        self.generated("Review approval status prior to checkout.")
        self.rule("## Review\nPlease approve an inventory request.", "manual", type="decision")
        self.assertEqual(2, len(self.search("review")))
        self.assertEqual(["manual"], [i["id"] for i in self.search("approve")])
        self.assertIn("approve an inventory", self.pack(task="approve")["content"])

    def test_generated_detail_and_appendix_preserved_and_wrong_id_is_not_an_envelope(self):
        path, key = self.generated("海域航标例外")
        _, raw = self.m.split_frontmatter(path.read_text())
        body = self.m.normalize_body(raw) + "\n## Other\nNever after sunset"
        cleaned = self.m.memory_lexicon.authored(body, key)
        self.assertEqual("海域航标例外\n## Other\nNever after sunset", cleaned)
        self.assertEqual(body, self.m.memory_lexicon.authored(body, "unrelated"))

    def test_long_generated_detail_expands_without_duplicate_summary(self):
        path, key = self.generated("beacon " + "冰" * 690 + " except offshore")
        pack = self.pack(task="beacon")
        self.assertEqual("compact", pack["items"][0]["render_kind"])
        data = self.m.get_memory(dict(agent="codex", id=key, project="demo", view="compact",
                                      expected_revision=self.m.file_hash(path), record_log=False))
        self.assertNotIn("summary", data["item"])
        self.assertIn("except offshore", data["item"]["body"])

    def test_existing_pre_upgrade_index_refreshes_without_editing_source(self):
        path, key = self.generated("蓝色航线作业")
        self.m.refresh_index()
        with closing(self.m.connect_db()) as db, db:
            db.execute("PRAGMA user_version=15")
            db.execute("UPDATE memories SET summary='obsolete' WHERE id=?", (key,))
            db.execute("UPDATE memory_fts SET body='approval obsolete' WHERE memory_id=?", (key,))
            db.execute("UPDATE memory_stems_fts SET stems='approv' WHERE memory_id=?", (key,))
        before = path.read_bytes()
        self.assertEqual(1, self.m.refresh_index()["indexed"])
        self.assertEqual(0, self.m.refresh_index()["indexed"])
        self.assertFalse(self.search("obsolete approv approval"))
        self.assertEqual("蓝色航线作业", self.search("蓝色航线作业")[0]["summary"])
        self.assertEqual(before, path.read_bytes())

    def test_v16_migrates_even_without_a_source_change(self):
        path, key = self.generated("蓝色航线作业")
        self.m.refresh_index()
        before = path.read_bytes()
        with closing(self.m.connect_db()) as db, db:
            db.execute("DROP TABLE memory_fts")
            db.execute("CREATE VIRTUAL TABLE memory_fts USING fts5(title, body, memory_id UNINDEXED)")
            db.execute("PRAGMA user_version=16")
        self.assertEqual([key], [i["id"] for i in self.search("航线")])
        with closing(self.m.connect_db()) as db:
            self.assertEqual(17, db.execute("PRAGMA user_version").fetchone()[0])
        self.assertEqual(before, path.read_bytes())

    def test_delta_revalidates_prior_hits_by_index_even_when_task_changes(self):
        self.rule("blueprint", "first", type="decision")
        args = dict(mode="auto_recall", record_log=True)
        initial = self.pack(task="blueprint", **args)
        self.assertTrue(initial["delivery"]["seen"])
        statements = []
        connect = self.m.connect_db
        def traced():
            db = connect()
            db.set_trace_callback(statements.append)
            return db
        with patch.dict(os.environ, AMH_DELIVERY=json.dumps(initial["delivery"])), patch.object(
                self.m, "connect_db", traced):
            self.assertFalse(self.pack(task="unrelated", **args)["reset_required"])
            self.rule("changed", "first", type="decision")
            self.assertTrue(self.pack(task="unrelated", **args)["reset_required"])
        queries = [sql for sql in statements if "m.delivery_key IN" in sql]
        self.assertEqual(2, len(queries))
        with closing(connect()) as db:
            plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + queries[0])]
            self.assertTrue(any("USING INDEX memories_delivery" in step for step in plan), plan)

    def test_literal_chinese_and_mixed_search_avoid_weak_overlap(self):
        self.rule("环礁航标水深限值", "target", type="decision")
        self.rule("环礁灯塔灯色", "weak", type="decision")
        self.rule("沿岸 SONAR 浮标", "sonar", type="decision")
        self.assertEqual("target", self.pack()["items"][0]["id"])
        self.assertEqual(["target"], [i["id"] for i in self.search(self.args["task"], limit=1)])
        self.assertEqual(["sonar"], self.pack(task="请核对SONAR浮标方位")["source_ids"])
        self.assertEqual(["weak"], self.pack(task="灯塔灯色")["source_ids"])

    def test_same_project_private_hits_never_expose_hidden_text_or_scores(self):
        self.rule("环礁航标范围 concealed", "pointer", "wiki/nodes", type="decision", sensitivity="local-private")
        for agent in ("codex", "antigravity"):
            result = self.pack(agent=agent, record_log=True)
            item, = result["items"]
            self.assertEqual(("pointer", "reference", "L0"), (item["id"], item["access"], item["level"]))
            explanation, = result["explanations"]
            self.assertIsNone(explanation["bm25_score"])
            self.assertEqual([], explanation["matched_terms"])
            self.assertNotIn("title_or_trigger_terms", explanation)
            self.assertNotIn("concealed", json.dumps(result))
            self.assertNotIn("concealed", (self.root / "logs/packs.ndjson").read_text())
        self.assertFalse(self.pack(project="other")["source_ids"])
        with patch.object(self.m, "infer_project_from_task", return_value="demo"):
            self.assertFalse(self.pack(project=None)["source_ids"])
        self.assertEqual(["pointer"], self.pack(task="巡查", mode=None, intent_terms=["环礁航标"])["source_ids"])

    def test_no_expansion_for_unapproved_foreign_or_untrusted_notes(self):
        for key, attrs in (("hidden", dict(agent_visibility={"codex": False})),
                           ("withdrawn", dict(status="recalled")), ("pending", dict(status="proposed")),
                           ("foreign", dict(project="other")), ("stale", dict(valid_until="2020-01-01")),
                           ("secret", dict(sensitivity="secret")),
                           ("external", dict(source_trust="external")), ("unsafe", dict(risk_flags=["unsafe"])),
                           ("unbound", dict(sensitivity="local-private", scope="global", project=""))):
            self.rule("围绕环礁航标航行", key, "wiki/nodes", type="decision", **attrs)
        self.assertFalse(self.pack()["source_ids"])
        self.assertEqual({"external", "unsafe"}, {i["id"] for i in self.search(self.args["task"], status="active")})

    def test_private_shingles_cannot_crowd_a_readable_hit_out_of_the_limit(self):
        self.rule("环礁航标水深", "a", type="decision", sensitivity="local-private")
        self.rule("beacon", "b", type="decision")
        hits = self.search("beacon 查阅环礁航标水深", limit=1)
        self.assertEqual(["b"], [i["id"] for i in hits])

    def test_extra_pointers_are_bounded_and_never_replace_mandatory_rule(self):
        self.rule("安全航速", "rule")
        for i in range(7):
            self.rule("环礁航标测量", f"p{i}", "wiki/nodes", type="decision", sensitivity="local-private")
        result = self.pack()
        self.assertEqual(2, sum(i["access"] == "reference" for i in result["items"]))
        self.assertIn("安全航速", result["content"])
        self.rule("不可用", "rule", sensitivity="confidential")
        self.assertTrue(self.pack()["rules_incomplete"])
        self.assertFalse(self.pack()["source_ids"])

    def test_explain_real_query_uses_fts_and_primary_key_lookups(self):
        self.rule("并发调用 concurrency", "needle", type="decision")
        self.m.refresh_index()
        with closing(self.m.connect_db()) as db:
            for expand in (False, True):
                statements = []
                db.set_trace_callback(statements.append)
                self.m.search_candidates(db, dict(agent="codex", query="并发调用 concurrency",
                                         status="active", _context_project="demo"), expand_stems=expand)
                db.set_trace_callback(None)
                sql, = [q for q in statements if "FROM memories" in q or "JOIN memories" in q]
                plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + sql)]
                self.assertIn("memory_fts MATCH", sql)
                self.assertTrue(any("VIRTUAL TABLE INDEX" in step for step in plan), plan)
                self.assertTrue(any("SEARCH m USING INDEX" in step for step in plan), plan)
                self.assertFalse(any(step in ("SCAN m", "SCAN memories") for step in plan), plan)

    def test_bilingual_top_five_including_long_body_and_compounds(self):
        cases = [
            ("对比合并并发调用", "怎么对比合并并发调用的结果"),
            ("事务隔离级别", "查询事务隔离级别注意事项"),
            ("分布式锁续期", "排查分布式锁续期失败"),
            ("窗口函数聚合", "数据库窗口函数聚合方法"),
            ("海岛湿地勘探", "复查海岛湿地勘探记录"),
            ("模型推理延迟", "如何降低模型推理延迟"),
            ("遥感图像配准", "上次遥感图像配准方案"),
            ("跨区域容灾", "跨区域容灾部署"),
            ("消息队列积压", "监测消息队列积压"),
            ("索引分片迁移", "索引分片迁移限制"),
            ("transaction rollback", "transaction rollback guidelines"),
            ("authorization", "authorization audit"),
            ("quartz", "quartz configuration"),
            ("SQLite快照", "如何恢复SQLite快照"),
        ]
        for n, (term, _) in enumerate(cases):
            field = ("title", "applies_when", "applicability", "summary", "body")[n % 5]
            attrs = dict(title="技术笔记", type="decision")
            attrs[field] = term if field != "body" else ("neutral " * 110 + term)
            self.rule(attrs.pop("body", "neutral"), "item%d" % n, **attrs)
        hits = []
        for n, (_, query) in enumerate(cases):
            ranked = [item["id"] for item in self.search(query, limit=5)]
            hits.append("item%d" % n in ranked)
        self.assertEqual(sum(hits[:10]), 10, hits)
        self.assertTrue(all(hits[n] for n in (0, 4, 9, 10, 11, 12, 13)), hits)
        self.assertIn("item0", self.pack(task=cases[0][1])["source_ids"])
        self.assertIn("item10", self.pack(task=cases[10][1])["source_ids"])
