"""Offline adapter, retrieval, cache and CLI regressions for the public benchmark."""

from collections.abc import Mapping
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


class IndexSource(Mapping):
    """Fail if an indexing adapter reaches for anything outside its source fields."""

    def __init__(self, **fields):
        self.fields = fields

    def __getitem__(self, key):
        if key not in self.fields:
            raise AssertionError(f"Unexpected indexing input field {key!r}")
        return self.fields[key]

    def __iter__(self):
        return iter(self.fields)

    def __len__(self):
        return len(self.fields)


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
        source = IndexSource(
            conversation=IndexSource(**{
                key: [IndexSource(dia_id=turn["dia_id"]) for turn in value] if isinstance(value, list) else value
                for key, value in row["conversation"].items()
            }),
            session_summary=row["session_summary"],
            observation=row["observation"],
        )
        self.assertEqual((docs, dialogs), benchmark.locomo_documents(source))
        self.assertEqual({}, benchmark.session_context_summary(docs))
        self.assertEqual(len(docs), 4)
        self.assertEqual(dialogs, {"D1:1": "session_1", "D2:1": "session_2"})
        questions = list(benchmark.locomo_questions(row, dialogs, max(doc.recorded for doc in docs)))
        self.assertEqual(len(questions), 4)
        self.assertEqual(questions[1].gold, {"session_1", "session_2"})
        self.assertEqual(questions[2].as_of, "2024-01-03")
        self.assertEqual(benchmark.score(questions[2], ["session_2", "session_1"])["temporal_recall_at_5"], 1.0)
        self.assertFalse(questions[3].gold)

    def test_governed_locomo_indexes_attributed_dialogue_and_excludes_future_sessions(self):
        _, rows = benchmark.synthetic_data()
        row = rows[0]
        row["conversation"]["session_1"][0]["text"] = "I painted a glockenspiel."
        row["conversation"]["session_2"][0]["text"] = "I painted several glockenspiels."
        source = IndexSource(
            conversation=IndexSource(**{
                key: [IndexSource(dia_id=turn["dia_id"], speaker=turn["speaker"], text=turn["text"])
                      for turn in value] if isinstance(value, list) else value
                for key, value in row["conversation"].items()
            }),
            session_summary=row["session_summary"],
            observation=row["observation"],
        )
        docs, dialogs = benchmark.locomo_documents(source, include_dialogs=True)
        self.assertEqual(len(docs), 6)
        self.assertEqual(dialogs, {"D1:1": "session_1", "D2:1": "session_2"})
        old, = (doc for doc in docs if doc.id == "s001-d-000")
        self.assertEqual((old.speaker, old.body), ("Speaker A", "Speaker A: I painted a glockenspiel."))
        metadata = benchmark.governed_metadata(docs)
        early, dates = benchmark.vault_rankings(docs, [
            ("glockenspiels", "2024-01-03"), ("8 January 2024", "2024-01-08"),
        ], metadata=metadata, aggregate_sessions=True)
        self.assertEqual(early[0], old.id)
        self.assertTrue(all(ident.startswith("s001-") for ident in early))
        sessions = {doc.id: doc.session for doc in docs}
        self.assertEqual([sessions[ident] for ident in dates], ["session_2", "session_1"])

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

    def test_indexing_and_multiclause_chain_work_with_only_source_fields(self):
        texts = (
            "I've been unpacking and meeting neighbors. By the way, I live in Cedar Bay; it's quiet.",
            "What if I moved to Pines? Actually, I moved to Birch Point, and I like it here.",
            "By the way, I now live in Maple Hill. I'm hoping to move to Oak Bay one day.",
        )
        row = IndexSource(
            haystack_dates=[f"2024/01/0{date} (Mon) 09:00" for date in (1, 3, 5)],
            haystack_session_ids=["early", "middle", "late"],
            haystack_sessions=[[IndexSource(role="user", content=text)] for text in texts],
        )
        docs = benchmark.longmemeval_documents(row)
        meta = benchmark.governed_metadata(list(reversed(docs)))
        self.assertEqual(len({item["topic_key"] for item in meta.values()}), 1)
        old, middle, current = (meta[doc.id] for doc in docs)
        self.assertEqual([old["status"], middle["status"]], ["superseded", "superseded"])
        self.assertEqual([old["superseded_by"], middle["superseded_by"]], [docs[1].id, docs[2].id])
        self.assertEqual([middle["supersedes"], current["supersedes"]], [[docs[0].id], [docs[1].id]])
        self.assertEqual([old["valid_until"], middle["valid_until"]], ["2024-01-02", "2024-01-04"])
        self.assertEqual([middle["approved_at"], current["approved_at"]], ["2024-01-03", "2024-01-05"])
        self.assertNotIn("status", current)
        rankings = benchmark.vault_rankings(docs, [
            ("live moved", "2024-01-02"), ("live moved", "2024-01-03"), ("live moved", "2024-01-06"),
        ], metadata=meta)
        self.assertEqual(rankings, [[doc.id] for doc in docs])
        same_session = benchmark.governed_metadata([docs[0], replace(docs[1], session=docs[0].session)])
        self.assertTrue(all("status" not in item for item in same_session.values()))

    def test_state_domains_normalize_values_and_keep_distinct_subjects(self):
        def facts(body, speaker="I"):
            return dict(benchmark.state_facts(benchmark.Document("example", "session", datetime(2024, 1, 1),
                                                                  body, speaker)))

        for texts, slot, values in (
            (("I live in Cedar Bay.", "I moved to Birch Point."), "residence", ["cedar bay", "birch point"]),
            (("My neighbor Rachel moved to Cedar Bay.", "Rachel lives in Birch Point."),
             "residence", ["cedar bay", "birch point"]),
            (("My mother moved back to Cedar Bay.", "My mom is living in Birch Point."),
             "residence", ["cedar bay", "birch point"]),
            (("I work at Cedar Labs.", "I started working for Birch Works."), "employer", ["cedar labs", "birch works"]),
            (("My job title is Engineer.", "I got promoted to Team Lead."), "job-title", ["engineer", "team lead"]),
            (("I set a personal best time in a 5K run with a time of 27:12.",
              "I finished a 5 km run with a personal best of 26 minutes and 30 seconds."),
             "personal-best", ["1632", "1590"]),
            (("My target time for the 10K is 50:00.", "My goal time for the 10K is 49 minutes."),
             "target-time", ["3000", "2940"]),
            (("I've been doing yoga twice a week.", "I practice yoga three times per week."), "frequency", ["2", "3"]),
            (("I've tried four different cafes so far.", "I've tried 5 cafes so far."), "cumulative-count", ["4", "5"]),
            (("I've visited 12 museums.", "I visited thirteen museums."), "cumulative-count", ["12", "13"]),
            (("I got pre-approved for $350,000.", "I'm pre-approved for a mortgage up to $400,000.00."),
             "loan-preapproval", ["350000", "400000"]),
            (("My budget is $300.", "My current budget is $400."), "budget", ["300", "400"]),
            (("I'm using a new grocery list app called Meal Map.", "I switched to List Pad as my grocery list app."),
             "adopted-tool", ["meal map", "list pad"]),
            (("My active project is Beacon.", "My new project name is Relay."), "project-name", ["beacon", "relay"]),
            (("My favorite tea is Earl Grey.", "My favourite tea is mint."), "favorite", ["earl grey", "mint"]),
            (("I have 1,400 followers.", "I now have 1500 followers."), "current-count", ["1400", "1500"]),
        ):
            with self.subTest(slot=slot, old=texts[0]):
                old, new = (facts(text) for text in texts)
                self.assertEqual(old.keys(), new.keys())
                self.assertEqual(len(old), 1)
                self.assertTrue(next(iter(old)).startswith(slot + ":"))
                self.assertEqual([*old.values(), *new.values()], values)
        owners = ("I live in Cedar Bay.", "My mom lives in Cedar Bay.", "My friend Rachel lives in Cedar Bay.")
        self.assertEqual(len(set().union(*(facts(text) for text in owners))), 3)
        self.assertEqual(len(set(facts(owners[0])) | set(facts(owners[0], "Speaker A"))), 2)
        self.assertEqual(facts("If I move to Cedar Bay, I work at Cedar Labs. Where do I live? "
                               "I'm not working for Birch Works. I'm hoping to do yoga twice a week. "
                               "She moved to Cedar Bay. My mom is using the same grocery list app as me."), {})

    def test_mixed_turn_remains_available_until_all_extracted_states_are_replaced(self):
        docs = [
            benchmark.Document("old", "first", datetime(2024, 1, 1),
                               "I live in Cedar Bay, and I do yoga twice a week.", "I"),
            benchmark.Document("move", "second", datetime(2024, 1, 3), "I moved to Birch Point.", "I"),
            benchmark.Document("exercise", "third", datetime(2024, 1, 5), "I do yoga three times a week.", "I"),
        ]
        meta = benchmark.governed_metadata(docs)
        self.assertEqual(len(meta["old"]["topic_keys"]), 2)
        self.assertEqual(meta["old"]["valid_until"], "2024-01-04")
        self.assertEqual(meta["old"]["superseded_by"], "exercise")
        self.assertEqual(meta["exercise"]["supersedes"], ["old"])
        self.assertEqual(benchmark.vault_rankings(docs, [
            ("yoga times", "2024-01-04"), ("yoga times", "2024-01-05"),
        ], metadata=meta), [["old"], ["exercise"]])

    def test_conversation_context_and_mutation_use_only_index_source_fields(self):
        row = IndexSource(
            haystack_dates=["2024/01/01 (Mon) 09:00", "2024/01/03 (Wed) 09:00", "2024/01/05 (Fri) 09:00"],
            haystack_session_ids=["early", "late", "neutral"],
            haystack_sessions=[
                [IndexSource(role="user", content="My kiln temperature setting was low.")],
                [IndexSource(role="user", content="I checked the kiln temperature setting."),
                 IndexSource(role="assistant", content="Did the kiln temperature setting work?"),
                 IndexSource(role="user", content="I changed it to medium."),
                 IndexSource(role="assistant", content="That sounds suitable. " + "!" * 160 + "extraneous")],
                [IndexSource(role="user", content="Have you changed the kiln temperature setting?")],
            ],
        )
        docs = benchmark.longmemeval_documents(row)
        old, _, _, new, _, question = docs
        summary = benchmark.session_context_summary(list(reversed(docs)))
        self.assertIn("kiln temperature setting low", summary[old.id])
        self.assertIn("kiln temperature setting", summary[question.id])
        self.assertIn("set", summary[new.id].split())
        self.assertIn("kiln temperature setting", summary[new.id])
        self.assertIn("suitable", summary[new.id])
        self.assertNotIn("extraneous", summary[new.id])
        meta = benchmark.governed_metadata(docs)
        self.assertEqual((new.id, "2024-01-02"), (meta[old.id]["superseded_by"], meta[old.id]["valid_until"]))
        self.assertIn(old.id, meta[new.id]["supersedes"])
        self.assertNotIn("superseded_by", meta[question.id])
        old_rank, current_rank, span_rank = benchmark.vault_rankings(docs, [
            ("kiln temperature setting", "2024-01-02"),
            ("medium kiln temperature setting", "2024-01-05"),
            ("How long between changes to the kiln temperature setting?", "2024-01-05"),
        ], metadata=meta)
        self.assertEqual([old.id], old_rank)
        self.assertIn(new.id, current_rank)
        self.assertNotIn(old.id, current_rank)
        self.assertIn(old.id, span_rank)
        self.assertIn(new.id, span_rank)

    def test_scalar_mutation_respects_sessions_dates_and_question_only_turns(self):
        old = benchmark.Document("a", "first", datetime(2024, 1, 1), "The kiln temperature setting is 300.", "I")
        new = benchmark.Document("b", "second", datetime(2024, 1, 2), "The kiln temperature setting is 325.", "I")
        self.assertEqual("b", benchmark.governed_metadata([old, new])["a"]["superseded_by"])
        for other in (replace(new, session=old.session), replace(new, recorded=old.recorded),
                      replace(new, body="Is the kiln temperature setting 325?"), replace(new, speaker=""),
                      replace(new, body=old.body)):
            self.assertNotIn("status", benchmark.governed_metadata([old, other])["a"])

    def test_implicit_mutation_requires_concrete_assertions_and_shared_topic(self):
        old = benchmark.Document("a", "early", datetime(2024, 1, 1),
                                 "My workshop clay storage rack held 12 bins.", "I")
        updated = benchmark.Document("b", "later", datetime(2024, 1, 2),
                                     "I recently bought a workshop clay storage rack with 18 bins.", "I")
        self.assertEqual("b", benchmark.governed_metadata([old, updated])["a"]["superseded_by"])
        unrelated = replace(updated, body="I recently bought a reading chair with 3 cushions.")
        self.assertNotIn("superseded_by", benchmark.governed_metadata([old, unrelated])["a"])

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
