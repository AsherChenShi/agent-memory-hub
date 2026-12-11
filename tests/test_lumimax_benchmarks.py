"""Checks for public data mapping, retrieval scoring and isolated search."""
import sqlite3
import sys
import unittest
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import evaluate_lumimax_benchmarks as bench
from public_benchmark_data import Downloads, Source, compact, stratified, wiki_title


class CountingModel:
    def __init__(self):
        self.requests = Counter()

    def available(self):
        return True

    def embed(self, texts, kind):
        for text in texts:
            self.requests[kind, text] += 1
        return [[1.0] + [0.0] * 383 for _ in texts]


class MappingTests(unittest.TestCase):
    def test_window_offsets_and_source_id(self):
        source = Source("article:one", "Title", " ".join(f"word{i}" for i in range(330)))
        cards = list(bench.make_cards([source], True).values())
        self.assertEqual(len(cards), 3)
        self.assertEqual({card.source for card in cards}, {source.id})
        self.assertEqual(cards[0].start, 0)
        self.assertLess(cards[1].start, cards[0].end)
        self.assertEqual(cards[-1].end, len(source.text))
        for card in cards:
            self.assertEqual(card.text, source.text[card.start:card.end])

    def test_needle_coordinates_at_ends_and_interior(self):
        base = "Opening words. " + "Filler text. " * 230 + "End."
        needle = "An animal sleeps in Botany Bay."
        for depth in (0, 20, 40, 100):
            with self.subTest(depth=depth):
                text, start, end, offset = bench.insert_needle(base, needle, depth)
                self.assertEqual(text[start:end], needle)
                source = Source("book", "Excerpt", text)
                cards = list(bench.needle_cards(source, base, (start, end), offset).values())
                covering = [card for card in cards if card.start <= start and end <= card.end]
                self.assertTrue(covering)
                for card in cards:
                    self.assertEqual(card.text, text[card.start:card.end])
                self.assertEqual(bench.needle_metrics(covering, start, end, False)["Recall@1"], 1)
                whole = list(bench.make_cards([source], False).values())
                self.assertEqual(bench.needle_metrics(whole, start, end, True)["Recall@1"],
                                 float(end <= bench.WHOLE_VISIBLE))

    def test_seeded_strata_cover_small_group_and_support_all_rows(self):
        rows = [(i, "minor" if i == 9 else "major") for i in range(10)]

        def classify(row):
            return row[1]

        sample = stratified(rows, classify, 4, 42)
        self.assertEqual(sample, stratified(rows, classify, 4, 42))
        self.assertEqual(len(set(sample)), 4)
        self.assertIn((9, "minor"), sample)
        self.assertCountEqual(stratified(rows, classify, 0, 42), rows)

    def test_wiki_title_normalization(self):
        self.assertEqual(wiki_title("https://en.wikipedia.org/wiki/Bronc%C3%B3#Names"), "Broncó")
        self.assertEqual(wiki_title("https://en.wikipedia.org/w/index.php?title=A_B&redirect=no"), "A B")
        self.assertEqual(wiki_title("https://other.example/wiki/A"), "")

    def test_offline_data_uses_cached_file_only(self):
        with TemporaryDirectory() as temp, patch("public_benchmark_data.fetch") as fetch:
            root = Path(temp)
            (root / "dataset.txt").write_text("official input", encoding="utf-8")
            downloads = Downloads(root, offline=True)
            self.assertEqual(downloads.data("dataset.txt", "https://example.com/data"), "official input")
            self.assertEqual(downloads.manifest["dataset.txt"]["bytes"], 14)
            with self.assertRaises(FileNotFoundError):
                downloads.data("missing.txt", "https://example.com/missing")
            fetch.assert_not_called()

    def test_den_vector_reuse_matches_exact_prefix_and_body(self):
        with TemporaryDirectory() as temp, closing(sqlite3.connect(":memory:")) as conn:
            source = Source("a", "Title", "Public policy requires written approval.")
            metadata, spans = bench.memory_den_ingest.prepare_document(
                bench.DEN_PROJECT, source.id, source.title, source.text, visibility="public")
            bench.memory_den.init_den_schema(conn)
            bench.memory_den.replace_source(conn, metadata, spans)
            self.assertEqual(bench.memory_embeddings.sync_span_embeddings(conn, CountingModel())["computed"], 1)
            conn.commit()
            previous = Path(temp) / "benchmark.sqlite"
            with closing(sqlite3.connect(previous)) as backup:
                conn.backup(backup)

            conn.execute("DELETE FROM evidence_span_embeddings")
            self.assertEqual(bench.reuse_den_vectors(conn, [previous]), 1)
            self.assertEqual(bench.reuse_den_vectors(conn, [previous]), 0)
            conn.execute("DELETE FROM evidence_span_embeddings")
            conn.execute("UPDATE evidence_spans SET contextual_prefix = 'New title'")
            self.assertEqual(bench.reuse_den_vectors(conn, [previous]), 0)


class ScoringTests(unittest.TestCase):
    @staticmethod
    def card(ident, source, text, title="Title"):
        return bench.Card(ident, source, title, text, 0, len(text))

    def test_gold_metrics_deduplicate_and_respect_rank_cutoff(self):
        matches = [set(), {"A"}, {"A"}, *[set()] * 7, {"B"}]
        self.assertEqual(bench.metrics(matches, {"A", "B"}), (0, 0.5, 0.5))
        self.assertEqual(bench.metrics(matches, {"A", "B"}, 11), (1, 1, 0.5))
        with self.assertRaises(ValueError):
            bench.metrics(matches, set())

    def test_multihop_substring_and_source_grounding(self):
        gold = [("one", compact("A gold fact")), ("two", compact("Second gold fact"))]
        ranking = [self.card("1", "other", "A gold fact"), self.card("2", "one", "A gold\nfact.")]
        scores = bench.multi_metrics(ranking, gold)
        self.assertEqual(scores["Official Hits@10"], 1)
        self.assertEqual(scores["MRR@10"], 1)
        self.assertEqual(scores["Source-Verified MRR@10"], 0.5)
        self.assertEqual(scores["All-Evidence Hit@10"], 0)
        self.assertEqual(scores["Evidence Recall@10"], 0.5)
        second = self.card("3", "two", "Second gold fact")
        self.assertEqual(bench.multi_metrics(ranking + [second], gold)["All-Evidence Hit@10"], 1)

    def test_hop_fusion_deduplicates_cards_and_preserves_best_source(self):
        card_a = self.card("a1", "a", "Text A")
        same_page = self.card("a2", "a", "Other A")
        card_b = self.card("b", "b", "Text B")
        card_c = self.card("c", "c", "Text C")
        ranking = bench.merge_hops([[card_a, same_page, card_b], [card_c, same_page]], k=3)
        self.assertEqual(ranking, [card_a, card_b, card_c])

    def test_bridge_uses_received_cards_and_stops_at_budget(self):
        first = self.card("a", "a", "Its curator worked at the City Museum.")
        second = self.card("b", "b", "The first curator was Graham Peters.", title="City Museum")
        seen = []

        def retrieve(query):
            seen.append(query)
            return [second]

        sources = [Source("b", "City Museum", "Text"), Source("c", "Unseen Title", "Text")]
        merged, trace = bench.iterate_search("Who was the curator?", [first], retrieve,
                                             bench.title_index(sources), max_hops=3)
        self.assertEqual({card.source for card in merged}, {"a", "b"})
        self.assertEqual(len(trace), 3)
        self.assertTrue(seen[0].startswith("City Museum "))
        self.assertTrue(seen[1].startswith("Graham Peters "))
        self.assertTrue(all("Unseen Title" not in query for query in seen))

    def test_conflict_reference_keeps_ambiguity_noise_and_same_answers_negative(self):
        docs = {"a": {"type": "correct", "answer": "One."},
                "b": {"type": "correct", "answer": "Two"},
                "c": {"type": "misinfo", "answer": "ONE"},
                "d": {"type": "noise", "answer": "unknown"}}
        gold, correct, misinfo, pairs = bench.ram_labels(docs, [" One ", "Two"])
        self.assertEqual(gold, {"one", "two"})
        self.assertEqual(set(correct), {"a", "b"})
        self.assertEqual(set(misinfo), {"c"})
        self.assertEqual(pairs, {("b", "c")})
        self.assertEqual(bench.conflict_score(bench.pair_set(docs), pairs),
                         {"true_positive": 1, "predicted": 6, "reference": 1})

    def test_ramdocs_unanswerable_from_supplied_documents_is_a_miss(self):
        docs = {"noise": {"type": "noise", "answer": "unknown"}}
        gold, correct, misinfo, _ = bench.ram_labels(docs, ["Missing answer"])
        ranking = [self.card("a", "noise", "Unrelated evidence.")]
        scores = bench.ram_retrieval_metrics(ranking, docs, gold, correct, misinfo)
        self.assertEqual(scores["Gold Multi-Source Recall@10"], 0)
        self.assertEqual(scores["Correct Doc Recall@10"], 0)
        self.assertEqual(scores["Pollution@10"], 1)

    def test_native_modes_share_one_index_and_one_passage_batch(self):
        model = CountingModel()
        cards = bench.make_cards([Source("a", "Mars", "Mars has an orange surface."),
                                  Source("b", "Venus", "Venus has a thick atmosphere.")], True)
        with ExitStack() as stack:
            sync = stack.enter_context(patch.object(bench.memory_embeddings, "sync", wraps=bench.memory_embeddings.sync))
            mcp = stack.enter_context(bench.sandbox(cards, model))
            vault = mcp.ROOT
            self.assertNotEqual(vault, bench.ROOT)
            note = next((vault / "wiki/benchmarks").glob("*.md"))
            metadata, _ = mcp.split_frontmatter(note.read_text())
            self.assertEqual(metadata["source_doc_id"], cards[note.stem].source)
            for mode in ("lexical", "hybrid", "hybrid"):
                self.assertEqual(bench.search(mcp, cards, "Mars", mode)[0].source, "a")
        self.assertFalse(vault.exists())
        self.assertEqual(sync.call_count, 1)
        self.assertEqual([count for (kind, _), count in model.requests.items() if kind == "passage"], [1, 1])


if __name__ == "__main__":
    unittest.main()
