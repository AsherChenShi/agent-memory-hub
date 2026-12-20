"""Review only the positive multi-value statements whose coexistence lacks support."""
import json
from unittest.mock import patch

from test_den_ingest_and_dirty import DENFixture
import memory_den_compile as compiler
import memory_den_query as query
import memory_nli

QUESTION = "Who directed Orchid?"
LEFT = "Orchid was directed by Nora Kent."
RIGHT = "Orchid was directed by Leon Hayes."
COMMON = "Orchid quota is 30."


class MultiValueReview(DENFixture):
    def build(self, *texts, levels=None, revision=False):
        previous = None
        for i, text in enumerate(texts):
            previous = self.source(f"document{i}.txt", text, visibility=levels[i] if levels else None,
                                   supersedes=previous if revision else None)
        compiler.operation(self.mcp, {}, project="contract", agent="codex", local=True)

    def ask(self, question=QUESTION, verdict="neutral", **kwargs):
        self.scored = []

        def score(pairs):
            self.scored.extend(pairs)
            if verdict == "failed":
                return None
            return [{key: .98 if key == verdict else .01 for key in memory_nli.LABELS} for _ in pairs]

        model = None if verdict == "absent" else memory_nli.LocalNLI(scorer=score)
        with patch.object(memory_nli, "runtime", return_value=model):
            self.answer = query.query(self.conn, self.mcp, question, project="contract", agent="codex",
                                      review_conflicts=True, **kwargs)
        self.verified = {c["statement"] for c in self.answer["verified_conclusions"]}
        return self.answer["conflict_review"]

    def test_pending_claims_have_exact_pointers_even_without_model(self):
        self.build(LEFT, RIGHT)
        for verdict, state in (("absent", "unavailable"), ("neutral", "available"), ("failed", "scoring_failed")):
            with self.subTest(verdict=verdict):
                review = self.ask(verdict=verdict)
                self.assertFalse(self.verified)
                self.assertFalse(review["pairs"])
                self.assertEqual("review_required", review["status"])
                self.assertEqual(state, review["model"])
                item, = review["unresolved"]
                self.assertEqual("coexistence_unproven", item["reason"])
                self.assertEqual("director", item["predicate_key"])
                self.assertEqual(2, len(item["source_ids"]))
                self.assertEqual(2, len(item["claim_ids"]))
                refs = {s["span_id"]: s["text"] for hit in self.answer["items"] for s in hit["span_refs"]}
                self.assertEqual({LEFT, RIGHT}, {refs[w["span_id"]][w["start"]:w["end"]]
                                                for w in item["windows"]})
                self.assertEqual({"coexistence_unproven"}, {s["reason"] for s in self.answer["unverified_supplements"]})
        self.assertEqual(0, self.conn.execute(
            "SELECT count(*) FROM memory_claims WHERE support_status <> 'verified'").fetchone()[0])

    def test_only_unresolved_statements_reach_bidirectional_nli(self):
        self.build(LEFT+" "+COMMON, RIGHT+" "+COMMON)
        question = QUESTION + " What is Orchid quota?"
        review = self.ask(question, "contradiction")
        self.assertEqual({(LEFT, RIGHT), (RIGHT, LEFT)}, set(self.scored))
        self.assertEqual(["nli_span"], [p["method"] for p in review["pairs"]])
        self.assertFalse(review["unresolved"])
        self.assertEqual({COMMON}, self.verified)
        review = self.ask(question)
        self.assertEqual(1, len(review["unresolved"]))
        self.assertEqual({COMMON}, self.verified)
        self.assertEqual(2, len(self.answer["unverified_supplements"]))
        self.assertFalse(self.ask("What is Orchid quota?", "contradiction")["pairs"])
        self.assertEqual({COMMON}, self.verified)
        self.assertFalse(self.scored)

    def test_another_multi_slot_without_model_is_not_a_conflict(self):
        self.build("Casey played baseball.", "Casey played tennis.")
        review = self.ask("Which sport did Casey play?", "absent", relation_audit=True)
        self.assertFalse(self.verified)
        self.assertFalse(review["pairs"])
        self.assertEqual("sport", review["unresolved"][0]["predicate_key"])
        self.assertTrue(self.answer["relation_audit"]["review_required"])

    def test_equal_values_do_not_reach_model(self):
        self.build(LEFT, "Orchid is directed by Nora Kent.")
        self.assertFalse(self.ask(verdict="contradiction")["pairs"])
        self.assertEqual(2, len(self.verified))
        self.assertFalse(self.scored)

    def test_explicit_joint_credit_is_compatible_with_partial_credit(self):
        self.build("Orchid was directed by Nora Kent and Leon Hayes.", RIGHT, LEFT)
        review = self.ask(verdict="contradiction")
        self.assertFalse(review["pairs"])
        self.assertFalse(review["unresolved"])
        self.assertEqual(3, len(self.verified))
        self.assertFalse(self.scored)

    def test_multiple_positive_values_in_one_conjunction(self):
        self.build("Casey played baseball and played tennis.", "Casey played tennis.")
        review = self.ask("Which sport did Casey play?", "contradiction")
        self.assertFalse(review["pairs"])
        self.assertFalse(review["unresolved"])
        self.assertEqual(2, len(self.verified))
        self.assertFalse(self.scored)

    def test_only_explained_windows_are_masked_for_each_opposing_source(self):
        self.build(LEFT, LEFT+" "+RIGHT)
        review = self.ask()
        self.assertEqual(1, len(review["unresolved"]))
        self.assertEqual({LEFT, RIGHT}, {s for pair in self.scored for s in pair})
        self.assertNotIn(RIGHT, self.verified)

    def test_scope_and_effective_boundaries(self):
        self.build(LEFT, RIGHT)
        for value, text in (("a", LEFT), ("b", RIGHT)):
            self.conn.execute("UPDATE memory_claims SET scope_condition=? WHERE statement=?",
                              (json.dumps({"edition": value}), text))
        self.conn.commit()
        self.assertFalse(self.ask(verdict="contradiction")["pairs"])
        self.assertFalse(self.scored)
        self.assertEqual({LEFT, RIGHT}, self.verified)
        self.conn.execute("UPDATE memory_claims SET scope_condition=''")
        self.conn.execute("UPDATE memory_claims SET effective_to='2024-02-01' WHERE statement=?", (RIGHT,))
        self.conn.commit()
        review = self.ask(as_of="2024-02-01", verdict="contradiction")
        self.assertFalse(self.scored)
        self.assertFalse(review["pairs"])
        self.assertEqual({LEFT}, self.verified)
        self.assertEqual(1, len(self.ask(as_of="2024-01-31")["unresolved"]))

    def test_explicit_supersession_remains_explained(self):
        self.build(LEFT, RIGHT, revision=True)
        review = self.ask(verdict="contradiction")
        self.assertFalse(review["pairs"])
        self.assertFalse(review["unresolved"])
        self.assertFalse(self.scored)

    def test_different_levels_never_share_evidence(self):
        self.build(LEFT, RIGHT, levels=["public", "project-public"])
        review = self.ask(verdict="contradiction")
        self.assertFalse(review["pairs"])
        self.assertFalse(review["unresolved"])
        self.assertFalse(self.scored)
        self.assertEqual({LEFT, RIGHT}, self.verified)
        self.ask(sensitivity="public", verdict="contradiction")
        self.assertEqual({LEFT}, self.verified)
        self.assertNotIn("Leon", json.dumps(self.answer))

    def test_single_value_conflict_stays_typed(self):
        self.build(COMMON, "Orchid quota is 50.")
        review = self.ask("What is Orchid quota?", "neutral")
        self.assertEqual(["slot"], [pair["method"] for pair in review["pairs"]])
        self.assertFalse(self.scored)
        self.assertFalse(self.verified)

    def test_mcp_and_fixed_candidates_project_same_subject_insufficient(self):
        import memory_relation_audit as audit
        self.build(LEFT, RIGHT, levels=["public", "public"])
        sources, day = query._authors(self.conn, self.mcp, "contract", "codex", None)
        spans = query._visible_spans(self.conn, sources)
        evidence, _, _, relations = query.graph_nodes(self.conn, "contract", spans, day, sources)
        candidates = sorted(sources)
        frozen = audit.freeze(candidates, sources, spans)
        review = query._review(self.conn, "contract", candidates, sources, spans, day,
                               query.authorized_edges(relations, evidence), evidence, QUESTION, None, None)
        fixed = audit.compare(QUESTION, frozen, review, 0)
        args = dict(question=QUESTION, project="contract", agent="codex", review_conflicts=True, relation_audit=True)
        with patch.object(memory_nli, "runtime", return_value=None):
            response = self.mcp.handle_mcp(dict(id=1, method="tools/call",
                params=dict(name="memory.den_query", arguments=args)))
        result = json.loads(response["result"]["content"][0]["text"])
        self.assertNotIn("_projection", result["conflict_review"])
        self.assertFalse(result["verified_conclusions"])
        for audit_result in (fixed, result["relation_audit"]):
            self.assertEqual(0, audit_result["unmapped"])
            group, = audit_result["groups"]
            arm = group["arms"]["A"]
            self.assertEqual("ok", arm["status"])
            row, = arm["decisions"]
            self.assertEqual("insufficient", row["relation"])
            self.assertIs(row["same_subject"], True)
            self.assertTrue(row["review_required"])
            self.assertEqual({LEFT, RIGHT}, {spans[w["span_id"]]["text"][w["start"]:w["end"]]
                                             for w in row["evidence"]})

    def test_extra_hidden_anchor_never_participates_in_pending_comparison(self):
        self.build(LEFT, RIGHT, levels=["public", "project-public"])
        hidden_span, digest = self.conn.execute("""SELECT span_id, quote_hash FROM evidence_spans
            JOIN den_sources USING(source_id) WHERE visibility='project-public'""").fetchone()
        self.conn.execute("""INSERT INTO den_claim_spans(claim_id,span_id,quote_hash_at_compile)
            SELECT claim_id,?,? FROM memory_claims WHERE statement=?""", (hidden_span, digest, LEFT))
        self.conn.commit()
        review = self.ask(sensitivity="public", verdict="absent")
        self.assertFalse(review["unresolved"])
        self.assertFalse(self.verified)
        self.assertNotIn(hidden_span, json.dumps(self.answer))
        self.assertNotIn("Leon", json.dumps(self.answer))

    def test_unrelated_conjunction_does_not_assert_coexistence(self):
        self.build("Casey played baseball in one edition and in another edition played tennis.",
                   "Casey played tennis.")
        review = self.ask("What sport did Casey play?", "absent")
        self.assertEqual(1, len(review["unresolved"]))
        self.assertFalse(self.verified)

    def test_disjoint_periods_do_not_trigger_pending_or_conflict(self):
        self.build(LEFT[:-1]+" in FY2025Q1.", RIGHT[:-1]+" in FY2025Q2.")
        review = self.ask(verdict="contradiction")
        self.assertFalse(review["unresolved"])
        self.assertFalse(review["pairs"])
        self.assertFalse(self.scored)
        self.assertEqual(2, len(self.verified))
