import datetime as dt
import hmac
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_memory_foundation import ROOT, load

sys.path.insert(0, str(ROOT / "scripts"))
import memory_review_callback
from memory_emergency import EmergencyError
from memory_tiers import classify_proposal_tier


class GovernanceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        for name in ("bin", "scripts", "policies"):
            shutil.copytree(ROOT / name, self.root / name, ignore=shutil.ignore_patterns("__pycache__"))
        self.mcp = load("wp6_mcp", self.root / "bin/agent-memory-mcp")
        self.cli = load("wp6_cli", self.root / "bin/agent-memory-cli")
        self.cli._mcp = lambda: self.mcp

    def cli_command(self, *args, success=True):
        proc = subprocess.run([sys.executable, "-B", "bin/agent-memory-cli", *args],
                              cwd=self.root, text=True, capture_output=True)
        self.assertEqual(proc.returncode == 0, success, proc.stdout + proc.stderr)
        return proc

    def cli_json(self, *args, success=True):
        return json.loads(self.cli_command(*args, "--json", success=success).stdout)

    def rpc(self, name, args=None):
        return self.mcp.handle_mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                    "params": {"name": name, "arguments": args or {}}})

    def note(self, path, ident, body, **overrides):
        meta = dict(id=ident, title=ident, status="active", type="preference", scope="global",
                    sensitivity="public", proposed_by="codex", authority_level="inferred",
                    source_trust="inferred")
        meta.update(overrides)
        path = self.root / path / f"{ident}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.mcp.markdown_with_frontmatter(meta, body), encoding="utf-8")
        return path

    def proposal(self, ident, body, **overrides):
        return self.note("inbox/proposals", ident, body, status="proposed", **overrides)

    def test_emergency_status_audit_permissions_and_corrupt_state(self):
        self.assertEqual(self.cli_json("emergency", "status"),
                         dict(mode="normal", source="policy_default", reason=None, updated_at=None))
        state_file = self.root / "logs/emergency-state.json"
        rejected = self.cli_json("emergency", "set", "restricted", "--reason", "   ", success=False)
        self.assertIn("--reason", rejected["error"])
        self.assertFalse(state_file.exists())
        state = self.cli_json("emergency", "set", "restricted", "--reason", "incident review")
        self.assertEqual(state, self.cli_json("emergency", "status"))
        self.assertEqual(state["source"], "runtime_state")
        self.assertEqual(state["reason"], "incident review")
        self.assertIsNotNone(dt.datetime.fromisoformat(state["updated_at"]).tzinfo)
        self.assertEqual(state_file.stat().st_mode & 0o777, 0o600)
        audit = self.root / "logs/emergency.ndjson"
        entry = json.loads(audit.read_text())
        self.assertEqual(entry["previous_mode"], "normal")
        self.assertEqual(entry["mode"], "restricted")
        self.assertEqual(audit.stat().st_mode & 0o777, 0o600)
        for corrupt in ("not json", '{"mode":"typo"}', "null", '{"mode":"normal","reason":[]}'):
            with self.subTest(corrupt=corrupt):
                state_file.write_text(corrupt)
                state = self.cli_json("emergency", "status")
                self.assertEqual((state["mode"], state["source"]), ("restricted", "corrupt_fail_closed"))
                self.assertEqual(self.rpc("memory.propose_write")["error"]["data"]["code"], "EMERGENCY_RESTRICTED")
        state_file.unlink()
        state_file.symlink_to(self.root / "absent.json")
        self.assertEqual(self.mcp.emergency_state()["source"], "corrupt_fail_closed")
        self.cli_json("emergency", "set", "normal", "--reason", "incident closed")
        self.assertEqual([json.loads(line)["mode"] for line in audit.read_text().splitlines()],
                         ["restricted", "normal"])
        self.assertFalse(state_file.is_symlink())

    def test_restricted_reads_and_all_agent_mutations(self):
        import memory_native_task

        for ident, level in (("public", "public"), ("project", "project-public"), ("private", "local-private")):
            self.note("wiki/preferences", ident, "visibility check", sensitivity=level)
        self.cli_json("emergency", "set", "restricted", "--reason", "read restrictions")
        for agent in ("codex", "antigravity"):
            effective = self.mcp.agent_policy(agent)
            self.assertEqual((effective["max_sensitivity"], effective["sensitive_access"]), ("public", "deny"))
            self.assertEqual(["public"], [item["id"] for item in self.mcp.search_memories(
                {"query": "visibility", "agent": agent})["items"]])
            self.assertEqual(["public"], self.mcp.context_pack({"task": "visibility", "agent": agent})["source_ids"])
            self.assertEqual("deny", self.mcp.get_memory({"id": "private", "agent": agent})["access"])
        names = ("propose_write", "capture_link", "capture_text", "process_captures", "task_post",
                 "episodes_import", "dream_next", "dream_prepare", "dream_refine", "dream_submit")
        for name in names:
            with self.subTest(name=name):
                response = self.rpc(f"memory.{name}")
                self.assertEqual(response["error"]["data"]["code"], "EMERGENCY_RESTRICTED")
        for name in names[:5]:
            with self.subTest(direct=name), self.assertRaisesRegex(EmergencyError, "EMERGENCY_RESTRICTED"):
                getattr(self.mcp, name)({})
        for function, args in ((memory_native_task.next_job, ()), (memory_native_task.refine, ("run", "", [])),
                               (memory_native_task.submit, ("run", "", {}))):
            with self.subTest(direct=function.__name__), self.assertRaisesRegex(EmergencyError, "EMERGENCY_RESTRICTED"):
                function(self.root, self.mcp, *args)
        self.assertFalse((self.root / "inbox").exists())
        self.assertFalse((self.root / "sources").exists())

    def test_restricted_episode_reads_are_public_only(self):
        import memory_episodes

        for ident, level in (("pub-session", "public"), ("project-session", "project-public"),
                             ("private-session", "local-private")):
            path = self.root / f"{ident}.jsonl"
            path.write_text(json.dumps(dict(session_id=ident, event_id="event", kind="user_message",
                                           timestamp="2025-01-02T00:00:00Z", content="episode visibility")) + "\n")
            memory_episodes.import_episode(self.root, path, "sample", level)
        self.cli_json("emergency", "set", "restricted", "--reason", "read restrictions")
        result = self.rpc("memory.episodes_search", {"project": "sample", "query": "visibility"})
        items = json.loads(result["result"]["content"][0]["text"])["items"]
        self.assertEqual(["pub-session"], [item["session_id"] for item in items])
        denied = self.rpc("memory.episodes_get", {"project": "sample", "ref": "project-session:event"})
        self.assertIn("episode denied", denied["error"]["message"])

    def test_shutdown_blocks_stdio_calls_but_keeps_discovery(self):
        self.cli_json("emergency", "set", "shutdown", "--reason", "pause all agent tools")
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]
        names = [schema["name"] for schema in self.mcp.tool_schemas()]
        for number, name in enumerate([*names, "memory.missing", []], start=2):
            requests.append({"jsonrpc": "2.0", "id": number, "method": "tools/call", "params": {"name": name}})
        proc = subprocess.run([sys.executable, "-B", "bin/agent-memory-mcp", "serve"], cwd=self.root,
                              text=True, input="".join(json.dumps(item) + "\n" for item in requests),
                              capture_output=True, check=True)
        discovery, *results = map(json.loads, proc.stdout.splitlines())
        listed = {schema["name"] for schema in discovery["result"]["tools"]}
        self.assertEqual(listed, set(names))
        self.assertFalse({"memory.recall", "memory.emergency_set", "memory.approve_batch"} & listed)
        self.assertEqual(len(results), len(names) + 2)
        self.assertTrue(all(result["error"]["data"]["code"] == "MCP_SHUTDOWN" for result in results))
        with self.assertRaisesRegex(EmergencyError, "MCP_SHUTDOWN"):
            self.mcp.search_memories({})

    def test_recall_updates_journal_index_and_obsidian(self):
        path = self.note("wiki/preferences", "recallable", "retirement marker\n\n## Lineage\n- Prior link\n\n## End")
        self.note("profile", "outside", "outside wiki")
        (self.root / "obsidian").mkdir()
        self.assertIn("recallable", self.mcp.context_pack({"task": "retirement marker"})["source_ids"])
        self.assertTrue(self.cli_json("memory", "recall", "outside", "--reason", "reviewed",
                                      success=False)["error"])
        self.assertTrue(self.cli_json("memory", "recall", "recallable", "--reason", " ",
                                      success=False)["error"])
        result = self.cli_json("memory", "recall", "recallable", "--reason", "obsolete preference")
        self.assertEqual("recalled", result["status"])
        meta, body = self.mcp.split_frontmatter(path.read_text())
        self.assertEqual("recalled", meta["status"])
        self.assertEqual("obsolete preference", meta["recall_reason"])
        self.assertEqual(dt.date.today().isoformat(), meta["recalled_at"])
        self.assertEqual(meta["recalled_at"], meta["updated_at"])
        self.assertIn("## Lineage\n- Prior link\n- Recalled: obsolete preference\n\n## End", body)
        journal = json.loads((self.root / "inbox/transactions/recall-recallable.json").read_text())
        self.assertEqual((journal["state"], journal["operation"]), ("committed", "recall"))
        self.assertEqual(path.read_text(), journal["files"][result["path"]]["after"])
        self.assertNotIn("recallable", self.mcp.context_pack({"task": "retirement marker"})["source_ids"])
        self.assertEqual([], self.mcp.search_memories({"query": "retirement marker"})["items"])
        self.assertTrue((self.root / "obsidian/Dashboard.md").is_file())
        self.assertTrue(self.cli_json("memory", "recall", "recallable", "--reason", "repeat",
                                      success=False)["error"])

    def test_recall_recovers_from_interruption_after_the_write(self):
        path = self.note("wiki/preferences", "interrupted", "interrupted recall")
        original = path.read_text()

        class Interruption(BaseException):
            pass

        with patch.object(self.mcp, "_refresh_index", side_effect=Interruption):
            with self.assertRaises(Interruption):
                self.cli.main(["memory", "recall", "interrupted", "--reason", "incident"])
        journal = self.root / "inbox/transactions/recall-interrupted.json"
        self.assertEqual("prepared", json.loads(journal.read_text())["state"])
        self.assertEqual("recalled", self.mcp.split_frontmatter(path.read_text())[0]["status"])
        self.assertEqual("interrupted", self.mcp.search_memories({"query": "interrupted"})["items"][0]["id"])
        self.assertEqual(original, path.read_text())
        self.assertEqual("rolled_back", json.loads(journal.read_text())["state"])

    def test_tier_classification(self):
        base = dict(type="preference", scope="personal", sensitivity="local-private", proposed_by="codex")
        policy = lambda agent: self.mcp.configured_agent_policy(agent, allow_fallback=False)
        self.assertEqual("L1", classify_proposal_tier(base, [], policy))
        for overrides in ({"type": "project_rule"}, {"authority_level": "hard_rule"},
                          {"authority_level": "project_rule"}, {"source_trust": "external"},
                          {"scope": "repo"}, {"scope": "cross-project"}, {"review_scope": "cross-project"},
                          {"review_scope": {"scope": "cross-project"}}, {"review_scope": {"cross_project": True}}):
            with self.subTest(overrides=overrides):
                self.assertEqual("L3", classify_proposal_tier(base | overrides, [], policy))
        for overrides in ({"type": "decision"}, {"scope": "project"}, {"sensitivity": "confidential"},
                          {"sensitivity": "secret"}, {"sensitivity": "unexpected"},
                          {"proposed_by": "unknown"}, {"proposed_by": "chatgpt"}):
            with self.subTest(overrides=overrides):
                self.assertEqual("L2", classify_proposal_tier(base | overrides, [], policy))
        self.assertEqual("L2", classify_proposal_tier(base, [{"id": "similar"}], policy))

    def test_batch_requires_both_flags_and_rechecks_conflicts_under_lock(self):
        self.note("wiki/preferences", "hidden", "cerulean scarf", title="Cerulean scarf",
                  sensitivity="local-private", agent_visibility={"codex": False})
        first = self.proposal("a-clean", "mint tea", title="Mint tea", project="chosen")
        duplicate = self.proposal("b-same", "mint tea", title="Mint tea", project="chosen")
        other = self.proposal("c-other", "piano", project="different")
        conflict = self.proposal("d-conflict", "cerulean scarf", title="Cerulean scarf", project="chosen")
        medium = self.proposal("e-decision", "library", type="decision", project="chosen")
        strict = self.proposal("f-strict", "orchard", type="project_rule", project="chosen")
        correcting = self.proposal("g-change", "museum", change_plan='{"operation":"retract","targets":{"hidden":{}}}')
        command = ("proposals", "approve-batch")
        for flags, required in ((("--tier", "L1"), "--confirmed"), (("--confirmed",), "--tier"),
                                (("--tier", "L1", "--confirm"), "--confirm"),
                                (("--tier", "L2", "--confirmed"), "L1"), (("--tier", "L3", "--confirmed"), "L1")):
            proc = self.cli_command(*command, *flags, success=False)
            self.assertIn(required, proc.stderr)
            self.assertTrue(first.is_file())
        rows = json.loads(self.cli_command("proposals", "list", "--no-similar").stdout)["proposals"]
        self.assertEqual({row["id"]: row["tier"] for row in rows}, {
            "a-clean": "L1", "b-same": "L1", "c-other": "L1", "d-conflict": "L2",
            "e-decision": "L2", "f-strict": "L3", "g-change": "L2",
        })
        flags = ("--tier", "L1", "--confirmed", "--by", "test-reviewer", "--project", "chosen")
        result = self.cli_json(*command, *flags)
        self.assertEqual({"count": 1, "approved": ["a-clean"]}, result)
        self.assertFalse(first.exists())
        self.assertTrue(all(path.is_file() for path in (duplicate, other, conflict, medium, strict, correcting)))
        recorded = self.root / "wiki/preferences/a-clean.md"
        self.assertEqual("test-reviewer", self.mcp.split_frontmatter(recorded.read_text())[0]["approved_by"])
        self.assertEqual({"count": 0, "approved": []}, self.cli_json(*command, *flags))

    def test_digest_and_obsidian_export_tiers_and_emergency(self):
        self.proposal("l1", "mint tea", title="Mint tea")
        self.proposal("l2", "visual layout " * 90, type="decision", title="Layout")
        self.proposal("l3", "workspace rules", type="project_rule", title="Workspace")
        card = self.cli_json("proposals", "digest", "--format", "feishu-card")
        self.assertEqual("plain_text", card["header"]["title"]["tag"])
        content, actions = card["elements"]
        self.assertEqual("div", content["tag"])
        self.assertIn("[L2] Layout\nl2 · decision\n", content["text"]["content"])
        self.assertLess(len(content["text"]["content"]), 300)
        self.assertEqual("action", actions["tag"])
        self.assertEqual([{"action": action, "proposal_id": "l2", "tier": "L2"}
                          for action in ("approve", "reject")], [button["value"] for button in actions["actions"]])
        limited = self.cli_json("proposals", "digest", "--tier", "all", "--limit", "1", "--format", "feishu-card")
        self.assertEqual(2, len(limited["elements"]))
        self.assertIn("[L1] Mint tea", limited["elements"][0]["text"]["content"])
        state = self.cli_json("emergency", "set", "restricted", "--reason", "inspect exposure")
        data = json.loads(self.cli_command("obsidian", "data").stdout)
        self.assertEqual(state, data["emergency"])
        self.assertEqual({"l1": "L1", "l2": "L2", "l3": "L3"},
                         {item["id"]: item["tier"] for item in data["proposals"]})
        self.cli_command("obsidian", "sync")
        dashboard = (self.root / "obsidian/Dashboard.md").read_text()
        self.assertIn("> [!warning] Emergency mode: restricted", dashboard)
        self.assertIn("> inspect exposure", dashboard)
        for tier in ("L1", "L2", "L3"):
            self.assertIn(f"- [{tier}] [[inbox/proposals/{tier.lower()}|", dashboard)

    def test_signed_callback_approves_only_eligible_tiers_and_requires_rejection_reason(self):
        l1 = self.proposal("l1", "mint tea")
        l2 = self.proposal("l2", "visual layout", type="decision")
        l3 = self.proposal("l3", "workspace rules", type="project_rule")
        reject = self.proposal("reject-me", "duplicate record", type="decision")
        fixture_key = b"offline test fixture"

        def signature(payload):
            raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            return hmac.new(fixture_key, raw, "sha256").hexdigest()

        def apply(payload):
            return memory_review_callback.verify_and_apply(self.root, payload, signature(payload), fixture_key)

        payload = {"action": "approve", "proposal_id": "l1", "tier": "L1"}
        for invalid in (None, "0" * 64, signature(payload | {"proposal_id": "l2"})):
            with self.assertRaisesRegex(PermissionError, "HMAC"):
                memory_review_callback.verify_and_apply(self.root, payload, invalid, fixture_key)
            self.assertTrue(l1.is_file())
        with patch.object(memory_review_callback.secret_backend, "get_secret", return_value=fixture_key) as backend:
            result = memory_review_callback.verify_and_apply(self.root, payload, signature(payload))
            self.assertEqual("l1", result["approved"])
            backend.assert_called_once_with(memory_review_callback.DEFAULT_SIGNING_REF)
        self.assertFalse(l1.exists())
        self.assertEqual("l2", apply(payload | {"proposal_id": "l2", "tier": "L2"})["approved"])
        self.assertFalse(l2.exists())
        with self.assertRaisesRegex(PermissionError, "L3 proposals require local review"):
            apply(payload | {"proposal_id": "l3", "tier": "L1"})
        self.assertTrue(l3.is_file())
        with self.assertRaisesRegex(ValueError, "proposal not found"):
            apply(payload)
        with self.assertRaisesRegex(ValueError, "invalid identifier"):
            apply(payload | {"proposal_id": "../../../wiki/preferences/l1"})
        with self.assertRaisesRegex(ValueError, "invalid review action"):
            apply(payload | {"action": "recall"})
        rejection = {"action": "reject", "proposal_id": "reject-me", "tier": "L2"}
        with self.assertRaisesRegex(ValueError, "non-empty reason"):
            apply(rejection)
        self.assertTrue(reject.is_file())
        self.assertEqual("reject-me", apply(rejection | {"reason": "重复记录"})["rejected"])
        self.assertFalse(reject.is_file())
        rejected = self.root / "inbox/rejected/reject-me.md"
        self.assertEqual("重复记录", self.mcp.split_frontmatter(rejected.read_text())[0]["reject_reason"])
        journal = json.loads((self.root / "inbox/transactions/reject-reject-me.json").read_text())
        self.assertEqual((journal["state"], journal["operation"]), ("committed", "reject"))


if __name__ == "__main__":
    unittest.main()
