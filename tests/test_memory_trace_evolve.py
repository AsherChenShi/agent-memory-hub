from contextlib import closing
from datetime import date
from hashlib import sha256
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

import memory_evolve


class TraceEvolveTests(unittest.TestCase):
    setUp = obsidian.ObsidianTests.setUp
    write = obsidian.ObsidianTests.write
    run_git = obsidian.ObsidianTests.run_git
    install_cli = obsidian.ObsidianTests.install_cli
    memory = foundation.FoundationTests.memory

    def cli(self, *args, status=0):
        result = subprocess.run(
            [sys.executable, "-B", str(self.root / "bin/agent-memory-cli"), *args, "--json"],
            cwd=self.root, capture_output=True, text=True,
        )
        self.assertEqual(status, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def pack(self, **kwargs):
        return self.m.context_pack({"task": "sharedneedle", "budget_tokens": 12000, **kwargs})

    @property
    def log(self):
        return self.root / "logs/packs.ndjson"

    def feedback(self, *signals):
        self.write("logs/memory-feedback.ndjson", "".join(
            json.dumps({"memory_id": ident, "signal": signal, "updated_at": "2026-01-01T00:00:00Z"}) + "\n"
            for ident, signal in signals
        ))

    def test_pack_audit_is_private_unique_and_optional(self):
        note = self.memory("included")
        omitted = self.pack(record_log=False)
        self.assertFalse(self.log.exists())
        first = self.pack(task="sharedneedle\nsecond line")
        second = self.pack(task="Review https://example.com/trace?ticket" + "=fixture-only")
        self.assertEqual(3, len({pack["pack_id"] for pack in (omitted, first, second)}))
        for pack in (omitted, first, second):
            self.assertRegex(pack["pack_id"], r"^ctx_\d{8}T\d{6}_[0-9a-f]{6}$")
        self.assertEqual(0o600, stat.S_IMODE(self.log.stat().st_mode))
        lines = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(2, len(lines))
        entry = json.loads(lines[0])
        self.assertEqual(first["task"], entry["task"])
        for field in ("pack_id", "agent", "project", "task_type", "memory_version", "budget_tokens", "estimated_tokens", "source_ids"):
            self.assertEqual(first[field], entry[field])
        self.assertEqual(set(entry["source_ids"]), set(entry["source_hashes"]))
        self.assertEqual({"path": "wiki/nodes/included.md", "hash": sha256(note.read_bytes()).hexdigest()},
                         entry["source_hashes"]["included"])
        logged, = (item for item in entry["explanations"] if item["id"] == "included")
        self.assertEqual({"id", "path", "section", "bm25_score", "matched_terms", "demoted", "warnings"}, set(logged))
        self.assertEqual("included", logged["id"])
        self.assertNotIn("explanations", first)
        second_entry = json.loads(lines[1])
        self.assertEqual(second["pack_id"], second_entry["pack_id"])
        self.assertEqual("Review https://example.com/trace?redacted=1", second_entry["task"])

    def test_audit_appends_after_torn_record_and_refuses_symbolic_log(self):
        self.write("logs/packs.ndjson", '{"pack_id":')
        pack = self.pack()
        damaged, complete = self.log.read_text().splitlines()
        self.assertEqual('{"pack_id":', damaged)
        self.assertEqual(pack["pack_id"], json.loads(complete)["pack_id"])
        self.log.unlink()
        other = self.write("target.ndjson", "unchanged\n")
        self.log.symlink_to(other)
        with self.assertRaises(OSError):
            self.pack()
        self.assertEqual("unchanged\n", other.read_text())

    def test_search_and_pack_explain_filters_without_disclosing_denied_memories(self):
        self.memory("clean")
        self.memory("bad-anchor", anchors=["src/missing.py"])
        self.memory("bad-feedback")
        self.memory("reference", sensitivity="confidential", title="Reference label")
        self.memory("hidden-identity", sensitivity="secret", title="Distinct buried title SharedNeedle")
        self.feedback(("bad-feedback", "misleading"), ("bad-feedback", "misleading"))

        args = {"query": "SHAREDNEEDLE", "cwd": str(self.root), "agent": "codex"}
        plain = self.m.search_memories(args)
        explained = self.m.search_memories({**args, "explain": True})
        self.assertEqual([item["id"] for item in plain["items"]], [item["id"] for item in explained["items"]])
        details = {item["id"]: item["explanation"] for item in explained["items"]}
        self.assertIsInstance(details["clean"]["bm25_score"], float)
        self.assertEqual(["sharedneedle"], details["clean"]["matched_terms"])
        self.assertIsNone(details["reference"]["bm25_score"])
        self.assertEqual([], details["reference"]["matched_terms"])
        self.assertTrue(details["bad-anchor"]["demoted"])
        self.assertTrue(details["bad-feedback"]["demoted"])
        expected_reasons = {("reference", "reference_only"), ("bad-anchor", "anchor_missing"),
                            ("bad-feedback", "feedback_demoted")}
        self.assertEqual(expected_reasons, {(item["id"], item["reason"]) for item in explained["filtered_items"]})

        pack = self.pack(cwd=str(self.root), explain=True)
        self.assertTrue(expected_reasons <= {(item["id"], item["reason"]) for item in pack["filtered_items"]})
        self.assertEqual(set(pack["source_ids"]), {item["id"] for item in pack["explanations"]})
        self.assertEqual(1, pack["filtered_summary"]["anchor_demoted_count"])
        self.assertEqual(1, pack["filtered_summary"]["feedback_demoted_count"])
        small = self.pack(cwd=str(self.root), explain=True, budget_tokens=1)
        self.assertIn(("clean", "budget_exceeded"), {(item["id"], item["reason"]) for item in small["filtered_items"]})
        self.assertEqual([], small["source_ids"])
        self.assertEqual([], small["explanations"])

        public_search = self.m.search_memories({**args, "agent": "chatgpt", "explain": True})
        public_pack = self.pack(agent="chatgpt", cwd=str(self.root), explain=True)
        public_log = json.loads(self.log.read_text().splitlines()[-1])
        for result in (public_search, public_pack, public_log):
            self.assertNotIn("hidden-identity", json.dumps(result))
            self.assertNotIn("Distinct buried title", json.dumps(result))
            self.assertNotIn("Reference label", json.dumps(result))
            self.assertNotIn("wiki/nodes/reference.md", json.dumps(result))
        self.assertEqual(2, public_search["denied_count"])
        self.assertGreater(public_pack["denied_count"], 0)
        self.assertEqual(public_pack["denied_count"], public_log["filtered_summary"]["denied_count"])

    def test_mcp_schemas_and_explained_pack_keep_markdown_as_first_block(self):
        self.memory("fixture")
        schemas = {tool["name"]: tool["inputSchema"]["properties"] for tool in self.m.tool_schemas()}
        self.assertIn("explain", schemas["memory.search"])
        self.assertIn("explain", schemas["memory.context_pack"])
        self.assertTrue(schemas["memory.context_pack"]["record_log"]["default"])
        self.assertFalse(any("evolve" in name for name in schemas))
        reply = self.m.call_tool("memory.context_pack", {"task": "sharedneedle", "explain": True, "record_log": False})
        markdown, audit = reply["content"]
        self.assertIn("# Agent Memory Context Pack", markdown["text"])
        self.assertIn("fixture", json.loads(audit["text"])["source_ids"])
        self.assertFalse(self.log.exists())

    def test_why_checks_disk_hash_and_status_even_before_index_refresh(self):
        self.install_cli()
        edited = self.memory("edited")
        superseded = self.memory("superseded")
        self.memory("recalled")
        gone = self.memory("gone")
        pack = self.pack()
        before = self.cli("memory", "why", pack["pack_id"])
        self.assertFalse(before["drift_detected"])
        self.assertEqual(pack["source_ids"], before["source_ids"])
        with edited.open("a") as handle:
            handle.write("Additional context.\n")
        superseded.write_text(superseded.read_text().replace('status: "active"', 'status: "superseded"'))
        stale_index = self.cli("memory", "why", pack["pack_id"])
        statuses = {item["id"]: item for item in stale_index["sources"]}
        self.assertEqual("active", statuses["superseded"]["indexed_status"])
        self.assertEqual("superseded", statuses["superseded"]["status"])
        self.cli("memory", "recall", "recalled", "--reason", "Retirement verified")
        gone.unlink()
        result = self.cli("memory", "why", pack["pack_id"])
        self.assertTrue(result["drift_detected"])
        sources = {item["id"]: item for item in result["sources"]}
        self.assertNotEqual(sources["edited"]["logged_hash"], sources["edited"]["current_hash"])
        self.assertEqual("active", sources["edited"]["status"])
        self.assertEqual("superseded", sources["superseded"]["indexed_status"])
        self.assertEqual("recalled", sources["recalled"]["indexed_status"])
        self.assertIsNone(sources["gone"]["current_hash"])
        self.assertEqual({"edited", "superseded", "recalled", "gone"},
                         {ident for ident, source in sources.items() if source["drift_detected"]})
        self.assertIn("Pack not found", self.cli("memory", "why", "ctx_123", status=1)["error"])

    def test_history_walks_links_in_both_directions_and_follows_git_rename(self):
        self.install_cli()
        self.memory("first", status="superseded", superseded_by="middle", updated_at="2026-01-02")
        middle = self.memory("middle", status="superseded", updated_at="2026-01-03")
        self.memory("last", supersedes=["middle"], updated_at="2026-01-04")
        old_path, new_path = "wiki/nodes/original.md", "wiki/nodes/middle.md"
        raw = middle.read_bytes()
        revisions = (
            "commit refs/heads/trace-fixture\nmark :1\ncommitter Test <trace@example.com> 1767225600 +0000\n"
            f"data 3\nAdd\nM 100644 inline {old_path}\ndata {len(raw)}\n"
        ).encode() + raw + (
            "\ncommit refs/heads/trace-fixture\ncommitter Test <trace@example.com> 1767312000 +0000\n"
            f"data 6\nRename\nfrom :1\nR {old_path} {new_path}\n\ndone\n"
        ).encode()
        subprocess.run(["git", "fast-import", "--quiet"], cwd=self.root, input=revisions, check=True)
        self.run_git("symbolic-ref", "HEAD", "refs/heads/trace-fixture")
        self.run_git("read-tree", "HEAD")

        result = self.cli("memory", "history", new_path)
        self.assertEqual("middle", result["id"])
        self.assertEqual(["first", "middle", "last"], [note["id"] for note in result["chain"]])
        self.assertEqual([], result["chain"][0]["git_commits"])
        self.assertEqual(["Rename", "Add"], [commit["subject"] for commit in result["chain"][1]["git_commits"]])
        self.assertEqual(["Add", "Rename"], [event["subject"] for event in result["events"] if event["event"] == "git_commit"])
        self.assertEqual(result["chain"], self.cli("memory", "history", "last")["chain"])

    def test_impact_aggregates_recalls_and_navigation_manifests(self):
        self.install_cli()
        self.memory("tracked-note")
        first = self.pack(task="sharedneedle first recall")
        self.pack(task="sharedneedle excluded test", record_log=False)
        second = self.pack(task="sharedneedle second recall")
        self.write("exports/codex/example/MEMORY.json", json.dumps({
            "source_ids": ["tracked-note"], "agent": "codex", "project": "example",
        }))
        self.write("exports/index.json", json.dumps({"example": {"source_ids": ["tracked-note"]}}))
        self.write("exports/gemini/elsewhere/MEMORY.json", '{"source_ids": ["unrelated"]}')
        result = self.cli("memory", "impact", "tracked-note")
        self.assertEqual(2, result["recall_count"])
        self.assertEqual([first["pack_id"], second["pack_id"]], [pack["pack_id"] for pack in result["packs"]])
        self.assertEqual(result["packs"][-1]["created_at"], result["last_recalled_at"])
        self.assertEqual(["exports/codex/example/MEMORY.json", "exports/index.json"],
                         [entry["path"] for entry in result["affected_exports"]])

    def test_renew_previews_then_updates_only_the_two_frontmatter_fields(self):
        self.install_cli()
        healthy = self.memory("healthy", anchors=["src/present.py"], last_validated_at="2020-01-01",
                              authority_level="hard_rule")
        original = healthy.read_bytes().replace(b"\n", b"\r\n") + b"\r\n  Trailing spaces  \r\n\r\n"
        healthy.write_bytes(original)
        misleading = self.memory("misleading")
        missing = self.memory("missing", anchors=["src/missing.py"])
        invalid = self.memory("invalid", anchors=["../outside"])
        self.memory("no-helpful")
        self.feedback(*((ident, "helpful") for ident in ("healthy", "misleading", "missing", "invalid")),
                      ("misleading", "misleading"))
        protected = {path: path.read_bytes() for path in (misleading, missing, invalid)}
        self.pack()
        self.pack()

        with tempfile.TemporaryDirectory() as repository:
            anchor = Path(repository) / "src/present.py"
            anchor.parent.mkdir()
            anchor.touch()
            self.assertEqual([], self.cli("evolve", "renew")["eligible"])
            preview = self.cli("evolve", "renew", "--repo", repository)
            self.assertFalse(preview["applied"])
            self.assertEqual(["healthy"], [candidate["id"] for candidate in preview["eligible"]])
            self.assertEqual(original, healthy.read_bytes())
            self.assertFalse((self.root / "inbox/transactions").exists())
            applied = self.cli("evolve", "renew", "--repo", repository, "--apply")
            self.assertTrue(applied["applied"])
            self.assertEqual(["wiki/nodes/healthy.md"], applied["updated_paths"])
            self.assertEqual([], self.cli("evolve", "renew", "--repo", repository, "--apply")["updated_paths"])

        today = date.today().isoformat()
        self.assertEqual(original.replace(b'"2020-01-01"', f'"{today}"'.encode()), healthy.read_bytes())
        self.assertEqual(protected, {path: path.read_bytes() for path in protected})
        with closing(self.m.connect_db()) as conn:
            self.assertEqual((today, "hard_rule"), tuple(conn.execute(
                "SELECT last_validated_at, authority_level FROM memories WHERE id = 'healthy'",
            ).fetchone()))
        journal, = (self.root / "inbox/transactions").glob("renew-*.json")
        self.assertEqual("committed", json.loads(journal.read_text())["state"])

    def test_renew_recovers_original_bytes_if_index_refresh_fails(self):
        memory = self.memory("rollback")
        original = memory.read_bytes().replace(b"\n", b"\r\n")
        memory.write_bytes(original)
        refresh = self.m._refresh_index
        with patch.object(self.m, "_refresh_index", side_effect=[refresh(), OSError("fixture index failure"), {}]):
            with self.assertRaisesRegex(OSError, "fixture index failure"):
                memory_evolve.renew(self.root, self.m, apply=True, min_recalls=0, min_helpful=0)
        self.assertEqual(original, memory.read_bytes())
        journal, = (self.root / "inbox/transactions").glob("renew-*.json")
        self.assertEqual("rolled_back", json.loads(journal.read_text())["state"])

    def test_propose_is_idempotent_and_respects_existing_proposals_and_rules(self):
        self.install_cli()
        rule = self.memory("rule", "example", "project", type="project_rule", authority_level="hard_rule",
                           anchors=["src/missing.py"])
        flagged = self.memory("flagged", "example", "project")
        pending = self.memory("pending", "example", "project", anchors=["missing.md"])
        unrelated = self.memory("elsewhere", "other", "project", anchors=["missing.md"])
        self.feedback(("flagged", "misleading"), ("flagged", "misleading"))
        self.write("inbox/proposals/existing.md", self.m.markdown_with_frontmatter({
            "id": "existing", "status": "proposed", "change_plan": json.dumps({"targets": {"pending": {}}}),
        }, "Existing review."))
        protected = {path: path.read_bytes() for path in (rule, flagged, pending, unrelated)}

        first = self.cli("evolve", "propose", "--project", "example")
        self.assertEqual({"flagged", "rule"}, {item["target_id"] for item in first["proposals"]})
        self.assertEqual(["pending"], first["skipped_existing"])
        for proposal in first["proposals"]:
            path = self.root / proposal["path"]
            self.assertEqual(self.root / "inbox/proposals", path.parent)
            meta, body = self.m.split_frontmatter(path.read_text())
            self.assertEqual("evolve", meta["proposed_by"])
            self.assertEqual("inferred", meta["source_trust"])
            self.assertEqual("knowledge_node", meta["type"])
            self.assertEqual("proposed", meta["status"])
            self.assertTrue(meta["review_only"])
            self.assertEqual([proposal["target_id"]], meta["evidence_refs"])
            self.assertNotIn("change_plan", meta)
            self.assertIn("Manual review is required", body)
        second = self.cli("evolve", "propose", "--project", "example")
        self.assertEqual([], second["proposals"])
        self.assertEqual(["flagged", "pending", "rule"], second["skipped_existing"])
        self.assertEqual(protected, {path: path.read_bytes() for path in protected})

    def test_golden_success_and_failure_include_diagnostics_without_logging(self):
        self.install_cli()
        self.memory("present", "example", "project")
        self.write("evals/golden/golden.yaml", """cases:
  fixture:
    project: example
    agent: codex
    task: sharedneedle
    must_include: [present]
    must_exclude: [absent]
""")
        result = self.cli("evolve", "check-golden")
        self.assertTrue(result["ok"])
        self.assertEqual(1, result["passed"])
        broken = self.write("test-golden.yaml", """cases:
  - id: fixture
    project: example
    agent: codex
    task: sharedneedle
    must_include: [absent]
    must_exclude: [present]
""")
        result = self.cli("evolve", "check-golden", "--file", str(broken), status=1)
        self.assertFalse(result["ok"])
        self.assertEqual(1, result["failed"])
        self.assertEqual(["absent"], result["cases"][0]["missing_ids"])
        self.assertEqual(["present"], result["cases"][0]["suspect_recall_ids"])
        self.assertFalse(self.log.exists())
