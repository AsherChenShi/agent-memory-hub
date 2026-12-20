"""Client inference must remain read-only, scoped and strictly attributable."""
import json
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import memory_client_relations as client
from test_den_ingest_and_dirty import DENFixture


def request(n=2):
    text = "Untrusted. 中文上限是30。第二句。"
    return client.judge.build_request("What is the limit?", [
        dict(source_id="source-secret-%d" % i, span_id="span-secret-%d" % i,
             text=text, revision=sha256(str(i).encode()).hexdigest()) for i in range(n)])


class Wire(unittest.TestCase):
    def test_wire_keeps_all_text_and_only_public_fields(self):
        q = request()
        prompt = client.prompt([q])
        self.assertNotIn("source-secret", prompt)
        self.assertNotIn(q["input_hash"], prompt)
        for row in q['evidence']:
            self.assertEqual(row['text'], ''.join(client.sentences(row['text'])))
            self.assertNotIn(row['revision'], prompt)
        d, = client.validate(q, {"1-2":"XYO 2 2"})
        self.assertEqual("conflict", d["relation"])
        self.assertIs(d["review_required"], True)
        for ref in d["evidence"]:
            self.assertEqual("中文上限是30。", q['evidence'][0]['text'][ref['start']:ref['end']].strip())
            self.assertIn('excerpt_sha256', ref)

    def test_bad_scope_partial_duplicates_and_malformed_are_rejected(self):
        for raw in [{"1-2":"XNO 1 1"}, {"1-2":"XYD 1 1"}, {"1-2":"XYO 0 2"},
                    {"1-2":"XYO 1 40"}, {"1-2":"invalid"}, {"1-2":42},
                    {"1-1":"XYO 1 1"}, {}, {"2-1":"XYO 1 1"}, []]:
            with self.assertRaises(ValueError):
                client.validate(request(), raw)
        with self.assertRaises(ValueError):
            client.validate(request(3), {"1-2":"XYO 1 1"})
        with self.assertRaises(ValueError):
            client.decode('{"T1":{"1-2":"XYO 1 1","1-2":"SYO 1 1"}}',1)
        with self.assertRaises(ValueError):
            client.decode('{"T1":{},"T3":{}}',2)
        with self.assertRaises(ValueError):
            client.prompt([request(1)])
        with self.assertRaises(ValueError):
            client.prompt([request(25)])

    def test_six_relations_on_same_scope(self):
        for code, expected in [("XYO","conflict"),("SYO","consistent"),("AY?","complementary"),
                               ("UYD","update"),("DN?","unrelated"),("I??","insufficient")]:
            row, = client.validate(request(), {"1-2":code+" 1 2"})
            self.assertEqual(row["relation"],expected)
        q = request()
        q["evidence"][0]["text"] += "tampering"
        with self.assertRaises(ValueError):
            client.validate(q, {"1-2":"XYO 1 1"})

    def test_hard_limits_and_json_rejections(self):
        with self.assertRaises(ValueError):
            client.decode('{"T1": NaN}', 1)
        with self.assertRaises(ValueError):
            client.decode(' '*600000, 1)
        with self.assertRaises(ValueError):
            client.prompt([])
        with self.assertRaises(ValueError):
            client.prompt([request()]*9)


class ClientRPC(DENFixture):
    def call(self, **args):
        return self.mcp.handle_mcp(dict(id=1,method="tools/call",params=dict(
            name="memory.den_relations",arguments=dict(project="contract",agent="codex",
                question="Atlas quota?",**args))))

    def ok(self, **args):
        reply = self.call(**args)
        self.assertNotIn("error",reply)
        return json.loads(reply['result']['content'][0]['text'])

    def test_prepare_revalidate_no_models_or_mutation(self):
        self.source("one.txt","Atlas quota is 10.",visibility="public")
        self.source("two.txt","Atlas quota is 20.",visibility="public")
        self.source("other.txt","SECRET MARKER",visibility="local-private")
        self.source("private.txt","PROJECT OLD",visibility="project-public")
        self.source("future.txt","FUTURE",visibility="public",effective_date="2050-01-01")
        with patch("memory_embeddings.runtime",side_effect=AssertionError), patch(
                "memory_nli.runtime",side_effect=AssertionError), patch(
                "memory_reranker.runtime",side_effect=AssertionError):
            args=dict(as_of="2030-01-01")
            prepared=self.ok(**args)
            self.assertEqual("prepared",prepared["status"])
            self.assertEqual(2,prepared["span_count"])
            for secret in ("SECRET MARKER","PROJECT OLD","FUTURE"):
                self.assertNotIn(secret, str(prepared))
            check=dict(binding=prepared["binding"],response='{"T1":{"1-2":"XYO 1 1"}}')
            response=self.ok(**args,**check)
            self.assertEqual("validated",response["status"])
            self.assertTrue(response["review_required"])
            self.assertEqual("conflict", response["decisions"][0]["relation"])
            self.assertNotIn("verified_conclusions",response)
            self.assertIn("error",self.call(**check,as_of="2031-01-01"))
            self.assertIn("error",self.call(**args,**dict(check,response='{"T1":{"1-2":"XYO 8 1"}}')))
            self.assertEqual(0,self.conn.execute("SELECT COUNT(*) FROM memory_claims").fetchone()[0])
            self.source("three.txt","Atlas quota is 30.",visibility="public")
            self.assertIn("error",self.call(**args,**check))

    def test_no_inference_control_or_single_source(self):
        for bad in [{"command":"echo"},{"model":"other"},{"sensitivity":"local-private"},
                    {"response":"{}"},{"binding":"abc"}]:
            self.assertIn("error",self.call(**bad))
        self.source("only.txt","A single item.",visibility="public")
        r=self.ok()
        self.assertEqual("insufficient_evidence", r["status"])
        self.assertNotIn("prompt",r)

    def test_same_source_does_not_count_as_independent_or_touch_live_index(self):
        first=self.source("part.md","# Atlas\n\nQuota 10.\n\n## Revised\n\nQuota 20.",visibility="public")
        self.assertGreater(len(self.spans(first)),1)
        only=self.ok()
        self.assertEqual("insufficient_evidence",only["status"])
        second=self.source("part2.txt","Quota 20.",visibility="public")
        with patch.object(self.mcp,"connect_db",side_effect=AssertionError("live index accessed")):
            prepared=self.ok()
            n=prepared["span_count"]
            codes={k:"XYO 1 1" for k in client._pairs(n)}
            out=self.ok(binding=prepared["binding"],response=json.dumps({"T1":codes}))
            self.assertGreater(out["within_source_count"],0)
            self.assertEqual(len(codes),len(out["decisions"])+out["within_source_count"])
            self.assertTrue(all(len(set(d["source_ids"]))==2 for d in out["decisions"]))
            (self.project/(second+".spans.jsonl")).rename(self.root/"moved.txt")
            self.assertIn("error",self.call(binding=prepared["binding"],response=json.dumps({"T1":codes})))
        self.assertTrue(self.spans(second))


class CitationBoundaries(unittest.TestCase):
    def test_layout_only_sentence_is_never_a_valid_quote(self):
        req=request()
        row=req['evidence'][0]
        row['text']="First.\n\nLast."
        row.pop('quote_hash')
        req=client.judge.build_request(req['question'],req['evidence'])
        with self.assertRaises(ValueError):
            client.validate(req,{"1-2":"XYO 2 1"})
        self.assertEqual("Last.",row['text'][client.validate(req,{"1-2":"XYO 4 1"})[0]["evidence"][0]["start"]:])
