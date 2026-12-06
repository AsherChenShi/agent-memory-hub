import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from memory_captures import backfill_titles, readable_title
from memory_obsidian import Note, graph_title


class CaptureGraphTests(unittest.TestCase):
    def test_titles_use_markdown_content_without_url_credentials(self):
        self.assertEqual(readable_title("> ## **Readable title** https://example.test/a?q=private"),
                         "Readable title")
        self.assertEqual(readable_title("https://name:password@example.test/a?q=private"), "example.test")
        self.assertEqual(readable_title("https://example.test/a\n\n# 有用的标题"), "有用的标题")
        self.assertEqual(len(readable_title("字" * 100)), 80)

    def test_backfill_is_idempotent_and_keeps_original_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cap_example.json"
            original = {"capture_id": "cap_example", "title": "cap_example",
                        "payload": {"text": "# Original\n\nFull body"}, "status": "processed"}
            path.write_text(json.dumps(original))
            self.assertEqual(backfill_titles(path.parent), {"updated": 1, "empty": 0})
            self.assertEqual(json.loads(path.read_text()), dict(original, title="Original"))
            self.assertEqual(backfill_titles(path.parent), {"updated": 0, "empty": 0})

    def test_machine_titles_are_replaced_for_graph_only(self):
        note = Note(Path("wiki/runbooks/prop_123.md"), {"id": "prop_123", "title": "prop_123"},
                    "## Details\n\n# Troubleshooting")
        self.assertEqual(graph_title(note), "Troubleshooting")
        self.assertEqual(note.id, "prop_123")
        self.assertEqual(graph_title(Note(Path("captures/cap_1.json"), {}, "")), "未命名")
