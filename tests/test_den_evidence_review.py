"""RC3.2 authorization → compilation → retrieval → evidence-level review gates."""
import json
from unittest.mock import patch

from test_den_ingest_and_dirty import DENFixture
import memory_den_compile as compiler
import memory_den_query as query
import memory_nli


POP = "What is the population of Brookfield?"
TICKETS = "How many tickets per day does Atlas allow?"


def town(region, value=1500, name="Brookfield"):
    return f"{name} is a village in {region}. The population was {value} at the 2020 census."


def tickets(value):
    return f"Atlas allows a maximum of {value} tickets per day."


class EvidenceReview(DENFixture):
    def setUp(self):
        super().setUp()
        self.scored = []

        def scorer(pairs):
            self.scored.extend(pairs)
            # Adversarial model. Scope, identity and typed facts must be decided before scoring.
            return [dict(neutral=.01, entailment=.01, contradiction=.98) for _ in pairs]

        self.model = memory_nli.LocalNLI(scorer=scorer)

    def compare(self, question, *texts):
        for i, text in enumerate(texts):
            self.source(f"doc{i}.txt", text)
        self.built = compiler.operation(self.mcp, {}, project="contract", agent="codex", local=True)
        return self.ask(question)

    def ask(self, question):
        with patch.object(memory_nli, "runtime", return_value=self.model):
            self.answer = query.query(self.conn, self.mcp, question, project="contract",
                                      agent="codex", review_conflicts=True)
        self.verified = [c["statement"] for c in self.answer["verified_conclusions"]]
        return self.answer["conflict_review"]

    def check_tickets(self, review):
        self.assertEqual("review_required", review["status"])
        self.assertEqual(["nli_span"], [p["method"] for p in review["pairs"]])
        self.assertEqual({tickets(30), tickets(40)}, {s for pair in self.scored for s in pair})
        self.assertFalse(self.verified)

    def test_d0_ticket_control(self):
        self.check_tickets(self.compare(TICKETS, tickets(30), tickets(40)))

    def test_d1_irrelevant_agreement_in_same_span(self):
        self.check_tickets(self.compare(TICKETS, tickets(30) + " Beta quota is 20.",
                                      tickets(40) + " Beta quota is 20."))

    def test_d1_homonym_and_reversed_order(self):
        self.check_tickets(self.compare(TICKETS, town("Texas") + " " + tickets(40),
                                      town("Ohio") + " " + tickets(30)))

    def test_d2_unrelated_conflict(self):
        review = self.compare("What is Atlas quota?", "Atlas quota is 30. Beta budget is 20.",
                             "Atlas quota is 30. Beta budget is 40.")
        self.assertGreater(self.built["contested_pairs"], 0)
        self.assertFalse(review["pairs"])
        self.assertEqual({"Atlas quota is 30."}, set(self.verified))
        self.assertFalse(self.scored)
        self.assertEqual(["slot"], [p["method"] for p in self.ask("What is Beta budget?")["pairs"]])
        self.assertFalse(self.verified)

    def test_d2_same_subject_different_slot_and_other_subject_same_slot(self):
        review = self.compare("What is Atlas quota?",
                              "Beta quota is 20. Atlas quota is 30. Atlas budget is 10.",
                              "Beta quota is 40. Atlas quota is 30. Atlas budget is 50.")
        self.assertFalse(review["pairs"])
        self.assertEqual({"Atlas quota is 30."}, set(self.verified))
        self.assertFalse(self.scored)

    def test_d2_chinese(self):
        review = self.compare("星云的配额是多少？", "星云配额是30。远山预算是20。", "星云配额是30。远山预算是40。")
        self.assertFalse(review["pairs"])
        self.assertEqual({"星云配额是30。"}, set(self.verified))

    def check_ambiguity(self, review):
        self.assertEqual("needs_clarification", review["status"])
        self.assertFalse(review["pairs"])
        self.assertFalse(self.verified)
        self.assertFalse(self.scored)
        item, = review["ambiguities"]
        for key in ("claim_ids", "span_ids", "entity_ids", "source_ids"):
            self.assertEqual(2, len(set(item[key])))
        self.assertEqual(2, len(self.answer["items"]))

    def test_d3_partial_region(self):
        self.check_ambiguity(self.compare(POP, town("Lee County, Iowa"), town("Iowa", 5000)))

    def test_d4_location_answer_is_not_identity_evidence(self):
        self.check_ambiguity(self.compare("Where is Brookfield located?", town("Ohio"), town("Texas")))

    def test_d5_local_qid_and_following_population(self):
        a = town("Ohio", name="Brookfield (Wikidata: Q123)")
        b = town("Oregon", 50000, "Salem (Wikidata: Q456)")
        review = self.compare(POP, a + " " + b, a)
        self.assertFalse(review["pairs"])
        self.assertEqual(0, self.built["contested_pairs"])
        rows = list(self.conn.execute("""SELECT canonical_name, identifiers_json, predicate_key, object_json
            FROM memory_claims c JOIN den_entities e ON e.entity_id=c.subject_entity_id"""))
        mapping = {(name, json.loads(ids)["external_id"], json.loads(v)["value"])
                   for name, ids, key, v in rows if key == "population"}
        self.assertEqual({("Brookfield", "Q123", 1500), ("Salem", "Q456", 50000)}, mapping)
        self.assertEqual({"The population was 1500 at the 2020 census."}, set(self.verified))

    def test_d6_distinct_explicit_countries(self):
        review = self.compare(POP, town("Victoria, Canada"), town("Victoria, Australia", 5000))
        self.assertFalse(review["pairs"])
        self.assertEqual(0, self.built["contested_pairs"])
        self.assertEqual(2, self.conn.execute("SELECT count(*) FROM den_entities").fetchone()[0])
        self.assertFalse(self.verified)
        self.assertEqual(1, len(review["ambiguities"]))

    def test_d7_country_supplied(self):
        review = self.compare(POP, town("Lee County, Iowa"), town("Lee County, Iowa, United States"))
        self.assertFalse(review["pairs"])
        self.assertEqual(0, self.built["contested_pairs"])
        self.assertTrue(self.verified)
        self.assertFalse(self.scored)

    def test_d7_only_population_conflict(self):
        review = self.compare(POP, town("Lee County, Iowa"), town("Lee County, Iowa, United States", 5000))
        self.assertEqual(["slot"], [p["method"] for p in review["pairs"]])
        self.assertEqual(1, self.built["contested_pairs"])
        self.assertFalse(self.verified)

    def test_typed_and_unstructured_pair_retains_two_distinct_windows(self):
        review = self.compare("What is Atlas quota and how many tickets per day does Atlas allow?",
                              "Atlas quota is 12. " + tickets(30), "Atlas quota is 18. " + tickets(40))
        self.assertEqual(["nli_span", "slot"], sorted(p["method"] for p in review["pairs"]))
        for pair in review["pairs"]:
            windows = pair["windows"]
            self.assertEqual(2, len(windows))
            self.assertEqual(set(pair["source_ids"]), {w["source_id"] for w in windows})
            for window in windows:
                raw, = self.conn.execute("SELECT text FROM evidence_spans WHERE span_id=?",
                                         (window["span_id"],)).fetchone()
                quote = raw[window["start"]:window["end"]]
                self.assertEqual("quota" in quote, pair["method"] == "slot")
                self.assertEqual("tickets" in quote, pair["method"] == "nli_span")

    def test_qid_resolves_conflict_even_if_different_places(self):
        name = "Brookfield (Wikidata: Q123)"
        review = self.compare(POP, town("Ohio", name=name), town("Texas", 5000, name))
        self.assertEqual(["slot"], [p["method"] for p in review["pairs"]])
        self.assertFalse(self.verified)

    def test_equal_quotes_are_bound_to_the_correct_occurrence(self):
        first = town("Ohio")
        second = town("Texas", name="Salem")
        review = self.compare(POP, first + " " + second, town("Ohio", 5000))
        pair, = review["pairs"]
        self.assertEqual(2, len(pair["windows"]))
        for window in pair["windows"]:
            raw, = self.conn.execute("SELECT text FROM evidence_spans WHERE span_id=?",
                                     (window["span_id"],)).fetchone()
            self.assertNotIn("Salem", raw[:window["start"]])

    def test_irrelevant_unstructured_residue_is_not_scored(self):
        review = self.compare("What is Atlas quota?",
                              "Atlas quota is 30. Beta allows a maximum of 30 tickets per day.",
                              "Atlas quota is 30. Beta allows a maximum of 40 tickets per day.")
        self.assertFalse(review["pairs"])
        self.assertFalse(self.scored)
        self.assertEqual({"Atlas quota is 30."}, set(self.verified))

    def test_two_unstructured_disagreements_in_one_source_pair(self):
        review = self.compare("How many tickets and exports per day does Atlas allow?",
                              tickets(30) + " Atlas permits up to 2 exports per day.",
                              tickets(40) + " Atlas permits up to 3 exports per day.")
        self.assertEqual(["nli_span", "nli_span"], [p["method"] for p in review["pairs"]])
        self.assertEqual(2, len({p["windows"][0]["start"] for p in review["pairs"]}))

    def test_verified_agreement_survives_another_dispute_in_same_span(self):
        review = self.compare("What is Atlas quota and how many tickets per day does Atlas allow?",
                              "Atlas quota is 12. " + tickets(30), "Atlas quota is 12. " + tickets(40))
        self.assertEqual(["nli_span"], [p["method"] for p in review["pairs"]])
        self.assertEqual({"Atlas quota is 12."}, set(self.verified))

    def test_explicit_region_in_question_selects_one_homonym(self):
        review = self.compare("What is the population of Brookfield in Lee County, Iowa?",
                              town("Lee County, Iowa"), town("Polk County, Iowa", 5000))
        self.assertFalse(review["pairs"])
        self.assertFalse(review["ambiguities"])
        self.assertEqual({"The population was 1500 at the 2020 census."}, set(self.verified))

    def test_omitted_country_cannot_bridge_different_countries(self):
        review = self.compare(POP, town("Victoria, Canada"), town("Victoria, Australia", 5000),
                              town("Victoria", 7800))
        self.assertEqual(3, self.conn.execute("SELECT count(*) FROM den_entities").fetchone()[0])
        self.assertEqual("needs_clarification", review["status"])
        self.assertFalse(review["pairs"])
        self.assertFalse(self.verified)

    def test_attribute_alone_does_not_reopen_an_irrelevant_subject(self):
        review = self.compare("What is Atlas quota?",
                              "Atlas quota is 30. Beta allows a quota of 20 items.",
                              "Atlas quota is 30. Beta allows a quota of 40 items.")
        self.assertFalse(review["pairs"])
        self.assertFalse(self.scored)
        self.assertEqual({"Atlas quota is 30."}, set(self.verified))

    def test_requested_name_only_present_outside_extracted_facts(self):
        review = self.compare("What is the population of Atlas?",
                              "Atlas is an old town. " + town("Ohio", 30, "Beta"),
                              "Atlas is an old town. " + town("Ohio", 40, "Beta"))
        self.assertFalse(review["pairs"])
        self.assertFalse(self.verified)
        self.assertFalse(self.scored)

    def test_expired_claim_is_not_resurrected_by_nli(self):
        self.compare("What is Atlas quota?", "Atlas quota is 30.", "Atlas quota is 40.")
        self.conn.execute("UPDATE memory_claims SET effective_to='2020-01-01' WHERE statement LIKE '%30%'")
        self.conn.commit()
        review = self.ask("What is Atlas quota?")
        self.assertFalse(review["pairs"])
        self.assertFalse(self.scored)
