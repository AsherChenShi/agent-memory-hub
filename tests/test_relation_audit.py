"""Integration checks for traceable, strictly optional comparison at DEN's read boundary."""
import json
from unittest.mock import patch
from test_den_ingest_and_dirty import DENFixture
import memory_den_compile as compiler
import memory_den_query as query
import memory_relation_judge as judge


class Audit(DENFixture):
    question = "What is Atlas quota?"

    def build(self):
        self.source("one.txt", "Atlas quota is 15. Beta capacity is 30.", visibility="public")
        self.source("two.txt", "Atlas quota is 20. Beta capacity is 30.", visibility="public")
        self.secret = self.source("hidden.txt", "Atlas quota is 99.", visibility="local-private")
        compiler.operation(self.mcp, {}, project="contract", agent="codex", local=True)

    def call(self, **flags):
        args = dict(project="contract", agent="codex", question=self.question, review_conflicts=True)
        return self.mcp.handle_mcp(dict(id=1, method="tools/call", params=dict(
            name="memory.den_query", arguments={**args, **flags})))

    def test_opt_in_json_rpc_sees_raw_authorized_evidence_only(self):
        self.build()
        old = json.loads(self.call()["result"]["content"][0]["text"])
        self.assertNotIn("relation_audit", old)
        with patch.object(judge, "judge", wraps=judge.judge) as spy:
            answer = self.call(relation_audit=True, model_command=["/bogus"])
            data = json.loads(answer["result"]["content"][0]["text"])
            groups = data.pop("relation_audit")["groups"]
            self.assertEqual(old["conflict_review"]["pairs"], data["conflict_review"]["pairs"])
            self.assertEqual(old["verified_conclusions"], data["verified_conclusions"])
            self.assertEqual(3, len(spy.call_args_list))
            rows = [c.args[1] for c in spy.call_args_list]
            self.assertEqual(rows[0], rows[1])
            self.assertEqual(rows[1], rows[2])
            self.assertTrue(all("Beta" in row["text"] for row in rows[0]))
            self.assertNotIn(self.secret, json.dumps(groups))
            self.assertNotIn("99.", str(rows))
        self.assertEqual(len(groups), 1)
        arms = groups[0]["arms"]
        self.assertEqual({r["input_hash"] for r in arms.values()}, {arms["A"]["input_hash"]})
        self.assertEqual("ok", arms["A"]["status"])
        self.assertEqual("conflict", arms["A"]["decisions"][0]["relation"])
        for ref in arms["A"]["decisions"][0]["evidence"]:
            raw = next(r["text"] for r in rows[0] if r["span_id"] == ref["span_id"])
            self.assertNotIn("Beta", raw[ref["start"]:ref["end"]])
        for arm in ("B","C"):
            self.assertEqual("unavailable", arms[arm]["status"])
            self.assertTrue(arms[arm]["review_required"])
            self.assertEqual(0, arms[arm]["telemetry"]["calls"])

    def test_audit_cannot_bypass_review_or_set_a_model(self):
        self.assertIn("error", self.call(relation_audit=True, review_conflicts=False))
        self.assertIn("error", self.call(relation_audit="true"))
        self.assertEqual([], json.loads(self.call(relation_audit=True)["result"]["content"][0]["text"])
                         ["relation_audit"]["groups"])

    def test_visibility_and_date_boundaries_and_repeat_stability(self):
        self.build()
        extra = self.source("other.txt", "Atlas quota is 22.", visibility="project-public")
        future = self.source("future.txt", "Atlas quota is 40.", visibility="public", effective_date="2050-01-01")
        def run():
            return query.query(self.conn, self.mcp, self.question, project="contract", agent="codex",
                               review_conflicts=True, relation_audit=True, as_of="2040-01-01")["relation_audit"]
        first, second = run(), run()
        self.assertEqual(2,len(first["groups"]))
        self.assertEqual([g["arms"]["A"]["input_hash"] for g in first["groups"]],
                         [g["arms"]["A"]["input_hash"] for g in second["groups"]])
        self.assertNotIn(future, str(first))
        self.assertNotIn(self.secret, str(first))
        self.assertEqual(1, sum(extra in str(g) for g in first["groups"]))
        for group in first["groups"]:
            self.assertNotIn("text", group["arms"]["A"]["candidates"][0])

    def test_multi_fact_windows_do_not_collapse_by_source(self):
        from memory_relation_audit import freeze, compare
        rows = {x:dict(source_id=x,visibility="public",content_hash="a"*64) for x in "ab"}
        spans = {k:dict(source_id=k,span_id=k,text="Left. Right.",quote_hash=judge.compute_quote_hash("Left. Right."))
                 for k in "ab"}
        groups = freeze(["a","b"], rows, spans)
        def pair(a,b):
            return dict(windows=[dict(span_id=k,source_id=k,start=a,end=b) for k in "ab"])
        result = compare("Check both", groups, dict(pairs=[pair(0,5), pair(6,12)],status="review_required"), 1.25)
        a = result["groups"][0]["arms"]["A"]
        self.assertEqual(2, len(a["decisions"]))
        self.assertGreaterEqual(a["telemetry"]["latency_ms"], 1.25)
        bad = compare("Check both", groups, dict(pairs=[pair(0,50)],status="review_required"), 1)
        self.assertEqual("invalid_output", bad["groups"][0]["arms"]["A"]["status"])
        self.assertEqual({"invalid_output": 1}, bad["unmapped_by_reason"])

    def test_ambiguity_projects_across_entities_not_first_sources(self):
        sources = [self.source(f"town-{i}.txt", f"Brookfield is a village in {region}. "
                               f"The population was {value} at the 2020 census.", visibility="public")
                   for i, (region, value) in enumerate([("Ohio", 1200), ("Ohio", 1500), ("Texas", 2200)])]
        compiler.operation(self.mcp, {}, project="contract", agent="codex", local=True)
        def run(audit):
            return query.query(self.conn, self.mcp, "What is the population of Brookfield?",
                               project="contract", agent="codex", review_conflicts=True, relation_audit=audit)
        baseline, result = run(False), run(True)
        self.assertEqual(baseline["conflict_review"], result["conflict_review"])
        self.assertNotIn("_projection", result["conflict_review"])
        audit = result["relation_audit"]
        arm = audit["groups"][0]["arms"]["A"]
        got = {frozenset(r["source_ids"]): r["relation"] for r in arm["decisions"]}
        a, b, c = sources
        self.assertEqual({frozenset((a, b)): "conflict", frozenset((a, c)): "unrelated",
                          frozenset((b, c)): "unrelated"}, got)
        self.assertEqual(0, audit["unmapped"])
        self.assertEqual({}, audit["unmapped_by_reason"])

    def test_repeated_same_span_missing_and_cross_visibility_are_accounted(self):
        from memory_relation_audit import compare
        def ref(k, start=0, end=1):
            return dict(source_id=k, span_id=k, start=start, end=end)
        def row(k):
            return dict(source_id=k, span_id=k, revision="a"*64, text="xy")
        groups = {"public": [row("a"), row("b")], "project-public": [row("c"), row("d")]}
        review = dict(status="review_required", pairs=[dict(windows=refs) for refs in [
            [ref("a"), ref("b")], [ref("b"), ref("a")], [ref("a"), ref("a")],
            [ref("a"), ref("a", 1, 2)], [], [ref("a"), ref("c")], [ref("a"), ref("private")]]])
        result = compare(self.question, groups, review, 0)
        self.assertEqual(6, result["unmapped"])
        self.assertEqual(dict(duplicate_window_pair=1, same_interval=1, same_span=1,
                              missing_window=1, outside_scope=2), result["unmapped_by_reason"])
        self.assertTrue(result["review_required"])
        self.assertEqual(1, sum(len(g["arms"]["A"]["decisions"]) for g in result["groups"]))
        self.assertNotIn("private", json.dumps(result))

    def test_grouped_claims_budget_and_incomplete_evidence(self):
        from memory_relation_audit import compare
        rows = [dict(source_id=k, span_id=k, revision="a"*64, text="xy") for k in "abc"]
        claims = {k: dict(entity_id=k, windows=[dict(source_id=k, span_id=k, start=0, end=1)]) for k in "abc"}
        def run():
            refs = [w for v in claims.values() for w in v["windows"]]
            group = dict(claim_ids=["a", "b", "c"], reason="incomplete_qualifier", windows=refs)
            return compare(self.question, {"public": rows}, dict(status="needs_clarification", pairs=[],
                           ambiguities=[group], _projection=claims), 0)
        with patch.object(judge, "MAX_DECISIONS", 3):
            result = run()
            self.assertEqual(0, result["unmapped"])
            self.assertEqual(["insufficient"] * 3, [r["relation"] for r in
                             result["groups"][0]["arms"]["A"]["decisions"]])
        with patch.object(judge, "MAX_DECISIONS", 2):
            result = run()
            self.assertEqual("budget_exceeded", result["groups"][0]["arms"]["A"]["status"])
            self.assertEqual(1, result["unmapped"])
            self.assertEqual({"budget_exceeded": 1}, result["unmapped_by_reason"])
        claims["b"]["windows"] = []
        self.assertEqual({"missing_window": 1}, run()["unmapped_by_reason"])
        claims["b"]["windows"] = [dict(source_id="private", span_id="private", start=0, end=1)]
        result = run()
        self.assertEqual({"outside_scope": 1}, result["unmapped_by_reason"])
        self.assertEqual([], result["groups"][0]["arms"]["A"]["decisions"])
