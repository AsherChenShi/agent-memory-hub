"""Offline NLI cross-encoder, entailment verification, and graph-pruned conflict detection."""
from test_den_ingest_and_dirty import DENFixture

import memory_conflicts
import memory_den as den
import memory_den_compile as compiler
import memory_nli


def _mock_nli_scorer(pairs):
    out = []
    for premise, hypothesis in pairs:
        a, b = premise.casefold(), hypothesis.casefold()
        if ("terminated" in a and "launched" in b) or ("launched" in a and "terminated" in b):
            out.append({"entailment": 0.02, "neutral": 0.07, "contradiction": 0.91})
        elif ("paris" in a and "berlin" in b) or ("berlin" in a and "paris" in b):
            out.append({"entailment": 0.01, "neutral": 0.05, "contradiction": 0.94})
        elif b in a or a in b:
            out.append({"entailment": 0.95, "neutral": 0.04, "contradiction": 0.01})
        elif "unsupported" in b:
            out.append({"entailment": 0.08, "neutral": 0.85, "contradiction": 0.07})
        else:
            out.append({"entailment": 0.05, "neutral": 0.90, "contradiction": 0.05})
    return out


class LocalNLITests(DENFixture):
    def test_missing_model_falls_back_gracefully(self):
        nli = memory_nli.LocalNLI(model_path=str(self.root / "does-not-exist"))
        self.assertFalse(nli.available())
        self.assertIsNone(nli.score_pairs([("a", "b")]))
        self.assertIsNone(nli.score_entailment([("a", "b")]))
        self.assertIsNone(nli.score_contradiction_pairs([("a", "b")]))

    def test_invalid_scorer_output_falls_back_to_none(self):
        bad = memory_nli.LocalNLI(scorer=lambda pairs: [{"entailment": float("nan"), "neutral": 0.0, "contradiction": 0.0}])
        self.assertTrue(bad.available())
        self.assertIsNone(bad.score_pairs([("a", "b")]))

    def test_compile_records_entailment_score_in_den_claim_spans(self):
        self.source("tower.txt", "Alex Smith (judge) Alex Smith was born on March 3, 1980.")
        sources = compiler._sources(self.conn, "contract", None)
        spans = compiler._spans(self.conn, sources)
        nli = memory_nli.LocalNLI(scorer=_mock_nli_scorer)
        compiled = compiler.build_compiled("contract", spans, sources, nli=nli)
        self.assertTrue(compiled["claim_spans"])
        self.assertGreaterEqual(compiled["claim_spans"][0]["entailment_score"], 0.9)
        den._snapshot_rows(self.conn, "contract", [compiled])
        stored = self.conn.execute("SELECT entailment_score FROM den_claim_spans").fetchone()[0]
        self.assertGreaterEqual(stored, 0.9)

    def test_nli_span_conflicts_detect_paraphrase_contradiction_and_guard_homonyms(self):
        s1 = self.source("a.txt", "Project Apollo was permanently terminated at the end of 2024.")
        s2 = self.source("b.txt", "Project Apollo was successfully launched in early 2025.")
        s3 = self.source("c.txt", "Project Apollo was led by Alice Chen.")
        # Superseded revision should NOT be flagged as an unexplained conflict.
        s4 = self.source("d.txt", "Project Apollo was permanently terminated at the end of 2024.",
                         supersedes=s2)
        # Homonym qualifiers should be guarded even if texts look contradictory.
        self.source("h1.txt", "Alex Smith (judge) works in Paris.")
        self.source("h2.txt", "Alex Smith (footballer) works in Berlin.")

        nli = memory_nli.LocalNLI(scorer=_mock_nli_scorer)
        conflicts = memory_conflicts.find_nli_span_conflicts(
            self.conn,
            project="contract",
            query="What is the status of Project Apollo?",
            nli=nli,
        )
        pairs = {tuple(sorted(item["source_ids"])) for item in conflicts}
        self.assertIn(tuple(sorted((s1, s2))), pairs)
        self.assertNotIn(tuple(sorted((s1, s3))), pairs)
        self.assertNotIn(tuple(sorted((s2, s4))), pairs)
        # Ensure homonym pair h1/h2 was filtered out by incompatible qualifiers.
        self.assertEqual(len(pairs), 1)
