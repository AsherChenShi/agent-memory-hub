from contextlib import closing
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_memory_foundation as foundation
import test_memory_obsidian as obsidian


class AnchorsFeedbackTests(unittest.TestCase):
    setUp = obsidian.ObsidianTests.setUp
    write = obsidian.ObsidianTests.write
    run_git = obsidian.ObsidianTests.run_git
    install_cli = obsidian.ObsidianTests.install_cli
    memory = foundation.FoundationTests.memory

    def cli(self, *args, status=0):
        proc = subprocess.run(
            [sys.executable, "-B", str(self.root / "bin/agent-memory-cli"), *args],
            cwd=self.root, capture_output=True, text=True,
        )
        self.assertEqual(status, proc.returncode, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def search(self, **overrides):
        return self.m.search_memories({"query": "sharedneedle", "status": "active", **overrides})["items"]

    def pack(self, **overrides):
        return self.m.context_pack({"task": "sharedneedle", "budget_tokens": 12000, **overrides})["content"]

    def indexed_evidence(self, conn):
        return {row[0]: json.loads(row[1]) for row in conn.execute(
            "SELECT id, evidence_meta FROM memories WHERE path LIKE 'wiki/nodes/%'",
        )}

    def test_inline_and_yaml_lists_backfill_without_changing_memory_schema_or_fts(self):
        self.memory("inline", anchors=["src/module.py", "tests/test_module.py"], evidence_refs=["fixture:1"])
        multiline = self.memory("block")
        text = multiline.read_text(encoding="utf-8")
        multiline.write_text(text.replace('project: ""', 'anchors:\n- src/one.py\n- "src/two.py"\nproject: ""'),
                             encoding="utf-8")
        yaml_inline = self.memory("yaml-inline", anchors=["src/three.py", "src/four.py"])
        text = yaml_inline.read_text(encoding="utf-8")
        yaml_inline.write_text(text.replace('["src/three.py", "src/four.py"]', "[src/three.py, src/four.py]"),
                               encoding="utf-8")
        self.m.refresh_index()
        with closing(self.m.connect_db()) as conn, conn:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(memories)")]
            self.assertEqual(columns, [
                "id", "path", "title", "type", "status", "scope", "project", "sensitivity", "authority_level",
                "source_trust", "agent_visibility", "summary", "body", "updated_at", "summary_complete",
                "authored_body", "delivery_key", "last_validated_at", "evidence_meta",
            ])
            expected = {
                "inline": {"anchors": ["src/module.py", "tests/test_module.py"], "evidence_refs": ["fixture:1"]},
                "block": {"anchors": ["src/one.py", "src/two.py"]},
                "yaml-inline": {"anchors": ["src/three.py", "src/four.py"]},
            }
            self.assertEqual(expected, self.indexed_evidence(conn))
            conn.execute("UPDATE memories SET evidence_meta = ? WHERE id = 'inline'", ('{"evidence_refs":["fixture:1"]}',))
            conn.execute("PRAGMA user_version = 0")
            fts_before = [tuple(row) for row in conn.execute("SELECT rowid, memory_id FROM memory_fts")]
            files_before = [tuple(row) for row in conn.execute("SELECT path, indexed_at FROM files")]
        report = self.m.refresh_index()
        self.assertEqual(0, report["indexed"])
        with closing(self.m.connect_db()) as conn:
            self.assertEqual(expected, self.indexed_evidence(conn))
            self.assertEqual(fts_before, [tuple(row) for row in conn.execute("SELECT rowid, memory_id FROM memory_fts")])
            self.assertEqual(files_before, [tuple(row) for row in conn.execute("SELECT path, indexed_at FROM files")])

    def test_deleted_anchor_demotes_before_limit_and_flags_context_and_cli(self):
        self.install_cli()
        self.memory("a-missing", anchors=["src/example.py"])
        self.memory("b-healthy")
        self.memory("c-healthy")
        self.memory("d-proposed", anchors=["src/example.py"], status="proposed")
        path = self.write("src/example.py", "# fixture")
        self.assertEqual(["a-missing", "b-healthy", "c-healthy"], [item["id"] for item in self.search(cwd=str(self.root))])
        path.unlink()
        with tempfile.TemporaryDirectory() as directory:
            external = Path(directory).resolve()
            report = self.cli("hygiene", "anchors", "--repo", str(external), "--json")
        self.assertEqual(1, report["flagged_count"])
        self.assertEqual("a-missing", report["items"][0]["id"])
        self.assertEqual(["src/example.py"], report["items"][0]["anchor_missing"])
        cwd = self.root / "src"
        items = self.search(cwd=str(cwd))
        self.assertEqual(["b-healthy", "c-healthy", "a-missing"], [item["id"] for item in items])
        self.assertEqual(["src/example.py"], items[-1]["anchor_missing"])
        self.assertEqual(["b-healthy"], [item["id"] for item in self.search(cwd=str(cwd), limit=1)])
        # Reserve space for the demoted item after the three built-in sources.
        with patch.object(self.m, "resolve_budget", return_value={"project_context": 50}):
            content = self.pack(cwd=str(cwd))
        self.assertIn("[ANCHOR_MISSING: src/example.py 请核实后再采信]", content)
        self.assertLess(content.index("`c-healthy`"), content.index("`a-missing`"))

    def test_anchor_probe_skipped_without_root_and_inferred_for_named_local_project(self):
        self.memory("a-missing", anchors=["src/example.py"])
        self.memory("b-healthy")
        with patch.object(self.m, "probe_anchors", side_effect=AssertionError("unexpected filesystem probe")):
            self.assertEqual("a-missing", self.search()[0]["id"])
            self.assertNotIn("ANCHOR_MISSING", self.pack(project="external-project"))
        self.memory("local-project", self.root.name, "project", anchors=["src/example.py"])
        self.assertEqual(["src/example.py"], self.search(project=self.root.name)[0]["anchor_missing"])
        self.assertIn("ANCHOR_MISSING", self.pack(project=self.root.name))

    def test_invalid_paths_and_escaping_symlinks_are_never_probed(self):
        self.install_cli()
        self.write("src/example.py", "# fixture")
        invalid = ["../secret", "a/../../b", "/etc/passwd", "", "C:/outside.py"]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.m.validate_anchor(value)
        self.memory("unsafe", anchors=[*invalid, "escape/target.py", "src/link.py", "loop"])
        with tempfile.TemporaryDirectory() as directory:
            external = Path(directory).resolve()
            (external / "target.py").touch()
            (self.root / "escape").symlink_to(external, target_is_directory=True)
            (self.root / "src/link.py").symlink_to("../src/example.py")
            (self.root / "dangling.py").symlink_to("absent/../src/example.py")
            (self.root / "loop").symlink_to("loop")
            with self.assertRaises(ValueError):
                self.m.anchor_exists(self.root, "escape/target.py")
            self.assertFalse(self.m.anchor_exists(self.root, "dangling.py"))
            evidence = self.m.anchor_metadata({"anchors": [*invalid, "escape/target.py", "src/link.py", "loop"]})
            expected = [*invalid, "escape/target.py", "loop"]
            self.assertEqual({"invalid_anchors": expected}, self.m.probe_anchors(evidence, self.root))
            item = self.search(cwd=str(self.root))[0]
            self.assertTrue(item["anchor_invalid"])
            self.assertNotIn("anchor_missing", item)
            self.assertNotIn("invalid_anchors", item)
            result = self.cli("hygiene", "anchors", "--repo", str(self.root), "--json")
            self.assertEqual(expected, result["items"][0]["invalid_anchors"])

    def test_feedback_cli_demotes_and_replays_exact_counts_without_canonical_edits(self):
        self.install_cli()
        note = self.memory("a-feedback")
        self.memory("b-healthy")
        original = note.read_bytes()
        unknown = self.cli("hygiene", "feedback", "unknown", "--signal", "misleading", "--json", status=1)
        self.assertFalse(unknown["ok"])
        self.assertIn("Unknown memory ID", unknown["error"])
        log = self.root / "logs/memory-feedback.ndjson"
        self.assertFalse(log.exists())
        helpful = self.cli("hygiene", "feedback", "a-feedback", "--signal", "helpful", "--note", "Checked\nlocally", "--json")
        self.assertEqual({"ok": True, "id": "a-feedback", "helpful": 1, "misleading": 0, "demoted": False}, helpful)
        for count in (1, 2):
            result = self.cli("hygiene", "feedback", "a-feedback", "--signal", "misleading", "--json")
            self.assertEqual(count, result["misleading"])
            self.assertEqual(count == 2, result["demoted"])
            self.assertEqual("b-healthy" if count == 2 else "a-feedback", self.search(limit=1)[0]["id"])
        self.cli("hygiene", "feedback", "b-healthy", "--signal", "helpful", "--json")
        self.assertEqual(original, note.read_bytes())
        self.assertEqual(0o600, stat.S_IMODE(log.stat().st_mode))
        events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(["helpful", "misleading", "misleading", "helpful"], [event["signal"] for event in events])
        self.assertEqual("Checked\nlocally", events[0]["note"])
        self.assertEqual(["b-healthy", "a-feedback"], [item["id"] for item in self.search()])
        item = self.search()[-1]
        counts = item["feedback"]
        self.assertEqual((1, 2, 1, 2), (counts["helpful"], counts["misleading"],
                                       counts["human_helpful"], counts["human_misleading"]))
        self.assertEqual(2, item["feedback_warning"]["misleading"])
        content = self.pack()
        self.assertIn("[FEEDBACK_WARNING:", content)
        self.assertLess(content.index("`b-healthy`"), content.index("`a-feedback`"))
        with log.open("a", encoding="utf-8") as handle:
            handle.write("malformed line\n")
        self.m.DB_PATH.unlink()
        for _ in range(2):
            self.m.refresh_index()
            with closing(self.m.connect_db()) as conn:
                rows = [tuple(row) for row in conn.execute("SELECT * FROM memory_feedback ORDER BY memory_id")]
            self.assertEqual([
                ("a-feedback", 1, 2, events[2]["updated_at"]), ("b-healthy", 1, 0, events[3]["updated_at"]),
            ], rows)

    def test_obsidian_snapshot_and_dashboard_expose_hygiene(self):
        self.install_cli()
        self.memory("flagged", anchors=["src/example.py"], updated_at="")
        self.memory("healthy", updated_at="")
        self.memory("stale")
        local = self.write("src/example.py", "# fixture")
        self.cli("obsidian", "sync")
        local.unlink()
        for _ in range(2):
            self.cli("hygiene", "feedback", "flagged", "--signal", "misleading", "--json")
        snapshot = self.cli("obsidian", "data")
        items = {item["id"]: item for item in snapshot["active_memories"]}
        self.assertEqual(["src/example.py"], items["flagged"]["anchor_missing"])
        counts = items["flagged"]["feedback"]
        self.assertEqual((0, 2, 0, 2), (counts["helpful"], counts["misleading"],
                                       counts["human_helpful"], counts["human_misleading"]))
        self.assertTrue(items["flagged"]["feedback_warning"])
        self.assertTrue(items["flagged"]["flagged"])
        self.assertFalse(items["healthy"]["flagged"])
        counts = items["healthy"]["feedback"]
        self.assertEqual((0, 0, 0, 0), (counts["helpful"], counts["misleading"],
                                       counts["human_helpful"], counts["human_misleading"]))
        self.assertEqual(2, snapshot["counts"]["flagged"])
        self.assertEqual(1, snapshot["counts"]["stale"])
        dashboard = (self.root / "obsidian/Dashboard.md").read_text(encoding="utf-8")
        self.assertIn("缺失锚点 · src/example.py", dashboard)
        self.assertIn("反馈降权（有用 0 次，误导 2 次）", dashboard)
        with tempfile.TemporaryDirectory() as directory:
            anchor = Path(directory) / "src/example.py"
            anchor.parent.mkdir()
            anchor.touch()
            external = self.cli("obsidian", "data", "--repo", directory)
        flagged = next(item for item in external["active_memories"] if item["id"] == "flagged")
        self.assertEqual([], flagged["anchor_missing"])

    def test_mcp_tools_list_exposes_verified_feedback(self):
        response = self.m.handle_mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools = {tool["name"]: tool for tool in response["result"]["tools"]}
        self.assertIn("cwd", tools["memory.search"]["inputSchema"]["properties"])
        self.assertEqual(["id", "verdict", "evidence"], tools["memory.feedback"]["inputSchema"]["required"])
        self.assertFalse([name for name in tools if "hygiene" in name])
