"""Source diversity, canonical spans, and structured conflict boundaries."""
import json
from unittest.mock import patch

from test_den_ingest_and_dirty import DENFixture

import memory_conflicts
import memory_den as den
import memory_den_compile as compiler
import memory_den_query as query
import memory_nli


class DENConflictTests(DENFixture):
    def test_distinct_sources_fill_first_round_before_any_second_section(self):
        rows = [{"source_id": "a", "section_path": "one", "span_id": "a1"},
                {"source_id": "a", "section_path": "two", "span_id": "a2"}]
        rows += [{"source_id": str(i), "section_path": "one", "span_id": str(i)} for i in range(10)]
        self.assertEqual(len({row["source_id"] for row in query.select_with_quota(rows, 2)}), 10)
        self.assertEqual(query.select_with_quota(rows[:4], 2)[-1]["span_id"], "a2")

    def test_incompatible_names_and_time_scope_separate_from_conflict(self):
        fixtures = [
            ("person-one", "Alex Smith (judge) Alex Smith was born on March 3, 1980."),
            ("person-two", "Alex Smith (judge) Alex Smith was born on March 3, 1985."),
            ("football", "Alex Smith (footballer) Alex Smith was born on March 3, 1990."),
            ("pop-one", "Meadow is a village. The population was 300 at the 2010 census."),
            ("pop-two", "Meadow is a village. The population was 400 at the 2020 census."),
        ]
        for name, body in fixtures:
            self.source(name + ".txt", body)
        sources = compiler._sources(self.conn, "contract", None)
        spans = compiler._spans(self.conn, sources)
        compiled = compiler.build_compiled("contract", spans, sources)
        den._snapshot_rows(self.conn, "contract", [compiled])
        claims = {row["claim_id"]: row for row in compiled["claims"]}
        decisions = memory_conflicts.find_claim_conflicts(self.conn, project="contract", visible_claim_ids=claims)
        self.assertEqual(len(decisions["contested"]), 1)
        self.assertEqual({json.loads(claims[ident]["object_json"]) for ident in decisions["contested"][0]["claim_ids"]},
                         {"1980-03-03", "1985-03-03"})
        self.assertEqual(len(decisions["ambiguous_homonym"]), 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM den_homonyms").fetchone()[0], 1)
        one_id = decisions["contested"][0]["claim_ids"][0]
        restricted = memory_conflicts.find_claim_conflicts(self.conn, project="contract", visible_claim_ids=[one_id])
        self.assertFalse(restricted["contested"])
        self.assertFalse(restricted["ambiguous_homonym"])

    def test_homonymous_places_in_different_states_do_not_conflict(self):
        self.source("ohio.txt", "Brookfield is a village in Ohio. The population was 1500 at the 2020 census.")
        self.source("texas.txt", "Brookfield is a village in Texas. The population was 5000 at the 2020 census.")
        sources = compiler._sources(self.conn, "contract", None)
        spans = compiler._spans(self.conn, sources)
        compiled = compiler.build_compiled("contract", spans, sources)
        den._snapshot_rows(self.conn, "contract", [compiled])
        claims = {row["claim_id"]: row for row in compiled["claims"]}
        decisions = memory_conflicts.find_claim_conflicts(self.conn, project="contract", visible_claim_ids=claims)
        self.assertEqual(decisions["contested"], [])
        self.assertEqual(len(decisions["ambiguous_homonym"]), 1)
        nli = memory_nli.LocalNLI(
            scorer=lambda pairs: [dict(neutral=.01, entailment=.01, contradiction=.98) for _ in pairs]
        )
        with patch.object(memory_nli, "runtime", return_value=nli):
            answer = query.query(self.conn, self.mcp, "What is the population of Brookfield?",
                                 project="contract", agent="codex", review_conflicts=True)
        self.assertEqual(answer["conflict_review"]["status"], "no_candidate")
        self.assertEqual(answer["conflict_review"]["pairs"], [])

    def test_homonymous_places_in_different_counties_same_state_do_not_conflict(self):
        self.source("lee.txt", "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2020 census.")
        self.source("polk.txt", "Brookfield is a village in Polk County, Iowa. The population was 5000 at the 2020 census.")
        sources = compiler._sources(self.conn, "contract", None)
        spans = compiler._spans(self.conn, sources)
        compiled = compiler.build_compiled("contract", spans, sources)
        den._snapshot_rows(self.conn, "contract", [compiled])
        claims = {row["claim_id"]: row for row in compiled["claims"]}
        decisions = memory_conflicts.find_claim_conflicts(self.conn, project="contract", visible_claim_ids=claims)
        self.assertEqual(decisions["contested"], [])
        self.assertEqual(len(decisions["ambiguous_homonym"]), 1)
        nli = memory_nli.LocalNLI(
            scorer=lambda pairs: [dict(neutral=.01, entailment=.01, contradiction=.98) for _ in pairs]
        )
        with patch.object(memory_nli, "runtime", return_value=nli):
            answer = query.query(self.conn, self.mcp, "What is the population of Brookfield?",
                                 project="contract", agent="codex", review_conflicts=True)
        self.assertEqual(answer["conflict_review"]["status"], "no_candidate")
        self.assertEqual(answer["conflict_review"]["pairs"], [])

    def test_same_admin_region_population_conflicts_only_in_same_period(self):
        ohio_2010 = self.source("ohio-2010.txt", "Brookfield is a village in Ohio. The population was 1500 at the 2010 census.")
        ohio_2020_a = self.source("ohio-2020-a.txt", "Brookfield is a village in Ohio. The population was 1500 at the 2020 census.")
        ohio_2020_b = self.source("ohio-2020-b.txt", "Brookfield is a village in Ohio. The population was 5000 at the 2020 census.")
        lee_2010 = self.source("lee-2010.txt", "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2010 census.")
        lee_2020_a = self.source("lee-2020-a.txt", "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2020 census.")
        lee_2020_b = self.source("lee-2020-b.txt", "Brookfield is a village in Lee County, Iowa. The population was 5000 at the 2020 census.")
        sources = compiler._sources(self.conn, "contract", None)
        spans = compiler._spans(self.conn, sources)
        compiled = compiler.build_compiled("contract", spans, sources)
        den._snapshot_rows(self.conn, "contract", [compiled])
        claims = {row["claim_id"]: row for row in compiled["claims"]}
        decisions = memory_conflicts.find_claim_conflicts(self.conn, project="contract", visible_claim_ids=claims)
        contested_sources = {tuple(sorted(item["source_ids"])) for item in decisions["contested"]}
        self.assertEqual(contested_sources, {
            tuple(sorted((ohio_2020_a, ohio_2020_b))),
            tuple(sorted((lee_2020_a, lee_2020_b))),
        })
        self.assertNotIn(tuple(sorted((ohio_2010, ohio_2020_b))), contested_sources)
        self.assertNotIn(tuple(sorted((lee_2010, lee_2020_b))), contested_sources)

    def test_partial_admin_overlap_ambiguous_and_country_suffix_conflicts(self):
        lee = self.source("lee.txt", "Brookfield is a village in Lee County, Iowa. The population was 1500 at the 2020 census.")
        iowa = self.source("iowa.txt", "Brookfield is a village in Iowa. The population was 5000 at the 2020 census.")
        lee_us = self.source("lee-us.txt", "Brookfield is a village in Lee County, Iowa, United States. The population was 5000 at the 2020 census.")
        sources = compiler._sources(self.conn, "contract", None)
        spans = compiler._spans(self.conn, sources)
        compiled = compiler.build_compiled("contract", spans, sources)
        den._snapshot_rows(self.conn, "contract", [compiled])
        claims = {row["claim_id"]: row for row in compiled["claims"]}
        decisions = memory_conflicts.find_claim_conflicts(self.conn, project="contract", visible_claim_ids=claims)
        contested_sources = {tuple(sorted(item["source_ids"])) for item in decisions["contested"]}
        self.assertIn(tuple(sorted((lee, lee_us))), contested_sources)
        self.assertNotIn(tuple(sorted((lee, iowa))), contested_sources)
        self.assertGreaterEqual(len(decisions["ambiguous_homonym"]), 1)

    def test_multi_entity_source_binds_admin_regions_and_attributes_separately(self):
        a = self.source(
            "multi-a.txt",
            "Atlas quota is 30. Brookfield is a village in Ohio. The population was 1500 at the 2020 census. "
            "Springfield is a city in Illinois. The population was 114000 at the 2020 census.",
        )
        b = self.source(
            "multi-b.txt",
            "Atlas quota is 40. Brookfield is a village in Texas. The population was 5000 at the 2020 census. "
            "Springfield is a city in Illinois. The population was 120000 at the 2020 census.",
        )
        sources = compiler._sources(self.conn, "contract", None)
        spans = compiler._spans(self.conn, sources)
        compiled = compiler.build_compiled("contract", spans, sources)
        den._snapshot_rows(self.conn, "contract", [compiled])
        claims = {row["claim_id"]: row for row in compiled["claims"]}
        decisions = memory_conflicts.find_claim_conflicts(self.conn, project="contract", visible_claim_ids=claims)
        contested_preds = {
            claims[item["claim_ids"][0]]["predicate_key"]
            for item in decisions["contested"]
            if tuple(sorted(item["source_ids"])) == tuple(sorted((a, b)))
        }
        # Atlas quota (30 vs 40) and Springfield, Illinois population (114000 vs 120000) conflict,
        # while Brookfield (Ohio vs Texas) is kept as an ambiguous homonym.
        self.assertIn("quota", contested_preds)
        self.assertIn("population", contested_preds)
        contested_entities = {
            claims[item["claim_ids"][0]]["subject_entity_id"]
            for item in decisions["contested"]
        }
        entities = {row["entity_id"]: row for row in compiled["entities"]}
        contested_names = {entities[eid]["canonical_name"] for eid in contested_entities}
        self.assertIn("Atlas", contested_names)
        self.assertIn("Springfield", contested_names)
        self.assertNotIn("Brookfield", contested_names)
