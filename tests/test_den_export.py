"""Evidence export artifacts and the second authorization gate."""
from io import BytesIO
import posixpath
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from test_den_ingest_and_dirty import DENFixture

import memory_den_export as export
import memory_den_query


class DENExportTests(DENFixture):
    def setUp(self):
        super().setUp()
        self.source("receipts.md", "# Billing\n\nAcme's quota is 15 units. <script>alert(1)</script>")
        self.private = self.source("private.md", "Quota private-only sentinel.", visibility="local-private")
        self.query = "quota <em>"

    def test_portable_exports_and_ooxml_relationships(self):
        for kind in ("md", "html", "pptx"):
            target = self.root / f"out.{kind}"
            args = dict(project="contract", agent="codex", question=self.query, format=kind, out=str(target), local=True)
            result = export.export(self.mcp, **args)
            self.assertEqual(result["anchors"], 1)
            self.assertEqual(export.export(self.mcp, **args), result)
            body = target.read_bytes()
            self.assertNotIn(b"private-only", body)
            if kind == "md":
                self.assertIn(b"[^span_", body)
                self.assertIn("SHA-256 校验通过".encode(), body)
            elif kind == "html":
                self.assertIn(b":target mark", body)
                self.assertIn(b"&lt;script&gt;", body)
                self.assertNotIn(b"<script>", body)
                self.assertNotIn(b"https://", body)
            else:
                with ZipFile(BytesIO(body)) as z:
                    self.assertIsNone(z.testzip())
                    paths = set(z.namelist())
                    self.assertIn("ppt/theme/theme1.xml", paths)
                    for path in paths:
                        tree = ET.fromstring(z.read(path))
                        if path.endswith(".rels"):
                            base = posixpath.dirname(posixpath.dirname(path))
                            for rel in tree:
                                resolved = posixpath.normpath(posixpath.join(base, rel.attrib["Target"]))
                                self.assertIn(resolved, paths)
                    self.assertIn("证据覆盖、脏标与冲突待审".encode(), z.read("ppt/slides/slide2.xml"))

    def test_rejects_hidden_or_changed_citation_before_file_creation(self):
        question = "quota"
        options = dict(project="contract", agent="codex")
        payload = memory_den_query.query(self.conn, self.mcp, question, **options)
        target = self.root / "den.html"
        payload["items"][0]["span_refs"].append(
            {"span_id": self.spans(self.private)[0]["span_id"], "quote_hash": "0" * 64})
        with patch.object(memory_den_query, "query", return_value=payload):
            with self.assertRaisesRegex(LookupError, "unavailable"):
                export.export(self.mcp, **options, question=question, format="html", out=str(target), local=True)
        self.assertFalse(target.exists())
        payload["items"][0]["span_refs"].pop()
        payload["items"][0]["span_refs"][0]["quote_hash"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "quote hash changed"):
            export.checked_bundle(self.conn, self.mcp, payload, **options)
