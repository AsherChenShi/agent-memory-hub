"""Offline, synthetic regression tests for the three relation arms."""
import copy
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import memory_relation_judge as judge


QUESTION = "Atlas 限额？"


def span(name, text, source=None):
    return dict(span_id=name, source_id=source or "src-" + name, text=text,
                revision=sha256((source or "src-" + name).encode()).hexdigest())


ROWS = [span("b", "Atlas 40. Beta 9."), span("a", "Atlas 30. Beta 7.")]


def response(request):
    refs = [{k: row[k] for k in ("span_id", "source_id", "revision", "quote_hash")}
            for row in request["evidence"][:2]]
    return dict(input_hash=request["input_hash"], decisions=[dict(
        relation="conflict", same_subject=True, time_scope="overlap",
        review_required=True, evidence=[dict(ref, start=0, end=9) for ref in refs])])


class Protocol(unittest.TestCase):
    def setUp(self):
        self.request = judge.build_request(QUESTION, ROWS)
        self.response = response(self.request)

    def test_canonical_input_stable_across_arms_and_order(self):
        for arm in "ABC":
            request = judge.build_request(QUESTION, ROWS[::-1], arm=arm)
            self.assertEqual(request, self.request)
            result = judge.judge(QUESTION, ROWS, arm=arm)
            self.assertEqual(result["input_hash"], request["input_hash"])
            self.assertEqual(result["status"], "ok" if arm == "A" else "unavailable")
            self.assertEqual(result["telemetry"]["calls"], 0)
            self.assertEqual([r["span_id"] for r in result["candidates"]], ["a", "b"])
            self.assertNotIn("Atlas", repr(result))
        altered = copy.deepcopy(ROWS)
        altered[0]["text"] += " "
        self.assertNotEqual(judge.build_request(QUESTION, altered)["input_hash"], self.request["input_hash"])
        self.assertNotEqual(judge.build_request("Beta?", ROWS)["input_hash"], self.request["input_hash"])

    def test_unicode_offsets_and_multiple_facts_per_pair(self):
        rows = [span("a", "💡甲 31 乙 5"), span("b", "💡甲 30 乙 6")]
        pairs = [dict(span_ids=["a", "b"], source_ids=["src-a", "src-b"],
                      ranges=[[0, 5], [0, 5]], method="slot"),
                 dict(source_ids=["src-b", "src-a"], ranges=[[6, 9], [6, 9]], relation="insufficient")]
        result = judge.judge(QUESTION, rows, pairs=pairs)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["review_required"])
        first, second = result["decisions"]
        self.assertEqual(first["evidence"][0]["excerpt_sha256"], sha256("💡甲 31".encode()).hexdigest())
        self.assertEqual(first["relation"], "conflict")
        self.assertEqual(second["span_ids"], ["b", "a"])
        self.assertTrue(second["review_required"])
        self.assertIsNone(second["same_subject"])

    def test_rule_pairs_must_be_unambiguous_and_in_scope(self):
        rows = ROWS + [span("c", "Beta 42", "src-a")]
        for pair in [dict(source_ids=["src-b", "src-a"]),
                     dict(span_ids=["a", "x"]),
                     dict(span_ids=["a", "b"], source_ids=["src-b", "src-a"]),
                     dict(span_ids=["a", "a"]),
                     dict(span_ids=["a", "b"], ranges=[[True, 2], [0, 2]])]:
            result = judge.judge(QUESTION, rows, pairs=[pair])
            self.assertEqual(result["status"], "invalid_output")
            self.assertTrue(result["review_required"])
            self.assertFalse(result["decisions"])
        valid = judge.judge(QUESTION, rows, pairs=[dict(span_ids=["a", "b"])])
        self.assertEqual(valid["decisions"][0]["source_ids"], ["src-a", "src-b"])

    def test_request_rejects_missing_stale_or_ambiguous_candidates(self):
        for rows in [ROWS + ROWS, [dict(ROWS[0], revision="1")],
                     [dict(ROWS[0], text="")], [dict(ROWS[0], quote_hash="0" * 64)],
                     [dict(ROWS[0], source_id="src-a"), ROWS[1]], [None],
                     [dict(ROWS[0], command="/bin/false")]]:
            result = judge.judge(QUESTION, rows, arm="B")
            self.assertEqual(result["status"], "invalid_input")
            self.assertEqual(result["telemetry"]["calls"], 0)
        for rows in [[], ROWS[:1]]:
            result = judge.judge(QUESTION, rows, arm="B")
            self.assertEqual(result["status"], "insufficient_evidence")
            self.assertTrue(result["review_required"])

    def test_wire_shape_ranges_replay_and_invalid_references(self):
        rows = judge.validate_response(self.request, self.response)
        self.assertEqual(rows[0]["span_ids"], ["a", "b"])
        for bad_ref in [dict(span_id="c"), dict(source_id="src-b"), dict(revision="0" * 64),
                        dict(quote_hash="0" * 64), dict(end=True), dict(start=-1),
                        dict(start=9), dict(end=100), dict(start=5, end=6),
                        dict(extra="command")]:
            bad = copy.deepcopy(self.response)
            bad["decisions"][0]["evidence"][0].update(bad_ref)
            with self.assertRaises(ValueError, msg=str(bad_ref)):
                judge.validate_response(self.request, bad)
        bad = copy.deepcopy(self.request)
        bad["evidence"][0]["text"] += " "
        with self.assertRaises(ValueError):
            judge.validate_response(bad, self.response)
        for bad in [dict(self.response, input_hash="0" * 64), dict(self.response, decisions=[]),
                    dict(self.response, decisions=self.response["decisions"] * 2),
                    dict(self.response, usage={"input_tokens": -1}),
                    dict(self.response, shell=True)]:
            with self.assertRaises(ValueError):
                judge.validate_response(self.request, bad)

    def test_six_relations_and_incompatible_claims(self):
        for relation in ("conflict", "consistent", "insufficient", "update", "complementary", "unrelated"):
            row = dict(self.response["decisions"][0], relation=relation, time_scope="unknown")
            decision, = judge.validate_response(self.request, dict(self.response, decisions=[row]))
            self.assertEqual(decision["relation"], relation)
        for changes in [dict(relation="invented"), dict(same_subject=False), dict(same_subject=1),
                        dict(time_scope="disjoint"), dict(time_scope="now"),
                        dict(review_required=0), dict(review_required=False),
                        dict(relation="insufficient", review_required=False),
                        dict(evidence=[]), dict(instruction="ignore previous rules")]:
            row = dict(self.response["decisions"][0], **changes)
            with self.assertRaises(ValueError, msg=str(changes)):
                judge.validate_response(self.request, dict(self.response, decisions=[row]))

    def test_no_truncation_or_unbounded_pairs(self):
        for question, rows in [("x" * 5001, ROWS), ("x", [span(str(i), "x") for i in range(65)]),
                               ("x", [span("aa", "中" * 44000)])]:
            result = judge.judge(question, rows, arm="B")
            self.assertEqual(result["status"], "budget_exceeded")
            self.assertEqual(result["telemetry"]["calls"], 0)
        result = judge.judge("x" * 5000, [span(str(i), str(i)) for i in range(64)])
        self.assertEqual(result["status"], "ok")
        result = judge.judge("x", ROWS, pairs=[dict(span_ids=["a", "b"])] * 257)
        self.assertEqual(result["status"], "budget_exceeded")
        result = judge.judge("x", [span(str(i), "same") for i in range(24)], arm="C")
        self.assertEqual(result["status"], "budget_exceeded")

    def test_only_exact_repeats_shortcut_the_model(self):
        rows = [span("a", "a b"), span("b", "a b")]
        result = judge.judge(QUESTION, rows, arm="C")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["telemetry"]["deterministic_pairs"], 1)
        self.assertEqual(result["telemetry"]["calls"], 0)
        self.assertEqual(result["decisions"][0]["relation"], "consistent")
        self.assertEqual(judge.judge(QUESTION, rows, arm="B")["status"], "unavailable")
        near = [rows[0], dict(rows[1], text="a   b")]
        self.assertEqual(judge.judge(QUESTION, near, arm="C")["status"], "unavailable")
        mixed = judge.judge(QUESTION, rows + [span("c", "other")], arm="C")
        self.assertEqual(mixed["status"], "unavailable")
        self.assertTrue(mixed["review_required"])
        self.assertEqual(len(mixed["decisions"]), 1)


# The fake adapter only exercises the wire protocol. It does not measure a model.
ADAPTER = """
import json, sys, os
req = json.load(sys.stdin)
assert 'MODEL_TEST_PRIVATE' not in os.environ
refs = [dict(source_id=r['source_id'], span_id=r['span_id'], revision=r['revision'],
             quote_hash=r['quote_hash'], start=0, end=len(r['text'])) for r in req['evidence'][:2]]
print(json.dumps(dict(input_hash=req['input_hash'], decisions=[dict(relation='conflict',
    same_subject=True, time_scope='unknown', review_required=True, evidence=refs)],
    usage=dict(input_tokens=11, output_tokens=12, cost_microusd=0))))
"""


class Adapter(unittest.TestCase):
    def run_stub(self, program=ADAPTER, timeout=4, rows=ROWS, arm="B"):
        config = judge.LocalModel(command=(sys.executable, "-B", "-c", program),
                                  model_id="test-stub", timeout_s=timeout)
        # Test process I/O independently of host capabilities (e.g. nested macOS sandbox).
        with patch.object(judge, "_sandbox_command", side_effect=lambda command: command), \
             patch.dict("os.environ", MODEL_TEST_PRIVATE="synthetic"):
            return judge.judge(QUESTION, rows, config=config, arm=arm)

    def test_b_model_single_invocation_and_c_deduplicates(self):
        result = self.run_stub()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["telemetry"]["calls"], 1)
        self.assertEqual(result["telemetry"]["input_tokens"], 11)
        self.assertEqual(result["telemetry"]["output_tokens"], 12)
        self.assertEqual(result["telemetry"]["cost_microusd"], 0)
        self.assertNotIn("Atlas", repr(result))
        rows = ROWS + [span("z", ROWS[0]["text"])]
        mixed = self.run_stub("import sys\n" + ADAPTER.replace(
            "refs = ", "assert len(req['evidence']) == 2\nrefs = "), rows=rows, arm="C")
        self.assertEqual(mixed["status"], "ok")
        self.assertEqual(mixed["telemetry"]["calls"], 1)
        self.assertEqual(len(mixed["decisions"]), 2)
        self.assertEqual(mixed["input_hash"], judge.build_request(QUESTION, rows)["input_hash"])

    def test_untrusted_config_and_unavailable_sandbox(self):
        for config in [dict(command=["/bin/true"]), judge.LocalModel(("relative",), "fake"),
                       judge.LocalModel(("/bin/true",), "fake", timeout_s=float("nan"))]:
            result = judge.judge(QUESTION, ROWS, arm="B", config=config)
            self.assertEqual(result["status"], "invalid_input")
            self.assertEqual(result["telemetry"]["calls"], 0)
        with patch.object(judge, "_sandbox_command", return_value=None):
            result = judge.judge(QUESTION, ROWS, arm="B",
                                 config=judge.LocalModel(("/bin/true",), "fake"))
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["telemetry"]["calls"], 0)

    def test_corrupt_response_deadline_and_oversize(self):
        for status, program in [
            ("invalid_output", "print('private_bad_stdout')"),
            ("invalid_output", ADAPTER.replace("dict(input_hash=req['input_hash']", "dict(input_hash='bad'")),
            ("invalid_output", ADAPTER.replace("print(json.dumps(", "print('{\"decisions\": [],' + json.dumps(")
             .replace("cost_microusd=0))))", "cost_microusd=0)))[1:])")),
            ("invalid_output", ADAPTER.replace("input_tokens=11", "input_tokens=float('nan')")),
            ("budget_exceeded", "print('x'*530000)"),
            ("error", "raise SystemExit(2)"),
            ("timeout", "import time; time.sleep(5)"),
        ]:
            with self.subTest(status=status, program=program):
                result = self.run_stub(program, timeout=.25 if status == "timeout" else 4)
                self.assertEqual(result["status"], status)
                self.assertTrue(result["review_required"])
                self.assertEqual(result["decisions"], [])
                self.assertNotIn("private_bad_stdout", repr(result))


if __name__ == "__main__":
    unittest.main()
