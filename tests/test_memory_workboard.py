import datetime as dt
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_memory_foundation as foundation


class MemoryWorkboardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = foundation.ROOT
        shutil.copytree(self.repo / "policies", self.root / "policies")
        self.mcp = foundation.load("memory_workboard_test", self.repo / "bin/agent-memory-mcp")
        self.mcp.ROOT = self.root
        self.mcp.DB_PATH = self.root / "indexes/memory.sqlite"
        self.workboard = self.mcp.memory_workboard
        self.directory = self.root / "reports/workboard"

    def post(self, note="Handoff ready.", task_id="handoff", agent="codex", **options):
        return self.mcp.task_post(dict(agent=agent, task_id=task_id, note=note, **options))

    def read(self, task_id="handoff", agent="codex"):
        return self.mcp.task_read(dict(agent=agent, task_id=task_id))

    def install_cli(self):
        for directory in ("bin", "scripts"):
            shutil.copytree(self.repo / directory, self.root / directory,
                            ignore=shutil.ignore_patterns("__pycache__"))

    def cli(self, *args, code=0, json_output=True):
        command = [sys.executable, "-B", str(self.root / "bin/agent-memory-cli"), *args]
        if json_output:
            command.append("--json")
        reply = subprocess.run(command, cwd=self.root, capture_output=True, text=True, timeout=20)
        self.assertEqual(reply.returncode, code, reply.stdout + reply.stderr)
        return json.loads(reply.stdout) if json_output else reply.stdout

    def test_mcp_stdio_relays_between_agents(self):
        self.install_cli()
        requests = [{"method": "tools/list"}]
        for name, args in (
            ("memory.task_post", {"agent": "antigravity", "note": "Review the patch.\nTests passed."}),
            ("memory.task_post", {"agent": "codex", "note": "Reviewed. Ready for the next step."}),
            ("memory.task_read", {"agent": "codex"}),
            ("memory.task_read", {"agent": "antigravity"}),
        ):
            requests.append({"method": "tools/call", "params": {
                "name": name, "arguments": dict(task_id="WP-4", **args),
            }})
        wire = "\n".join(json.dumps(dict(jsonrpc="2.0", id=i, **req))
                         for i, req in enumerate(requests)) + "\n"
        reply = subprocess.run([sys.executable, "-B", str(self.root / "bin/agent-memory-mcp"), "serve"],
                               cwd=self.root, input=wire, capture_output=True, text=True, timeout=20)
        self.assertEqual(0, reply.returncode, reply.stderr)
        responses = [json.loads(line)["result"] for line in reply.stdout.splitlines()]
        schemas = {tool["name"]: tool["inputSchema"] for tool in responses[0]["tools"]}
        self.assertEqual({"agent", "task_id", "note"}, set(schemas["memory.task_post"]["required"]))
        self.assertEqual({"agent", "task_id"}, set(schemas["memory.task_read"]["required"]))
        self.assertIn("task_id", schemas["memory.context_pack"]["properties"])
        first, second, codex, antigravity = [
            json.loads(response["content"][0]["text"]) for response in responses[1:]
        ]
        self.assertEqual("project-public", first["sensitivity"])
        self.assertNotEqual(first["entry_id"], second["entry_id"])
        for result in (codex, antigravity):
            self.assertEqual([dict(first, access="allow"), dict(second, access="allow")], result["entries"])
            self.assertEqual(0, result["denied_count"])
        self.assertEqual(0o600, stat.S_IMODE((self.directory / "WP-4.json").stat().st_mode))

    def test_agent_policy_controls_scope_sensitivity_and_writes(self):
        for agent in ("chatgpt", "gemini", "gemini-web", "misspelled-agent"):
            with self.subTest(agent=agent), self.assertRaises(PermissionError):
                self.post(agent=agent, sensitivity="public")
        with self.assertRaises(ValueError):
            self.post(agent="   ")
        for sensitivity in ("confidential", "secret"):
            with self.subTest(sensitivity=sensitivity), self.assertRaises(PermissionError):
                self.post(sensitivity=sensitivity)
        with self.assertRaises(ValueError):
            self.post(sensitivity="unrecognized")
        self.post("restricted detail", sensitivity="local-private")
        self.post("public label, project scope", sensitivity="public", project="test-project")
        public = self.post("global public handoff", sensitivity="public")
        readonly = self.read(agent="chatgpt")
        self.assertEqual([dict(public, access="allow")], readonly["entries"])
        self.assertEqual(2, readonly["denied_count"])
        workboard_entry = self.read(agent="antigravity")["entries"][0]
        self.assertEqual("reference", workboard_entry["access"])
        self.assertEqual(self.workboard.REFERENCE_SUMMARY, workboard_entry["summary"])
        self.assertNotIn("note", workboard_entry)
        self.assertNotIn("restricted detail", json.dumps(workboard_entry))
        with self.assertRaises(PermissionError):
            self.read(agent="misspelled-agent")

    def test_policy_caps_default_and_redacts_above_reader_cap(self):
        policy = self.mcp.load_policy()
        policy["agents"]["codex"]["max_sensitivity"] = "public"
        policy["agents"]["antigravity"]["max_sensitivity"] = "confidential"
        with patch.object(self.mcp, "load_policy", return_value=policy):
            self.assertEqual("public", self.post()["sensitivity"])
            self.post("confidential note", agent="antigravity", sensitivity="confidential")
            entry = self.read()["entries"][1]
            self.assertEqual("reference", entry["access"])
            self.assertNotIn("note", entry)

    def test_expiration_prunes_at_the_boundary_and_caps_ttl(self):
        start = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)
        with patch.object(self.workboard, "_now", return_value=start):
            short = self.post("short", ttl_hours=0.5)
            default = self.post("default")
            long = self.post("long", ttl_hours=400)
        self.assertEqual(start, dt.datetime.fromisoformat(short["created_at"]))
        self.assertEqual(start + dt.timedelta(hours=24), dt.datetime.fromisoformat(default["expires_at"]))
        self.assertEqual(start + dt.timedelta(hours=72), dt.datetime.fromisoformat(long["expires_at"]))
        path = self.directory / "handoff.json"
        with patch.object(self.workboard, "_now", return_value=start + dt.timedelta(hours=0.5)):
            self.assertEqual(["default", "long"], [entry["note"] for entry in self.read()["entries"]])
        self.assertEqual([default, long], json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual(0o600, stat.S_IMODE(path.stat().st_mode))
        with patch.object(self.workboard, "_now", return_value=start + dt.timedelta(hours=72)):
            self.assertEqual([], self.read()["entries"])
        self.assertFalse(path.exists())

    def test_note_identifier_and_ttl_validation(self):
        for task_id in ("", "..", "../wiki", ".hidden", "a/b", "x" * 65, "abc\n", "中文", 12):
            with self.subTest(task_id=task_id):
                with self.assertRaises(ValueError):
                    self.post(task_id=task_id)
                with self.assertRaises(ValueError):
                    self.read(task_id=task_id)
        for ttl in (0, -1, False, "2", float("inf"), float("nan")):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                self.post(ttl_hours=ttl)
        for note in ("", "  ", "界" * 1334, "a" * 4001):
            with self.subTest(length=len(note)), self.assertRaises(ValueError):
                self.post(note)
        note = "界" * 1333 + "a"
        self.assertEqual(note, self.post(note, task_id="a" * 63 + ".")["note"])

    def test_secret_prefix_and_assignment_rejected_before_writes(self):
        prefix_example = "gh" + "p_" + "q7Zs" * 9
        assignment = 'token' + ' = "' + 'Rv3bJ6T1kq8X4uW7' + '"'
        for note in (prefix_example, assignment):
            with self.subTest(rule=len(note)), self.assertRaisesRegex(ValueError, "likely secret"):
                self.post(note)
        with self.assertRaises(ValueError):
            self.post(project=prefix_example)
        with self.assertRaises(ValueError):
            self.post(task_id=prefix_example)
        self.assertFalse(self.directory.exists())

    def test_entry_limit_counts_only_active_notes(self):
        start = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)
        with patch.object(self.workboard, "_now", return_value=start):
            short = self.post("expires first", ttl_hours=1)
            for number in range(199):
                self.post(f"entry {number}")
            with self.assertRaisesRegex(ValueError, "200 active"):
                self.post("no space")
        with patch.object(self.workboard, "_now", return_value=start + dt.timedelta(hours=1)):
            replacement = self.post("available slot")
            ids = [entry["entry_id"] for entry in self.read()["entries"]]
        self.assertEqual(200, len(ids))
        self.assertNotIn(short["entry_id"], ids)
        self.assertIn(replacement["entry_id"], ids)

    def test_context_pack_includes_only_whole_authorized_notes_within_budget(self):
        search = patch.object(self.mcp, "search_candidates", side_effect=lambda *args, **kwargs: {
            "items": [], "denied_count": 0,
        })
        search.start()
        self.addCleanup(search.stop)
        private = "private-detail-that-must-stay-hidden"
        self.post(private, sensitivity="local-private")
        self.post("界" * 700)
        self.post("handoff complete\nline two")
        args = {"task": "review", "agent": "antigravity", "budget_tokens": 400}
        for task_id in (None, "", "another-task"):
            self.assertNotIn("## Task Workboard", self.mcp.context_pack(dict(args, task_id=task_id))["content"])

        baseline = self.mcp.context_pack(args)
        pack = self.mcp.context_pack(dict(args, task_id="handoff"))
        self.assertEqual(1, pack["content"].count("## Task Workboard"))
        workboard_content = pack["content"].split("## Task Workboard", 1)[1]
        self.assertIn("handoff complete\n  line two", workboard_content)
        self.assertIn(self.workboard.REFERENCE_SUMMARY, workboard_content)
        self.assertNotIn(private, pack["content"])
        self.assertNotIn("界", pack["content"])
        self.assertLessEqual(pack["estimated_tokens"], args["budget_tokens"])
        self.assertEqual(baseline["redacted_count"] + 1, pack["redacted_count"])
        self.assertEqual(baseline["source_ids"], pack["source_ids"])

        bounded = self.mcp.context_pack(dict(args, task_id="handoff", budget_tokens=115))
        self.assertNotIn("## Task Workboard", bounded["content"])
        self.assertLessEqual(len(bounded["content"].encode("utf-8")), 115)
        read_only_args = dict(args, agent="chatgpt")
        baseline = self.mcp.context_pack(read_only_args)
        denied = self.mcp.context_pack(dict(read_only_args, task_id="handoff"))
        self.assertNotIn("## Task Workboard", denied["content"])
        self.assertEqual(baseline["denied_count"] + 3, denied["denied_count"])

    def test_workboard_cannot_be_recalled_as_a_memory(self):
        entry = self.post("workboardneedle")
        source = self.directory / "handoff.json"
        sidecar = self.directory / "note.md"
        sidecar.write_text("# workboardneedle", encoding="utf-8")
        alias = self.root / "workboard-alias.md"
        alias.symlink_to(sidecar)
        indexed = set(self.mcp.iter_indexable_files())
        self.assertTrue({source, sidecar, alias}.isdisjoint(indexed))
        for path in (source, sidecar, alias):
            for name in (path, path.relative_to(self.root)):
                self.assertEqual("deny", self.mcp.get_memory({"path": str(name)})["access"])
        self.assertEqual([], self.mcp.search_memories({"query": "workboardneedle"})["items"])
        with self.assertRaises(KeyError):
            self.mcp.get_memory({"id": entry["entry_id"]})

    def test_workboard_storage_rejects_symlink_to_wiki(self):
        wiki = self.root / "wiki"
        wiki.mkdir()
        (self.root / "reports").mkdir()
        self.directory.symlink_to(wiki, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symbolic links"):
            self.post()
        self.assertEqual([], list(wiki.iterdir()))

    def test_cli_lists_shows_and_prunes(self):
        self.install_cli()
        self.post("active handoff")
        with patch.object(self.workboard, "_now", return_value=dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)):
            self.post("expired handoff", task_id="stale")
        listing = self.cli("workboard", "list")
        self.assertEqual([{"task_id": "handoff", "active_count": 1}], listing["tasks"])
        self.assertEqual(1, listing["expired_count"])
        self.assertFalse((self.directory / "stale.json").exists())
        self.assertIn("active handoff", self.cli("workboard", "show", "handoff", json_output=False))
        shown = self.cli("workboard", "show", "handoff", "--agent", "chatgpt")
        self.assertEqual([], shown["entries"])
        self.assertEqual(1, shown["denied_count"])
        with patch.object(self.workboard, "_now", return_value=dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)):
            self.post(task_id="another-stale")
        self.assertEqual(1, self.cli("workboard", "prune")["expired_count"])
        self.assertFalse((self.directory / "another-stale.json").exists())

    def test_cli_promotes_to_pending_proposals_with_author_and_provenance(self):
        self.install_cli()
        wiki = self.root / "wiki"
        wiki.mkdir()
        canonical = wiki / "existing.md"
        canonical.write_text("# Existing memory", encoding="utf-8")
        first = self.post("First detail", agent="antigravity", project="original-project")
        second = self.post("Second detail", project="kept-project")
        proposals = self.root / "inbox/proposals"
        missing = self.cli("workboard", "promote", "handoff", "--entry", "missing", code=1)
        self.assertIn("missing", missing["error"])
        self.assertFalse(proposals.exists())

        result = self.cli("workboard", "promote", "handoff", "--entry", first["entry_id"],
                          "--project", "override-project")
        self.assertEqual([second["entry_id"]], [entry["entry_id"] for entry in self.read()["entries"]])
        all_remaining = self.cli("workboard", "promote", "handoff")
        for promotion, entry, project in ((result, first, "override-project"),
                                           (all_remaining, second, "kept-project")):
            record, = promotion["promoted"]
            self.assertEqual(entry["entry_id"], record["entry_id"])
            path = proposals / (record["proposal_id"] + ".md")
            metadata, body = self.mcp.split_frontmatter(path.read_text(encoding="utf-8"))
            self.assertEqual("proposed", metadata["status"])
            self.assertEqual(entry["author_agent"], metadata["proposed_by"])
            self.assertEqual(entry["sensitivity"], metadata["sensitivity"])
            self.assertEqual(project, metadata["project"])
            self.assertEqual("workboard", metadata["source"])
            self.assertEqual([f"workboard:handoff:{entry['entry_id']}"], metadata["evidence_refs"])
            self.assertIn(entry["note"], body)
            self.assertEqual(0o600, stat.S_IMODE(path.stat().st_mode))
        self.assertFalse((self.directory / "handoff.json").exists())
        self.assertEqual([canonical], list(wiki.iterdir()))
        self.assertEqual("# Existing memory", canonical.read_text(encoding="utf-8"))
        pack = self.mcp.context_pack({"task": "review handoff details"})
        self.assertNotIn("First detail", pack["content"])
        self.assertNotIn("Second detail", pack["content"])

    def test_promotion_retry_reuses_pending_and_reviewed_proposals(self):
        self.install_cli()
        for state in ("pending", "rejected", "approved"):
            with self.subTest(state=state):
                entry = self.post("Interrupted handoff.", task_id=state)
                with patch.object(self.workboard, "_save", side_effect=OSError("disk unavailable")):
                    with self.assertRaises(OSError):
                        self.workboard.promote(self.root, self.mcp, state)
                self.assertEqual(entry["entry_id"], self.read(task_id=state)["entries"][0]["entry_id"])
                pending, = (self.root / "inbox/proposals").glob("*.md")
                if state == "rejected":
                    self.cli("proposals", "reject", pending.stem, "--reason", "Already tracked",
                             json_output=False)
                elif state == "approved":
                    self.cli("proposals", "approve", pending.stem, json_output=False)
                result = self.workboard.promote(self.root, self.mcp, state)
                self.assertEqual(pending.stem, result["promoted"][0]["proposal_id"])
                self.assertFalse((self.directory / f"{state}.json").exists())
                if state == "pending":
                    self.assertEqual([pending], list(pending.parent.glob("*.md")))
                    pending.unlink()
                else:
                    self.assertEqual([], list(pending.parent.glob("*.md")))


if __name__ == "__main__":
    unittest.main()
