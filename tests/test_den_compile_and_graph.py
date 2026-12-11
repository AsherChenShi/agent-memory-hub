"""DEN compiler receipts, immutable commits, authorization and replay."""
from contextlib import closing
import json
import sqlite3
from unittest.mock import patch

from test_den_ingest_and_dirty import DENFixture

import memory_den as den
import memory_den_compile as compiler
import memory_den_query


class DENCompilerTests(DENFixture):
    def prepare(self, source=None, **options):
        return compiler.prepare_compile(self.mcp, project="contract", source_id=source, **options)

    def compile(self, job, **options):
        return compiler.compile_snapshot(self.mcp, project="contract", snapshot_id=job, **options)

    def commit(self, job, **options):
        return compiler.commit_compile(self.mcp, project="contract", snapshot_id=job, **options)

    def test_offline_compile_idempotent_commit_and_model_free_replay(self):
        sid = self.source("acme.md", "# Terms\n\nAcme's capacity is 125 units.\nAcme was founded in 1998.")
        job = self.prepare(sid)["snapshot_id"]
        compiled = self.compile(job)
        self.assertEqual(compiled["claims"], 2)
        with self.assertRaisesRegex(ValueError, "snapshot hash"):
            self.commit(job, snapshot_hash="wrong")
        first = self.commit(job, snapshot_hash=compiled["snapshot_hash"])
        self.assertEqual(self.commit(job), first)
        with closing(sqlite3.connect(":memory:")) as fresh:
            den.sync_from_disk(fresh, self.root)
            values = {key: (json.loads(value), status) for key, value, status in fresh.execute(
                "SELECT predicate_key,object_json,support_status FROM memory_claims")}
            self.assertEqual(values, {
                "capacity": ({"value": 125, "unit": "units", "exclusive": True}, "verified"),
                "founded": ("1998", "verified"),
            })
            self.assertEqual(fresh.execute("SELECT count(*) FROM den_events").fetchone()[0], 1)
            self.assertGreaterEqual(fresh.execute("SELECT count(*) FROM den_relations").fetchone()[0], 2)
            self.assertEqual(fresh.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_file_drift_and_tampered_receipt_are_rejected(self):
        sid = self.source("terms.md", "Acme's budget is 100 USD.")
        job = self.prepare(sid)["snapshot_id"]
        self.compile(job)
        (self.root / "terms.md").write_text("Acme's budget is 125 USD.")
        with self.assertRaisesRegex(ValueError, "file changed"):
            self.commit(job)
        self.assertFalse(list(self.project.glob("*.compiled.json")))
        clean = self.source("terms.md", "Acme's budget is 125 USD.")
        job = self.prepare(clean)["snapshot_id"]
        self.compile(job)
        result_path = compiler._job_path(self.root, job, "result")
        result = json.loads(result_path.read_text())
        result["payload"]["snapshot"]["claim_spans"][0]["quote_hash_at_compile"] = "0" * 64
        result_path.write_text(json.dumps(result))
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            self.commit(job)
        result_path.write_text(den.json_text(compiler._seal(result["payload"])))
        with self.assertRaisesRegex(ValueError, "quote hash mismatch"):
            self.commit(job)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM memory_claims").fetchone()[0], 0)

    def test_private_only_returns_opaque_job_until_local_offline_run(self):
        sid = self.source("private.md", "Acme's retention is 71 days.", visibility="local-private")
        with patch.object(compiler.memory_inference, "api_infer") as inference:
            receipt = self.prepare(sid, backend="api")
            self.assertEqual(set(receipt), {"snapshot_id", "status"})
            self.assertEqual(receipt["status"], "pending_local")
            job = receipt["snapshot_id"]
            self.assertEqual(self.compile(job, backend="api", local=True), receipt)
            self.assertEqual(self.compile(job), receipt)
            self.assertEqual(self.commit(job), receipt)
            self.assertEqual(self.compile(job, local=True)["claims"], 1)
            self.assertEqual(self.commit(job, local=True)["status"], "committed_local")
            inference.assert_not_called()

    def test_mcp_commit_alias_and_confirmed_false_review_only(self):
        for name, number in (("one.md", 10), ("two.md", 20)):
            source = self.source(name, f"Acme's quota is {number} units.")
            job = self.prepare(source)["snapshot_id"]
            result = self.mcp.den_operation("compile", {"project": "contract", "action": "run", "snapshot_id": job})
            self.assertEqual(result["status"], "compiled")
            committed = self.mcp.den_operation("compile_commit", {
                "project": "contract", "snapshot_id": job, "generate_proposals": True,
            })
            self.assertEqual(committed["status"], "committed")
        self.assertEqual(committed["contested_pairs"], 1)
        self.assertEqual(len(list((self.root / "inbox/needs-review").glob("*.md"))), 1)
        self.assertFalse((self.root / "wiki").exists())

    def test_chinese_slots_and_three_clause_comparison(self):
        main = self.source("main.md", "# 留存\n\n北辰服务的保留期为30天。", effective_date="2026-01-01")
        change = self.source("amendment.md", "# 留存\n\n北辰服务的保留期为45天。", effective_date="2026-02-01",
                             supersedes=main, authority_rank=75)
        exception = self.source("exception.md", "# 留存\n\n北辰服务的保留期为5天。", effective_date="2026-03-01",
                                authority_rank=90)
        for sid in (main, change, exception):
            job = self.prepare(sid)["snapshot_id"]
            self.assertEqual(self.compile(job)["claims"], 1)
            self.commit(job)
        a, b, c = (self.spans(source)[0] for source in (main, change, exception))
        self.snapshot([], relations=[
            {"relation_id": key, "src_kind": "span", "src_id": newer["span_id"], "predicate": key,
             "dst_kind": "span", "dst_id": older["span_id"], "span_id": newer["span_id"],
             "quote_hash": newer["quote_hash"]}
            for key, newer, older in (("amends", b, a), ("exception_to", c, b))
        ])
        args = dict(project="contract", agent="codex")
        result = memory_den_query.compare_clauses(self.conn, self.mcp, "留存", as_of="2026-03-02", **args)
        self.assertEqual([r["source_id"] for r in result["clauses"]], [exception, change, main])
        self.assertEqual({r["predicate"] for r in result["relations"]}, {"amends", "exception_to"})
