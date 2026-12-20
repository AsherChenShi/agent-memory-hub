"""Conflicts are review signals. Restrict them to authorized, compatible evidence."""
from unittest.mock import patch
from test_den_ingest_and_dirty import DENFixture
import memory_conflicts as conflicts
import memory_disputes as disputes
import memory_den_query as query
import memory_nli


class Disputes(DENFixture):
    def setUp(self):
        super().setUp()
        self.seen=[]
        def scorer(pairs):
            self.seen.extend(pairs)
            return [dict(neutral=.01,entailment=.01,contradiction=.98)
                    if "Paris" in a+b and "Berlin" in a+b else
                    dict(neutral=.98,entailment=.01,contradiction=.01) for a,b in pairs]
        self.nli=memory_nli.LocalNLI(scorer=scorer)

    def run_review(self, **kw):
        return conflicts.find_nli_span_conflicts(self.conn,project="contract",nli=self.nli,
                                                query="Where is Project Cypress located?",**kw)

    def test_late_fact_first_sentence_identical(self):
        text="Project Cypress has a global distribution team with an audited charter. Its primary office is located in "
        one=self.source("a.txt",text+"Paris.")
        two=self.source("b.txt",text+"Berlin.")
        self.assertFalse(self.run_review(visible_source_ids=[one]))
        self.assertFalse(self.seen)
        result=self.run_review()
        self.assertEqual(1,len(result))
        self.assertEqual({one,two},set(result[0]["source_ids"]))
        self.assertEqual(2,len(result[0]["span_ids"]))
        self.assertTrue(all("Paris" in a+b and "Berlin" in a+b for a,b in self.seen))
        with patch.object(memory_nli,"runtime",return_value=self.nli):
            answer=query.query(self.conn,self.mcp,"Where is Project Cypress located?",
                               project="contract",agent="codex",review_conflicts=True)
        self.assertEqual("review_required",answer["conflict_review"]["status"])
        self.assertEqual(1,len(answer["conflict_review"]["pairs"]))

    def test_transitive_revision_exclusions(self):
        old=self.source("a.txt","Project Cypress is located in Paris.")
        mid=self.source("b.txt","Project Cypress is located in Rome.",supersedes=old)
        self.source("c.txt","Project Cypress is located in Berlin.",supersedes=mid)
        self.assertFalse(self.run_review())
        self.assertFalse(self.seen)

    def test_visibility_and_periods(self):
        self.source("a.txt","Project Cypress is located in Paris in FY2025Q1.")
        other=self.source("b.txt","Project Cypress is located in Berlin in FY2025Q2.")
        self.assertFalse(self.run_review())
        self.conn.execute("UPDATE den_sources SET visibility='local-private' WHERE source_id=?",(other,))
        self.conn.commit()
        self.source("c.txt","Project Cypress is located in Paris in FY2025Q2.")
        self.assertFalse(self.run_review())
        self.assertFalse(any("Berlin" in a+b for a,b in self.seen))

    def test_language_and_units(self):
        self.assertTrue(disputes.different_periods("2024年第一季度配额", "2024年第二季度配额"))
        self.assertTrue(disputes.different_periods("At the 2010 census", "Census of 2020"))
        self.assertFalse(disputes.different_periods("Q2 2026","Q2 2026"))
        self.assertFalse(conflicts._den_objects_conflict(
            dict(predicate_key="cost",object_json='{"unit":"usd","value":120}',polarity=1),
            dict(predicate_key="cost",object_json='{"unit":"cny","value":120}',polarity=1)))
        self.assertFalse(conflicts._den_objects_conflict(
            dict(predicate_key="birth_date",object_json='"2010"',polarity=1),
            dict(predicate_key="birth_date",object_json='"2010-05-30"',polarity=1)))
        self.assertFalse(disputes.substitutions("a b c","x y z"))
        self.assertTrue(disputes.substitutions(
            "The project retains all technical records for exactly 30 days according to the written terms.",
            "The project retains all technical records for exactly 60 days according to the written terms."))

    def test_typed_slots_reviewed_without_model_or_mutation(self):
        import memory_den as den
        import memory_den_compile as compiler
        self.source("v1.txt", "Project Cypress quota is 20.")
        self.source("v2.txt", "Project Cypress quota is 30.")
        sources = compiler._sources(self.conn, "contract", None)
        compiled = compiler.build_compiled("contract", compiler._spans(self.conn, sources), sources)
        den._snapshot_rows(self.conn, "contract", [compiled])
        self.assertGreaterEqual(len(compiled["claims"]), 2)
        self.conn.execute("UPDATE memory_claims SET support_status='verified'")
        self.conn.commit()
        with patch.object(memory_nli, "runtime", return_value=memory_nli.LocalNLI(model_path="/missing")):
            answer = query.query(self.conn, self.mcp, "Project Cypress quota", project="contract",
                                 agent="codex", review_conflicts=True)
        review = answer["conflict_review"]
        self.assertEqual("unavailable", review["model"])
        self.assertEqual("review_required", review["status"])
        self.assertEqual(["slot"], [item["method"] for item in review["pairs"]])
        self.assertFalse(answer["verified_conclusions"])
        self.assertEqual(0, self.conn.execute(
            "SELECT count(*) FROM memory_claims WHERE support_status='contested'").fetchone()[0])

    def test_failure_does_not_mean_agreement(self):
        self.source("a.txt", "Project Cypress is located in Paris.")
        self.source("b.txt", "Project Cypress is located in Berlin.")
        with patch.object(memory_nli, "runtime", return_value=self.nli), \
                patch.object(self.nli, "score_contradiction_pairs", return_value=None):
            answer = query.query(self.conn, self.mcp, "Where is Project Cypress located?",
                                 project="contract", agent="codex", review_conflicts=True)
        self.assertEqual("model_scoring_failed", answer["conflict_review"]["status"])
        self.assertFalse(disputes.different_periods("Q2 2026", "2026年第二季度"))
        self.assertFalse(disputes.different_periods("2026年", "FY2026-Q1"))

    def test_runtime_check_needs_both_languages_and_control(self):
        import check_nli_runtime as smoke
        def scores(pairs):
            return [dict(contradiction=.01, neutral=.01, entailment=.98) if a == b else
                    dict(contradiction=.98, neutral=.01, entailment=.01) for a,b in pairs]
        self.assertTrue(smoke.check(memory_nli.LocalNLI(scorer=scores))["passed"])
        self.assertFalse(smoke.check(self.nli)["passed"])
        self.assertFalse(smoke.check(memory_nli.LocalNLI(model_path="/missing"))["passed"])

    def _population_nli(self):
        seen = []

        def scorer(pairs):
            seen.extend(pairs)
            return [
                dict(neutral=.01, entailment=.01, contradiction=.98)
                if "1500" in a + b and "5000" in a + b else
                dict(neutral=.98, entailment=.01, contradiction=.01)
                for a, b in pairs
            ]

        return memory_nli.LocalNLI(scorer=scorer), seen

    def test_homonymous_places_different_states_nli_separation(self):
        nli, seen = self._population_nli()
        self.source("ohio.txt", "Brookfield is a village in Ohio. The population was 1500 at the 2020 census.")
        self.source("texas.txt", "Brookfield is a village in Texas. The population was 5000 at the 2020 census.")
        self.assertTrue(disputes.separate_context(
            "Brookfield is a village in Ohio. The population was 1500 at the 2020 census.",
            "Brookfield is a village in Texas. The population was 5000 at the 2020 census.",
            {"population"},
        ))
        result = conflicts.find_nli_span_conflicts(
            self.conn, project="contract", nli=nli, query="What is the population of Brookfield?")
        self.assertEqual(result, [])
        self.assertEqual(seen, [])
        with patch.object(memory_nli, "runtime", return_value=nli):
            answer = query.query(self.conn, self.mcp, "What is the population of Brookfield?",
                                 project="contract", agent="codex", review_conflicts=True)
        self.assertEqual(answer["conflict_review"]["status"], "no_candidate")
        self.assertEqual(answer["conflict_review"]["pairs"], [])

    def test_homonymous_places_different_counties_same_state_nli_separation(self):
        nli, seen = self._population_nli()
        self.source("lee.txt", "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2020 census.")
        self.source("polk.txt", "Brookfield is a village in Polk County, Iowa. The population was 5000 at the 2020 census.")
        self.assertTrue(disputes.separate_context(
            "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2020 census.",
            "Brookfield is a village in Polk County, Iowa. The population was 5000 at the 2020 census.",
            {"population"},
        ))
        result = conflicts.find_nli_span_conflicts(
            self.conn, project="contract", nli=nli, query="What is the population of Brookfield?")
        self.assertEqual(result, [])
        self.assertEqual(seen, [])
        with patch.object(memory_nli, "runtime", return_value=nli):
            answer = query.query(self.conn, self.mcp, "What is the population of Brookfield?",
                                 project="contract", agent="codex", review_conflicts=True)
        self.assertEqual(answer["conflict_review"]["status"], "no_candidate")
        self.assertEqual(answer["conflict_review"]["pairs"], [])

    def test_same_admin_region_nli_flags_same_period_and_skips_different_period(self):
        nli, _ = self._population_nli()
        ohio_2010 = self.source("ohio-2010.txt", "Brookfield is a village in Ohio. The population was 1500 at the 2010 census.")
        ohio_2020_a = self.source("ohio-2020-a.txt", "Brookfield is a village in Ohio. The population was 1500 at the 2020 census.")
        ohio_2020_b = self.source("ohio-2020-b.txt", "Brookfield is a village in Ohio. The population was 5000 at the 2020 census.")
        lee_2010 = self.source("lee-2010.txt", "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2010 census.")
        lee_2020_a = self.source("lee-2020-a.txt", "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2020 census.")
        lee_2020_b = self.source("lee-2020-b.txt", "Brookfield is a village in Lee County, Iowa. The population was 5000 at the 2020 census.")
        self.assertFalse(disputes.separate_context(
            "Brookfield is a village in Ohio. The population was 1500 at the 2020 census.",
            "Brookfield is a village in Ohio. The population was 5000 at the 2020 census.",
            {"population"},
        ))
        self.assertFalse(disputes.separate_context(
            "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2020 census.",
            "Brookfield is a village in Lee County, Iowa. The population was 5000 at the 2020 census.",
            {"population"},
        ))
        result = conflicts.find_nli_span_conflicts(
            self.conn, project="contract", nli=nli, query="What is the population of Brookfield?")
        flagged = {tuple(sorted(item["source_ids"])) for item in result}
        self.assertEqual(flagged, {
            tuple(sorted((ohio_2020_a, ohio_2020_b))),
            tuple(sorted((lee_2020_a, lee_2020_b))),
        })
        self.assertNotIn(tuple(sorted((ohio_2010, ohio_2020_b))), flagged)
        self.assertNotIn(tuple(sorted((lee_2010, lee_2020_b))), flagged)

    def test_partial_admin_overlap_stays_consistent_and_country_suffix_matches(self):
        nli, _ = self._population_nli()
        lee = self.source("lee.txt", "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2020 census.")
        iowa = self.source("iowa.txt", "Brookfield is a village in Iowa. The population was 5000 at the 2020 census.")
        lee_us = self.source("lee-us.txt", "Brookfield is a village in Lee County, Iowa, United States. The population was 5000 at the 2020 census.")
        self.assertTrue(disputes.separate_context(
            "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2020 census.",
            "Brookfield is a village in Iowa. The population was 5000 at the 2020 census.",
            {"population"},
        ))
        self.assertFalse(disputes.separate_context(
            "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2020 census.",
            "Brookfield is a village in Lee County, Iowa, United States. The population was 5000 at the 2020 census.",
            {"population"},
        ))
        result = conflicts.find_nli_span_conflicts(
            self.conn, project="contract", nli=nli, query="What is the population of Brookfield?")
        flagged = {tuple(sorted(item["source_ids"])) for item in result}
        self.assertNotIn(tuple(sorted((lee, iowa))), flagged)
        self.assertIn(tuple(sorted((lee, lee_us))), flagged)

    def test_location_question_and_same_qid_not_filtered_by_place_admin(self):
        self.assertFalse(disputes.separate_context(
            "Brookfield is a village in Ohio.",
            "Brookfield is a village in Texas.",
            {"location"},
        ))
        self.assertFalse(disputes.separate_context(
            "Brookfield (Wikidata: Q99999) is a village in Ohio. The population was 1500 at the 2020 census.",
            "Brookfield (Wikidata: Q99999) is a village in Texas. The population was 5000 at the 2020 census.",
            {"population"},
        ))

    def test_unrelated_places_do_not_filter_quota_or_budget_conflicts(self):
        nli = memory_nli.LocalNLI(
            scorer=lambda pairs: [
                dict(neutral=.01, entailment=.01, contradiction=.98)
                if "30" in a + b and "40" in a + b else
                dict(neutral=.98, entailment=.01, contradiction=.01)
                for a, b in pairs
            ]
        )
        left = "Atlas quota is 30. Brookfield is a village in Ohio."
        right = "Atlas quota is 40. Brookfield is a village in Texas."
        self.assertFalse(disputes.separate_context(left, right, {"quota"}))
        self.assertFalse(disputes.separate_context(left, right, set(), query="What is Atlas quota?"))
        a = self.source("quota-a.txt", left)
        b = self.source("quota-b.txt", right)
        result = conflicts.find_nli_span_conflicts(
            self.conn, project="contract", nli=nli, query="What is Atlas quota?")
        flagged = {tuple(sorted(item["source_ids"])) for item in result}
        self.assertIn(tuple(sorted((a, b))), flagged)

    def test_different_era_birth_years_separate_death_date_homonyms(self):
        nli = memory_nli.LocalNLI(
            scorer=lambda pairs: [dict(neutral=.01, entailment=.01, contradiction=.98) for _ in pairs]
        )
        self.source("person-a.txt", "George Brodrick (1 November 1754 - 12 August 1836) was a British politician.")
        self.source("person-b.txt", "George Charles Brodrick (5 May 1831 - 8 November 1903) was an Oxford historian.")
        result = conflicts.find_nli_span_conflicts(
            self.conn, project="contract", nli=nli, query="When did George Brodrick die?")
        self.assertEqual(result, [])
