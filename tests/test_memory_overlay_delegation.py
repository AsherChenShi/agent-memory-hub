"""WP-7 acceptance tests with disposable personal and shared vaults."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from test_memory_foundation import ROOT, load


class OverlayDelegationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.root, self.team = base / "personal", base / "team"
        self.team.mkdir()
        self.root.mkdir()
        for directory in ("bin", "scripts", "policies", "secrets"):
            shutil.copytree(ROOT / directory, self.root / directory,
                            ignore=shutil.ignore_patterns("__pycache__"))
        self.mcp = load("wp7_mcp", self.root / "bin/agent-memory-mcp")
        self.delegation = self.mcp.memory_delegation
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in ("AGENT_MEMORY_TEAM_VAULT", "AGENT_MEMORY_SECRET_BACKEND"):
            os.environ.pop(name, None)
        os.environ["AGENT_MEMORY_DELEGATION_SECRET"] = "synthetic test fixture"

    def note(self, ident, *, team=False, project="alpha", sensitivity="project-public",
             area="wiki", topic=None, authority="accepted_decision", kind="decision", body="wpseven context"):
        path = (self.team if team else self.root) / area / f"{ident}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        metadata = dict(id=ident, title=ident, status="active", type=kind, project=project,
                        scope="project" if project else "global", sensitivity=sensitivity,
                        authority_level=authority)
        if topic:
            metadata["topic_key"] = topic
        path.write_text(self.mcp.markdown_with_frontmatter(metadata, body), encoding="utf-8")
        return path

    def cli(self, *arguments, code=0):
        process = subprocess.run(
            [sys.executable, "-B", str(self.root / "bin/agent-memory-cli"), *map(str, arguments), "--json"],
            cwd=self.root, text=True, capture_output=True, timeout=20,
        )
        self.assertEqual(code, process.returncode, process.stdout + process.stderr)
        return json.loads(process.stdout)

    def issue(self, **options):
        return self.delegation.issue(self.root, "codex", self.mcp.agent_policy("codex"), "worker-1", **options)

    def rpc(self, name, **args):
        return self.mcp.handle_mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                    "params": {"name": name, "arguments": args}})

    def payload(self, name, **args):
        reply = self.rpc(name, **args)
        self.assertNotIn("error", reply)
        return json.loads(reply["result"]["content"][-1]["text"])

    def error(self, code, name, **args):
        self.assertEqual(code, self.rpc(name, **args)["error"]["data"]["code"])

    def test_overlay_cli_resolution_permissions_and_symlink_rejection(self):
        policy = self.root / "policies/overlay.yaml"
        policy.write_text(f'version: 1\nenabled: true\nteam_vault_path: "{self.team}"\n')
        original = policy.read_bytes()
        self.assertEqual("policy", self.cli("overlay", "status")["source"])
        self.assertEqual("runtime", self.cli("overlay", "attach", "../team")["source"])
        state = self.root / "logs/overlay-state.json"
        self.assertEqual(0o600, stat.S_IMODE(state.stat().st_mode))
        self.assertFalse(self.cli("overlay", "detach")["enabled"])
        self.assertEqual(original, policy.read_bytes())
        os.environ["AGENT_MEMORY_TEAM_VAULT"] = str(self.team)
        self.assertEqual("environment", self.cli("overlay", "status")["source"])
        shortcut = self.root.parent / "shortcut"
        shortcut.symlink_to(self.team, target_is_directory=True)
        for path in (shortcut, shortcut / "wiki", self.root, self.root.parent):
            with self.subTest(path=path):
                self.cli("overlay", "attach", path, code=1)

    def test_merge_firewall_and_cross_layer_authority(self):
        self.cli("overlay", "attach", self.team)
        self.note("rule", team=True, topic="release.review", authority="project_rule", kind="project_rule",
                  body="Mandatory approval")
        self.note("personal_rule", topic="release.review", authority="hard_rule")
        self.note("personal_pref", topic="release.review", kind="preference")
        self.note("shared_peer", team=True, topic="retention")
        self.note("personal_peer", topic="retention")
        self.note("local_note", sensitivity="local-private")
        for level in ("local-private", "confidential", "secret", "unknown"):
            self.note("shared_" + level, team=True, sensitivity=level)
        outside = self.note("escaped")
        (self.team / "wiki/link.md").symlink_to(outside)
        (self.root / "wiki/team_link.md").symlink_to(self.team / "wiki/shared_confidential.md")
        self.note("hidden", team=True, area="wiki/.hidden")
        self.note("inbox", team=True, area="projects/inbox")
        self.note("raw", team=True, area="sources")
        self.note("project_note", team=True, area="projects/alpha")
        result = self.mcp.search_memories(dict(query="wpseven", project="alpha", explain=True, limit=50))
        layers = {item["id"]: item["layer"] for item in result["items"]}
        self.assertEqual({"shared_peer": "team", "personal_peer": "personal", "local_note": "personal",
                          "escaped": "personal", "project_note": "team"}, layers)
        self.assertEqual(4, result["team_firewall_blocked"])
        reasons = {i["id"]: i["reason"] for i in result["filtered_items"]}
        for ident in ("personal_rule", "personal_pref"):
            self.assertEqual("overridden_by_team_rule", reasons[ident])
        items = {item["id"]: item for item in result["items"]}
        self.assertEqual(["personal_peer"], items["shared_peer"]["conflict_with"])
        pack = self.mcp.context_pack(dict(task="wpseven", project="alpha", explain=True, record_log=True))
        self.assertIn("Mandatory approval", pack["content"])
        self.assertIn("team", pack["content"])
        self.assertNotIn("personal_pref", pack["source_ids"])
        self.assertEqual(4, pack["team_firewall_blocked"])
        self.assertEqual("team", self.mcp.get_memory({"id": "rule"})["item"]["layer"])
        from memory_trace import why
        sources = why(self.root, self.mcp, pack["pack_id"])["sources"]
        self.assertFalse(next(source for source in sources if source["id"] == "rule")["drift_detected"])
        self.cli("overlay", "detach")
        sources = why(self.root, self.mcp, pack["pack_id"])["sources"]
        self.assertTrue(next(source for source in sources if source["id"] == "rule")["drift_detected"])
        with self.mcp.connect_db() as db:
            self.assertIsNone(db.execute("SELECT id FROM memories WHERE id = 'rule'").fetchone())

    def test_personal_writes_keep_shared_vault_untouched(self):
        os.environ["AGENT_MEMORY_TEAM_VAULT"] = str(self.team)
        self.note("shared", team=True)
        before = {p.relative_to(self.team): p.read_bytes() for p in self.team.rglob("*") if p.is_file()}
        for result in (
            self.mcp.propose_write(dict(title="Personal decision", body="Keep locally.")),
            self.mcp.capture_text(dict(text="Local text source.")),
            self.mcp.capture_link(dict(url="https://example.com/reference", no_fetch=True)),
            self.mcp.task_post(dict(agent="codex", task_id="handoff", note="Personal handoff.")),
        ):
            if "path" in result:
                self.assertTrue((self.root / result["path"]).is_file())
        self.assertEqual(before, {p.relative_to(self.team): p.read_bytes() for p in self.team.rglob("*") if p.is_file()})
        shutil.rmtree(self.root / "sources")
        (self.root / "sources").symlink_to(self.team, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.mcp.capture_text(dict(text="Must not follow the symlink."))
        self.assertEqual(before, {p.relative_to(self.team): p.read_bytes() for p in self.team.rglob("*") if p.is_file()})

    def test_issue_verify_revoke_and_parent_cap(self):
        result = self.cli("delegation", "issue", "--parent", "claude-code", "--worker", "worker.1",
                          "--max-sensitivity", "project-public", "--ttl-minutes", 500)
        claims = self.cli("delegation", "verify", result["delegation_token"])
        self.assertEqual("claude_code", claims["parent"])
        self.assertEqual("none", claims["write_mode"])
        with self.assertRaisesRegex(PermissionError, "Invalid, expired or revoked"):
            self.delegation.verify(self.team, result["delegation_token"])
        self.assertEqual(240 * 60, claims["exp"] - claims["iat"])
        self.cli("delegation", "revoke", result["delegation_token"], "--reason", "task done")
        revocations = self.root / "logs/delegation-revoked.json"
        self.assertEqual(0o600, stat.S_IMODE(revocations.stat().st_mode))
        self.assertEqual("DELEGATION_TOKEN_INVALID",
                         self.cli("delegation", "verify", result["delegation_token"], code=1)["error"])
        for parent in ("chatgpt", "unregistered", ""):
            self.cli("delegation", "issue", "--parent", parent, "--worker", "worker", code=1)
        with self.assertRaises(ValueError):
            self.issue(max_sensitivity="local-private")
        with self.assertRaises(ValueError):
            self.delegation.issue(self.root, "codex", {"write_mode": "proposal_only", "max_sensitivity": "public"},
                                  "worker", max_sensitivity="project-public")

    def test_keychain_missing_uses_private_key_but_locked_fails_closed(self):
        os.environ.pop("AGENT_MEMORY_DELEGATION_SECRET")
        backend = self.delegation.secret_backend
        key_file = self.root / "indexes/delegation-hmac.key"
        with patch.object(backend, "get_secret", side_effect=backend.SecretBackendError("SECRET_BACKEND_MISSING", "missing")):
            token, claims = self.issue()
            self.assertEqual(claims, self.delegation.verify(self.root, token))
        self.assertEqual(32, key_file.stat().st_size)
        self.assertEqual(0o600, stat.S_IMODE(key_file.stat().st_mode))
        with patch.object(backend, "get_secret", side_effect=backend.SecretBackendError("SECRET_BACKEND_LOCKED", "locked")):
            with self.assertRaises(ValueError):
                self.issue()
            self.error("DELEGATION_TOKEN_INVALID", "memory.search", delegation_token=token)

    def test_public_token_cannot_inherit_claimed_codex_permissions(self):
        self.note("public", sensitivity="public")
        self.note("project_visible")
        self.note("private", sensitivity="local-private")
        self.note("confidential", sensitivity="confidential")
        token, _ = self.issue()
        args = dict(delegation_token=token, agent="codex")
        result = self.mcp.search_memories(dict(args, query="wpseven", explain=True))
        self.assertEqual(["public"], [item["id"] for item in result["items"]])
        for ident in ("project_visible", "private", "confidential"):
            self.assertEqual("deny", self.mcp.get_memory(dict(args, id=ident))["access"])
        self.assertEqual(["public"], self.mcp.answer_memory(dict(args, query="wpseven"))["source_ids"])
        pack = self.payload("memory.context_pack", task="wpseven", project="alpha", explain=True, **args)
        self.assertEqual(["public"], pack["source_ids"])
        for name in ("propose_write", "capture_link", "capture_text", "process_captures", "task_post",
                     "delegate_pack", "episodes_search", "episodes_get", "dream_next", "dream_read",
                     "dream_refine", "dream_submit", "navigation"):
            self.error("DELEGATION_READ_ONLY", "memory." + name, **args)
        with self.assertRaisesRegex(PermissionError, "scoped memory reads"):
            self.mcp.propose_write(args)
        self.assertIn("private", {item["id"] for item in self.mcp.search_memories({"query": "wpseven", "project": "alpha"})["items"]})

    def test_project_and_task_binding_across_read_entrypoints(self):
        os.environ["AGENT_MEMORY_TEAM_VAULT"] = str(self.team)
        self.note("alpha_note")
        self.note("beta_note", team=True, project="beta", sensitivity="public")
        self.note("global_project_public", project="")
        self.note("global_public", team=True, project="", sensitivity="public")
        self.note("wrong_folder", team=True, project="", area="projects/beta", sensitivity="public")
        for project, note in (("alpha", "Alpha handoff."), ("beta", "Beta handoff.")):
            self.mcp.task_post(dict(agent="codex", task_id="handoff", project=project, note=note))
        token, _ = self.issue(max_sensitivity="project-public", project="alpha", task_id="handoff")
        args = dict(delegation_token=token, agent="codex")
        result = self.payload("memory.search", query="wpseven", **args)
        self.assertEqual({"alpha_note", "global_public"}, {item["id"] for item in result["items"]})
        self.assertEqual("deny", self.payload("memory.get", id="beta_note", **args)["access"])
        self.assertEqual("deny", self.payload("memory.get", id="global_project_public", **args)["access"])
        self.error("DELEGATION_READ_ONLY", "memory.search", project="beta", **args)
        self.error("DELEGATION_READ_ONLY", "memory.task_read", task_id="other", **args)
        board = self.payload("memory.task_read", task_id="handoff", **args)
        self.assertEqual(["Alpha handoff."], [entry["note"] for entry in board["entries"]])
        pack = self.mcp.context_pack(dict(args, task="wpseven"))
        self.assertEqual("alpha", pack["project"])
        self.assertEqual({"alpha_note", "global_public"}, set(pack["source_ids"]))
        self.assertIn("Alpha handoff.", pack["content"])
        self.assertNotIn("Beta handoff.", pack["content"])

    def test_invalid_tokens_fail_closed_before_dispatch(self):
        signed, signature = self.issue()[0].split(".")
        tampered = signed + "." + ("A" if signature[0] != "A" else "B") + signature[1:]
        expired, _ = self.issue(now=int(time.time()) - 61, ttl_minutes=1)
        revoked, claims = self.issue()
        self.delegation.revoke(self.root, claims["jti"])
        for invalid in (None, 0, "", "malformed", tampered, expired, revoked):
            for name in ("memory.search", "memory.propose_write"):
                with self.subTest(token_type=type(invalid), tool=name):
                    self.error("DELEGATION_TOKEN_INVALID", name, delegation_token=invalid, agent="codex")

    def test_delegate_pack_stdio_and_audit(self):
        self.note("local", sensitivity="local-private")
        self.note("worker_public", sensitivity="public")
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "memory.delegate_pack", "arguments": {
                "agent": "codex", "worker": "worker-1", "task": "wpseven", "project": "alpha",
            },
        }}
        process = subprocess.run(
            [sys.executable, "-B", str(self.root / "bin/agent-memory-mcp"), "serve"], cwd=self.root,
            input=json.dumps(request) + "\n", text=True, capture_output=True, timeout=20,
        )
        self.assertEqual(0, process.returncode, process.stderr)
        result = json.loads(json.loads(process.stdout)["result"]["content"][0]["text"])
        self.assertEqual(["worker_public"], result["context_pack"]["source_ids"])
        self.assertEqual("public", result["max_sensitivity"])
        self.assertIn("delegation_token", next(t for t in self.mcp.tool_schemas()
                      if t["name"] == "memory.search")["inputSchema"]["properties"])
        log = (self.root / "logs/packs.ndjson").read_text()
        self.assertEqual(result["jti"], json.loads(log)["delegation_jti"])
        self.assertNotIn(result["delegation_token"], log)
        self.error("DELEGATION_READ_ONLY", "memory.delegate_pack", agent="codex", worker="nested",
                   task="nested", delegation_token=result["delegation_token"])


if __name__ == "__main__":
    unittest.main()
