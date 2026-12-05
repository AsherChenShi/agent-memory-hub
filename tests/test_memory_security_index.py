from contextlib import closing, redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import test_memory_foundation as foundation


class SecurityIndexTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "policies").mkdir()
        shutil.copy2(foundation.ROOT / "policies/agent-permissions.yaml", self.root / "policies")
        self.mcp = foundation.load("memory_security_index_test", foundation.ROOT / "bin/agent-memory-mcp")
        self.mcp.ROOT = self.root
        self.mcp.DB_PATH = self.root / "indexes/memory.sqlite"
        environment = patch.dict(os.environ, {
            "AGENT_MEMORY_BOUND_AGENT": "",
            "AGENT_MEMORY_DEFAULT_AGENT": "",
            "AGENT_MEMORY_TEAM_VAULT": "",
        })
        environment.start()
        self.addCleanup(environment.stop)

    def note(self, ident, body, *, path=None, **overrides):
        path = path or self.root / "wiki/nodes" / f"{ident}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        metadata = dict(id=ident, title=ident, type="decision", status="active",
                        scope="global", sensitivity="public")
        metadata.update(overrides)
        path.write_text(self.mcp.markdown_with_frontmatter(metadata, body), encoding="utf-8")
        return path

    def rpc(self, name, **arguments):
        return self.mcp.handle_mcp({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": f"memory.{name}", "arguments": arguments},
        })

    def result(self, name, **arguments):
        response = self.rpc(name, **arguments)
        self.assertNotIn("error", response)
        return json.loads(response["result"]["content"][-1]["text"])

    def index_rows(self, path, ident):
        relative = path.relative_to(self.root).as_posix()
        with closing(self.mcp.connect_db()) as conn:
            return tuple(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (value,)).fetchone()[0]
                         for table, column, value in (
                             ("files", "path", relative),
                             ("memories", "path", relative),
                             ("memory_fts", "memory_id", ident),
                             ("memory_stems_fts", "memory_id", ident),
                         ))

    def test_blocked_revision_removes_committed_rows_and_clean_revision_can_return(self):
        ident = "revision"
        old_body = "obsoletebeacon reviewing"
        path = self.note(ident, old_body)
        before = self.mcp.refresh_index()
        self.assertEqual(self.index_rows(path, ident), (1, 1, 1, 1))
        self.assertEqual(self.result("search", query="obsoletebeacon")["count"], 1)
        self.assertIn(old_body, self.result("get", id_or_path=ident)["item"]["body"])
        self.assertIn(ident, self.result("context_pack", task="obsoletebeacon", record_log=False)["source_ids"])

        marker = "ghp_" + "A1b2C3d4" * 5
        self.note(ident, f"blockedbeacon {marker}", path=path)
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            result = self.mcp.refresh_index()
            self.assertEqual(result["indexed"], 0)
            self.assertEqual(result["total"], before["total"] - 1)
            self.assertTrue(path.is_file())
            self.assertEqual(self.index_rows(path, ident), (0, 0, 0, 0))
            self.assertEqual(self.result("search", query="obsoletebeacon blockedbeacon")["items"], [])
            for ref in (ident, path.relative_to(self.root).as_posix()):
                self.assertIn("memory not found", self.rpc("get", id_or_path=ref)["error"]["message"])
            pack = self.result("context_pack", task="obsoletebeacon blockedbeacon", record_log=False)
            self.assertNotIn(ident, pack["source_ids"])
        self.assertIn("high-confidence findings", stderr.getvalue())
        self.assertNotIn(marker, stderr.getvalue())

        self.note(ident, "restoredbeacon reviewing", path=path)
        self.assertEqual(self.mcp.refresh_index()["indexed"], 1)
        self.assertEqual(self.index_rows(path, ident), (1, 1, 1, 1))
        self.assertEqual(self.result("search", query="restoredbeacon")["count"], 1)

    def test_blocked_revision_with_duplicate_id_preserves_valid_note(self):
        blocked = self.note("before", "oldbeacon", path=self.root / "wiki/nodes/z-blocked.md")
        valid = self.note("survivor", "validbeacon", path=self.root / "wiki/nodes/a-valid.md")
        self.mcp.refresh_index()
        self.note("survivor", "ghp_" + "A1b2C3d4" * 5, path=blocked)
        with redirect_stderr(io.StringIO()):
            self.mcp.refresh_index()
            self.assertEqual(self.index_rows(blocked, "before"), (0, 0, 0, 0))
            self.assertEqual(self.index_rows(valid, "survivor"), (1, 1, 1, 1))
            self.assertIn("validbeacon", self.result("get", id_or_path="survivor")["item"]["body"])

    def test_unregistered_agents_can_only_recall_global_public_and_cannot_propose(self):
        self.note("global-public", "accessbeacon")
        self.note("project-public", "accessbeacon", scope="project", project="sample")
        self.note("project-classified", "accessbeacon", sensitivity="project-public")
        self.note("local-private", "accessbeacon", sensitivity="local-private")
        self.note("confidential", "accessbeacon", sensitivity="confidential")
        for agent in ("rogue_unknown_agent", "typo_agent", "   "):
            for default in ("", "antigravity"):
                with self.subTest(agent=agent, default=default), patch.dict(
                    os.environ, {"AGENT_MEMORY_DEFAULT_AGENT": default},
                ):
                    search = self.result("search", query="accessbeacon", agent=agent)
                    self.assertEqual([item["id"] for item in search["items"]], ["global-public"])
                    self.assertEqual(self.result("get", id_or_path="global-public", agent=agent)["item"]["access"],
                                     "allow")
                    for ident in ("project-public", "project-classified", "local-private", "confidential"):
                        self.assertEqual(self.result("get", id_or_path=ident, agent=agent)["access"], "deny")
                    pack = self.result("context_pack", task="accessbeacon", project="sample", agent=agent,
                                       explain=True, record_log=False)
                    self.assertEqual(pack["source_ids"], ["global-public"])
                    self.assertEqual(pack["filtered_items"], [])
                    denied = self.rpc("propose_write", title="Denied candidate", type="decision",
                                      body="Candidate body.", sensitivity="public", agent=agent)
                    self.assertIn("write_mode=none", denied["error"]["message"])
        self.assertFalse((self.root / "inbox/proposals").exists())
        self.assertFalse(self.mcp.agent_policy("rogue_unknown_agent")["cloud_processing"])
        self.assertEqual(self.mcp.agent_policy("rogue_unknown_agent", allow_fallback=False), {})

    def test_gateway_channel_permissions_are_scoped_to_gateway_cli_commands(self):
        self.note("public", "gatewaybeacon")
        self.note("project", "gatewaybeacon", scope="project", project="sample", sensitivity="project-public")
        self.note("repo", "gatewaybeacon", scope="repo", project="sample", sensitivity="project-public")
        self.note("private", "gatewaybeacon", scope="project", project="sample", sensitivity="local-private")
        for agent in ("local", "telegram", "feishu", "wechat"):
            with self.subTest(agent=agent):
                args = {"agent": agent, "query": "gatewaybeacon"}
                result = self.mcp.run_gateway_capable_cli_command("search", args)
                self.assertEqual({item["id"] for item in result["items"]}, {"public", "project"})
                self.assertEqual(self.result("search", **args)["count"], 1)
                for operation, options in (
                    ("process_captures", {"capture_id": "fixture"}),
                    ("propose_write", {"title": "Candidate", "type": "decision", "body": "Fixture."}),
                ):
                    denied = self.rpc(operation, agent=agent, **options)
                    self.assertIn("write_mode=none", denied["error"]["message"])
                self.assertEqual(self.mcp.configured_agent_policy(agent, allow_fallback=False), {})
        self.assertFalse((self.root / "inbox/proposals").exists())

    def test_bare_vault_keeps_first_party_recall_without_granting_unknown_agents_access(self):
        policy_path = self.root / "policies/agent-permissions.yaml"
        policy_path.unlink()
        self.note("public", "fallbackbeacon")
        self.note("project", "fallbackbeacon", scope="project", project="sample", sensitivity="project-public")
        self.note("private", "fallbackbeacon", sensitivity="local-private")
        for agent_args in ({}, {"agent": "codex"}, {"agent": "claude-code"}, {"agent": "gemini_cli"}):
            with self.subTest(agent_args=agent_args):
                search = self.result("search", query="fallbackbeacon", **agent_args)
                self.assertEqual({item["id"] for item in search["items"]}, {"public", "project"})
        for agent in ("rogue_unknown_agent", "typo_agent", "gemini"):
            search = self.result("search", query="fallbackbeacon", agent=agent)
            self.assertEqual([item["id"] for item in search["items"]], ["public"])
        self.assertEqual(self.mcp.configured_agent_policy("codex", allow_fallback=False), {})
        write = {"title": "Candidate", "type": "decision", "body": "Fixture."}
        self.assertIn("write_mode=none", self.rpc("propose_write", **write)["error"]["message"])

        policy_path.write_text("agents: {}\n", encoding="utf-8")
        search = self.result("search", query="fallbackbeacon", agent="codex")
        self.assertEqual([item["id"] for item in search["items"]], ["public"])

    def test_registered_agents_aliases_and_omitted_or_empty_identities_keep_access(self):
        self.note("project-rule", "policybeacon", scope="project", project="sample", sensitivity="project-public")
        self.note("restricted", "policybeacon", sensitivity="local-private")
        for agent_args, default, expected in (
            ({}, "", "codex"), ({"agent": None}, "", "codex"), ({"agent": ""}, "", "codex"),
            ({"agent": "codex"}, "antigravity", "codex"),
            ({"agent": "antigravity"}, "antigravity", "antigravity"),
            ({"agent": "gemini_cli"}, "antigravity", "gemini_cli"),
            ({"agent": "gemini-cli"}, "gemini_cli", "gemini_cli"),
            ({"agent": "claude-code"}, "claude_code", "claude_code"),
        ):
            with self.subTest(agent_args=agent_args), patch.dict(os.environ, {"AGENT_MEMORY_DEFAULT_AGENT": default}):
                result = self.result("search", query="policybeacon", project="sample", **agent_args)
                self.assertEqual(result["agent"], expected)
                self.assertEqual([item["id"] for item in result["items"]], ["project-rule"])
                self.assertEqual(self.result("get", id_or_path="restricted", **agent_args)["item"]["access"],
                                 "reference")
                pack = self.result("context_pack", task="policybeacon", project="sample",
                                   record_log=False, **agent_args)
                self.assertIn("project-rule", pack["source_ids"])
                proposal = self.result("propose_write", title="Fixture candidate", type="decision",
                                       body="Candidate body.", sensitivity="public", **agent_args)
                metadata, _ = self.mcp.split_frontmatter((self.root / proposal["path"]).read_text())
                self.assertEqual(metadata["proposed_by"], expected)


if __name__ == "__main__":
    unittest.main()
