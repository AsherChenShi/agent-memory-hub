"""Offline adapter, retrieval, cache and CLI regressions for the public benchmark."""

from dataclasses import replace
from datetime import datetime
from io import BytesIO
import json
from pathlib import Path
from subprocess import check_output
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import evaluate_public_benchmarks as benchmark


class PublicBenchmarksTest(unittest.TestCase):
    def test_offline_smoke_and_stale_contamination(self):
        result = benchmark.run_benchmark()
        self.assertEqual(result["mode"], "synthetic")
        self.assertEqual(result["sha256"], {})
        updates = result["longmemeval"]["subsets"]["knowledge-update"]
        self.assertEqual(updates["scored"], 1)
        self.assertEqual(updates["baseline"]["stale_contamination_at_5"], 1.0)
        self.assertEqual(updates["governed"]["stale_contamination_at_5"], 0.0)
        self.assertEqual(updates["governed"]["hit_at_1"], 1.0)
        self.assertEqual(set(result["locomo"]["subsets"]), {"single-hop", "multi-hop", "temporal"})

    def test_longmemeval_adapter_separates_labels_from_index_documents(self):
        rows, _ = benchmark.synthetic_data()
        row = rows[0]
        for key in ("haystack_dates", "haystack_session_ids", "haystack_sessions"):
            row[key].reverse()
        docs = benchmark.longmemeval_documents(row)
        question = benchmark.longmemeval_question(row, docs)
        self.assertEqual(question.gold, {"s000-t000"})
        self.assertEqual(question.stale, {"s001-t000"})
        self.assertEqual(question.as_of, "2024-01-10")
        old = benchmark.governed_metadata(docs)["s001-t000"]
        self.assertEqual(old["valid_until"], "2024-01-07")
        self.assertEqual(old["superseded_by"], "s000-t000")
        row["answer"] = 15
        row["answer_session_ids"] = []
        row["haystack_sessions"][0][0]["has_answer"] = False
        self.assertEqual(docs, benchmark.longmemeval_documents(row))
        self.assertFalse(benchmark.longmemeval_question(row, docs).gold)
        row["haystack_dates"].pop()
        with self.assertRaisesRegex(ValueError, "different lengths"):
            benchmark.longmemeval_documents(row)

    def test_locomo_adapter_maps_dialogs_and_excludes_unscorable_qa(self):
        _, rows = benchmark.synthetic_data()
        row = rows[0]
        row["qa"][1]["evidence"] = ["D1:1; D2:1", "D99:1"]
        row["qa"].append({"question": "Unmapped?", "category": 3, "evidence": ["D99:1"]})
        row["qa"].append({"question": "Adversarial?", "category": 5, "evidence": ["D1:1"]})
        docs, dialogs = benchmark.locomo_documents(row)
        self.assertEqual(len(docs), 4)
        self.assertEqual(dialogs, {"D1:1": "session_1", "D2:1": "session_2"})
        questions = list(benchmark.locomo_questions(row, dialogs, max(doc.recorded for doc in docs)))
        self.assertEqual(len(questions), 4)
        self.assertEqual(questions[1].gold, {"session_1", "session_2"})
        self.assertEqual(questions[2].as_of, "2024-01-03")
        self.assertEqual(benchmark.score(questions[2], ["session_2", "session_1"])["temporal_recall_at_5"], 1.0)
        self.assertFalse(questions[3].gold)

    def test_historical_lookup_recovers_old_note_and_excludes_future_note(self):
        rows, _ = benchmark.synthetic_data()
        docs = benchmark.longmemeval_documents(rows[0])
        queries = [("I live moved", "2024-01-03"), ("I live moved", "2024-01-10")]
        self.assertEqual(benchmark.vault_rankings(docs, queries, metadata=benchmark.governed_metadata(docs)), [
            ["s000-t000"], ["s001-t000"],
        ])
        same_day = [docs[0], replace(docs[1], recorded=datetime(2024, 1, 2, 11))]
        meta = benchmark.governed_metadata(same_day)
        self.assertEqual(meta[docs[0].id]["topic_key"], meta[docs[1].id]["topic_key"])
        self.assertTrue(all("status" not in item for item in meta.values()))

    def test_cli_emits_json_without_accessing_cache(self):
        with TemporaryDirectory() as directory:
            missing_cache = Path(directory) / "unused"
            output = check_output([
                sys.executable, "-B", str(ROOT / "scripts/evaluate_public_benchmarks.py"),
                "--json", "--cache-dir", str(missing_cache),
            ], text=True)
            self.assertFalse(missing_cache.exists())
        result = json.loads(output)
        self.assertEqual(result["mode"], "synthetic")
        self.assertEqual(result["locomo"]["subsets"]["temporal"]["governed"]["temporal_recall_at_5"], 1.0)

    def test_cache_refresh_reuses_download_and_keeps_last_valid_copy(self):
        with TemporaryDirectory() as directory:
            cache = Path(directory)
            name = "locomo10.json"
            with patch.object(benchmark, "urlopen", return_value=BytesIO(b'[{"sample_id":"fixture"}]')) as request:
                original = benchmark.load_dataset(cache, name)
                self.assertEqual(benchmark.load_dataset(cache, name), original)
                request.assert_called_once_with(benchmark.DATASETS[name], timeout=60)
            with patch.object(benchmark, "urlopen", return_value=BytesIO(b"<html>invalid</html>")):
                with self.assertRaises(ValueError):
                    benchmark.load_dataset(cache, name, force=True)
            self.assertEqual(list(cache.iterdir()), [cache / name])
            self.assertEqual(benchmark.load_dataset(cache, name), original)
            with patch.object(benchmark, "urlopen", return_value=BytesIO(b'[{"sample_id":"replaced"}]')):
                self.assertNotEqual(benchmark.load_dataset(cache, name, force=True), original)

    def test_index_walk_ignores_cached_dataset_material(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cached = root / "evals/datasets/cache"
            cached.mkdir(parents=True)
            (cached / "sample.md").write_text("# Synthetic cache content", encoding="utf-8")
            (root / "fixture.md").write_text("# Synthetic vault note", encoding="utf-8")
            mcp = benchmark.load_mcp(root)
            self.assertEqual(list(mcp.iter_indexable_files()), [root / "fixture.md"])


if __name__ == "__main__":
    unittest.main()
