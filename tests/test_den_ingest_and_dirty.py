"""DEN replay, exact anchors, and incremental evidence integrity."""
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from test_memory_foundation import ROOT, load

sys.path.insert(0, str(ROOT / "scripts"))

import memory_den as den
import memory_den_ingest as ingest
import memory_embeddings


class DENFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.mcp = load("den_test_mcp", ROOT / "bin/agent-memory-mcp")
        self.mcp.ROOT = self.root
        self.mcp.DB_PATH = self.root / "indexes/test.sqlite"
        (self.root / "policies").mkdir()
        shutil.copyfile(ROOT / "policies/agent-permissions.yaml", self.root / "policies/agent-permissions.yaml")
        self.project = self.root / den.BASE / "contract"
        self.project.mkdir(parents=True)
        self.conn = self.mcp.connect_db()
        self.addCleanup(self.conn.close)
        den.init_den_schema(self.conn)

    def source(self, name, body, **options):
        file = self.root / name
        file.write_text(body, encoding="utf-8")
        return ingest.ingest(self.mcp, file, project="contract", local=True, **options)["source_id"]

    def spans(self, sid):
        return self.conn.execute("SELECT * FROM evidence_spans WHERE source_id = ? ORDER BY seq_no", (sid,)).fetchall()

    def snapshot(self, rows, *, relations=()):
        document = {"version": 1, "project": "contract", "claims": [], "claim_spans": [],
                    "card_claims": [], "relations": list(relations)}
        for row, name in rows:
            document["claims"].append({"claim_id": name, "topic_key": row["topic_key"],
                                       "statement": row["text"], "verification_kind": "source_backed",
                                       "support_status": "verified", "updated_at": "2026-12-10"})
            document["claim_spans"].append({"claim_id": name, "span_id": row["span_id"],
                                            "quote_hash_at_compile": row["quote_hash"]})
            document["card_claims"].append({"memory_id": "card", "claim_id": name})
        (self.project / "sample.compiled.json").write_text(den.json_text(document), encoding="utf-8")
        den.sync_from_disk(self.conn, self.root)


class DENIngestTests(DENFixture):
    def test_v15_rebuild_and_stable_card_edges(self):
        sid = self.source("contract.md", "# Terms\n\n## Payment\nInvoice paid in 30 days.")
        row, = self.spans(sid)
        self.snapshot([(row, "claim")])
        with closing(sqlite3.connect(":memory:")) as rebuilt:
            rebuilt.row_factory = sqlite3.Row
            self.mcp.init_db(rebuilt)
            rebuilt.execute("PRAGMA user_version = 15")
            self.mcp._populate_index(rebuilt)
            self.assertEqual(rebuilt.execute("PRAGMA user_version").fetchone()[0], 17)
            self.assertEqual(rebuilt.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(rebuilt.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(rebuilt.execute("SELECT quote_hash FROM evidence_spans").fetchone()[0],
                             row["quote_hash"])
            self.assertEqual(rebuilt.execute("SELECT count(*) FROM evidence_spans_fts").fetchone()[0], 1)
            self.assertEqual(rebuilt.execute("SELECT count(*) FROM evidence_span_embeddings").fetchone()[0], 0)
            self.assertEqual(rebuilt.execute("SELECT support_status FROM memory_claims").fetchone()[0], "verified")
            note = self.root / "wiki" / "nodes" / "card.md"
            note.parent.mkdir(parents=True)
            metadata = {"id": "card", "title": "A payment card", "status": "active", "type": "knowledge_node",
                        "sensitivity": "project-public", "scope": "project", "project": "contract"}
            note.write_text(self.mcp.markdown_with_frontmatter(metadata, "Original card."), encoding="utf-8")
            self.assertTrue(self.mcp.index_file(rebuilt, note))
            note.write_text(self.mcp.markdown_with_frontmatter(metadata, "Revised card."), encoding="utf-8")
            self.assertTrue(self.mcp.index_file(rebuilt, note))
            self.assertEqual(rebuilt.execute("SELECT dirty_flag FROM den_card_claims").fetchone()[0], 0)

    def test_edit_supersede_and_rebuild_marks_only_changed_quotes(self):
        first = "# Terms\n\n## Payment\nPay the invoice within 30 days.\n\n## Delivery\nDelivery by rail."
        sid = self.source("contract.md", first)
        payment, delivery = self.spans(sid)
        self.snapshot([(payment, "payment"), (delivery, "delivery")])
        self.source("contract.md", first.replace("30 days", "45 days"))
        self.assertEqual(self.spans(sid)[1]["span_id"], delivery["span_id"])
        self.source("version-two.md", first.replace("30 days", "60 days"), supersedes=sid)
        with closing(sqlite3.connect(":memory:")) as rebuilt:
            for conn in (self.conn, rebuilt):
                den.sync_from_disk(conn, self.root)
                self.assertEqual(dict(conn.execute("SELECT claim_id,support_status FROM memory_claims")),
                                 {"payment": "stale_dirty", "delivery": "verified"})
                self.assertEqual(dict(conn.execute("SELECT claim_id,dirty_flag FROM den_card_claims")),
                                 {"payment": 1, "delivery": 0})
        self.assertEqual(den.sync_from_disk(self.conn, self.root), 0)

    def test_deleted_cited_span_and_supersession_cycle(self):
        original = self.source("one.md", "# Keep\nHere.\n\n# Delete\nDiscard this anchor.")
        _, doomed = self.spans(original)
        self.snapshot([(doomed, "doomed")])
        second = self.source("two.md", "# Keep\nHere.", supersedes=original)
        with self.assertRaisesRegex(ValueError, "cyclic"):
            self.source("one.md", "# Keep\nHere.", supersedes=second)
        self.assertEqual(len(self.spans(original)), 2)
        self.source("one.md", "# Keep\nHere.")
        self.assertEqual(self.conn.execute("SELECT support_status FROM memory_claims").fetchone()[0], "stale_dirty")
        with closing(sqlite3.connect(":memory:")) as rebuilt:
            den.sync_from_disk(rebuilt, self.root)
            self.assertEqual(rebuilt.execute("SELECT dirty_flag FROM den_card_claims").fetchone()[0], 1)

    def test_markdown_html_pdf_and_external_locators(self):
        md = self.root / "markdown.md"
        md.write_text("---\ntitle: Contract\n---\n# Terms\n\n## Fees\nArticle 4 Fees are 50 units.\n"
                      "Article 5 Fees may be waived.\n", encoding="utf-8")
        first, second = ingest.parse_markdown_or_text(md)
        self.assertEqual(first["section_path"], "Terms / Fees / Article 4")
        self.assertEqual((first["locator"]["line_start"], second["locator"]["line_end"]), (7, 8))
        html = self.root / "page.html"
        html.write_text("<nav>Noise</nav><h1>Terms</h1><p>Value <b>50</b></p>"
                        "<script>fake()</script><table><tr><td>Units</td><td>50</td></tr></table>",
                        encoding="utf-8")
        rows = ingest.parse_html(html)
        self.assertEqual([row["text"] for row in rows], ["Value 50", "Units | 50"])
        self.assertTrue(all(row["section_path"] == "Terms" for row in rows))
        with patch.object(ingest, "_pdf_pages", return_value=["PDF clause", ""]):
            self.assertEqual([row["locator"] for row in ingest.parse_pdf(self.root / "a.pdf")],
                             [{"page_no": 1}, {"page_no": 2, "ocr_required": True}])
        external = self.root / "captions.spans.jsonl"
        document = {"text": "Cafe\u0301\r\nterms", "span_id": "anchor", "section_path": ["Fees", "Rules"],
                    "locator": {"page": 1, "line": 7, "time_start_ms": 0, "time_end_ms": 2, "bbox": [0, 0, 1, 1]}}
        external.write_text(den.json_text(document) + "\n", encoding="utf-8")
        _, (span,) = ingest.import_spans_jsonl(external, project="contract")
        self.assertEqual(span["quote_hash"], den.compute_quote_hash("Café terms"))
        self.assertEqual(span["section_path"], "Fees / Rules")
        self.assertEqual(span["time_start_ms"], 0)
        self.assertEqual(span["page_no"], 1)
        external.write_text(den.json_text(document | {"quote_hash": "tampered"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "quote_hash"):
            ingest.import_spans_jsonl(external, project="contract")

    def test_default_fast_search_and_staged_mcp_import(self):
        incoming = self.project / "incoming"
        incoming.mkdir()
        staged = incoming / "agreement.txt"
        staged.write_text("# Payments\nInvoice due within thirty days.", encoding="utf-8")
        args = {"path": str(staged), "project": "contract", "agent": "codex"}
        self.mcp.call_tool("memory.den_ingest", args)
        with self.assertRaisesRegex(PermissionError, "staged"):
            self.mcp.call_tool("memory.den_ingest", args | {"path": str(self.root / "outside.txt")})
        with self.assertRaises(PermissionError):
            self.mcp.call_tool("memory.den_ingest", args | {"agent": "chatgpt"})
        template = {"query": "invoice", "agent": "codex", "project": "contract", "record_log": False}
        before = self.mcp.search_memories(template)
        explicit_false = self.mcp.search_memories(template | {"include_evidence_spans": False})
        deep = self.mcp.search_memories(template | {"include_evidence_spans": True})
        self.assertEqual(before, explicit_false)
        self.assertEqual(before["items"], [])
        self.assertEqual(len(deep.pop("evidence_spans")), 1)
        self.assertEqual(deep, before)

    def test_vector_batches_and_changed_source_preserve_unchanged_vectors(self):
        class Fake:
            def __init__(self):
                self.calls = []

            def available(self):
                return True

            def embed(self, texts, kind):
                self.calls.append((texts, kind))
                return [[1.0] + [0.0] * 383 for _ in texts]

        model = Fake()
        content = "# First\nPayment due on Monday.\n\n# Next\nDispatch requires a signature."
        sid = self.source("vector.md", content, title="Contract")
        with self.conn:
            self.assertEqual(memory_embeddings.sync_span_embeddings(self.conn, model, source_id=sid)["computed"], 2)
        self.assertEqual(model.calls[0][1], "passage")
        self.assertIn("Contract | first | First\nPayment due on Monday.", model.calls[0][0])
        self.source("vector.md", content.replace("Monday", "Friday"), title="Contract")
        with self.conn:
            self.assertEqual(memory_embeddings.sync_span_embeddings(self.conn, model, source_id=sid)["computed"], 1)
            self.assertEqual(memory_embeddings.sync_span_embeddings(self.conn, model, source_id=sid)["computed"], 0)

    def test_predecessor_restore(self):
        old = self.source("old.md", "# Old\n30 days.")
        new = self.source("new.md", "# New\n90 days.", supersedes=old)
        path = next(self.project.rglob(old + ".spans.jsonl"))
        raw = path.read_bytes()
        def sync():
            with self.conn:
                den.sync_from_disk(self.conn, self.root)
                return self.conn.execute("SELECT supersedes_source_id FROM den_sources WHERE source_id=?", (new,)).fetchone()[0]
        self.assertEqual(old, sync())
        path.unlink()
        self.assertIsNone(sync())
        path.write_bytes(raw)
        self.assertEqual(old, sync())
        self.assertEqual(old, sync())
