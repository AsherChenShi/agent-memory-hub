"""Source diversity, canonical spans, and structured conflict boundaries."""
import json

from test_den_ingest_and_dirty import DENFixture

import memory_conflicts
import memory_den as den
import memory_den_compile as compiler
import memory_den_query as query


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
