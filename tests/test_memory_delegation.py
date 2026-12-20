"""Personal delegation and vault path safety tests."""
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


class DelegationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.root = base / "personal"
        self.root.mkdir()
        for directory in ("bin", "scripts", "policies", "secrets"):
            shutil.copytree(ROOT / directory, self.root / directory,
                            ignore=shutil.ignore_patterns("__pycache__"))
        self.mcp = load("delegation_mcp", self.root / "bin/agent-memory-mcp")
        self.delegation = self.mcp.memory_delegation
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("AGENT_MEMORY_SECRET_BACKEND", None)
        os.environ["AGENT_MEMORY_DELEGATION_SECRET"] = "synthetic test fixture"

    def note(self, ident, *, project="alpha", sensitivity="project-public", area="wiki"):
        path = self.root / area / f"{ident}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        metadata = dict(id=ident, title=ident, status="active", type="decision", project=project,
                        scope="project" if project else "global", sensitivity=sensitivity,
                        authority_level="accepted_decision")
        path.write_text(self.mcp.markdown_with_frontmatter(metadata, "delegationneedle context"), encoding="utf-8")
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

    def test_local_path_rejects_traversal_and_symlinks(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        (self.root / "external").symlink_to(outside, target_is_directory=True)
        (self.root / "internal").symlink_to(self.root / "indexes", target_is_directory=True)
        valid = self.root / "indexes/memory.sqlite"
        for path in ("indexes/memory.sqlite", valid):
            self.assertEqual(valid, self.mcp.memory_overlay.local_path(self.root, path))
        for path in (outside / "note.md", "../outside/note.md", "indexes/../note.md"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "stay inside"):
                self.mcp.memory_overlay.local_path(self.root, path)
        for path in ("external/note.md", "internal/note.md"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "symbolic links"):
                self.mcp.memory_overlay.local_path(self.root, path)

    def test_capture_and_index_reject_external_symlinks(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        note = self.note("escaped")
        external_note = note.rename(outside / note.name)
        note.symlink_to(external_note)
        (self.root / "sources").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symbolic links"):
            self.mcp.capture_text(dict(text="Must not follow the symlink."))
        self.assertEqual([external_note], list(outside.iterdir()))
        self.assertEqual([], self.mcp.search_memories({"query": "delegationneedle"})["items"])

    def test_issue_verify_revoke_and_parent_cap(self):
        result = self.cli("delegation", "issue", "--parent", "claude-code", "--worker", "worker.1",
                          "--max-sensitivity", "project-public", "--ttl-minutes", 500)
        claims = self.cli("delegation", "verify", result["delegation_token"])
        self.assertEqual("claude_code", claims["parent"])
        self.assertEqual("none", claims["write_mode"])
        with self.assertRaisesRegex(PermissionError, "Invalid, expired or revoked"):
            self.delegation.verify(self.root.parent / "other-vault", result["delegation_token"])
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
        result = self.mcp.search_memories(dict(args, query="delegationneedle", explain=True))
        self.assertEqual(["public"], [item["id"] for item in result["items"]])
        for ident in ("project_visible", "private", "confidential"):
            self.assertEqual("deny", self.mcp.get_memory(dict(args, id=ident))["access"])
        self.assertEqual(["public"], self.mcp.answer_memory(dict(args, query="delegationneedle"))["source_ids"])
        pack = self.payload("memory.context_pack", task="delegationneedle", project="alpha", explain=True, **args)
        self.assertEqual(["public"], pack["source_ids"])
        for name in ("propose_write", "capture_link", "capture_text", "process_captures", "task_post",
                     "delegate_pack", "episodes_search", "episodes_get", "dream_next", "dream_read",
                     "dream_refine", "dream_submit", "navigation"):
            self.error("DELEGATION_READ_ONLY", "memory." + name, **args)
        with self.assertRaisesRegex(PermissionError, "scoped memory reads"):
            self.mcp.propose_write(args)
        unscoped = self.mcp.search_memories({"query": "delegationneedle"})
        self.assertNotIn("private", {item["id"] for item in unscoped["items"]})
        scoped = self.mcp.search_memories({"query": "delegationneedle", "project": "alpha"})
        self.assertEqual("reference", next(item["access"] for item in scoped["items"] if item["id"] == "private"))

    def test_project_and_task_binding_across_read_entrypoints(self):
        self.note("alpha_note")
        self.note("beta_note", project="beta", sensitivity="public")
        self.note("global_project_public", project="")
        self.note("global_public", project="", sensitivity="public")
        self.note("wrong_folder", project="", area="projects/beta", sensitivity="public")
        for project, note in (("alpha", "Alpha handoff."), ("beta", "Beta handoff.")):
            self.mcp.task_post(dict(agent="codex", task_id="handoff", project=project, note=note))
        token, _ = self.issue(max_sensitivity="project-public", project="alpha", task_id="handoff")
        args = dict(delegation_token=token, agent="codex")
        result = self.payload("memory.search", query="delegationneedle", **args)
        self.assertEqual({"alpha_note", "global_public"}, {item["id"] for item in result["items"]})
        self.assertEqual("deny", self.payload("memory.get", id="beta_note", **args)["access"])
        self.assertEqual("deny", self.payload("memory.get", id="global_project_public", **args)["access"])
        self.assertEqual("deny", self.payload("memory.get", id="wrong_folder", **args)["access"])
        self.error("DELEGATION_READ_ONLY", "memory.search", project="beta", **args)
        self.error("DELEGATION_READ_ONLY", "memory.task_read", task_id="other", **args)
        board = self.payload("memory.task_read", task_id="handoff", **args)
        self.assertEqual(["Alpha handoff."], [entry["note"] for entry in board["entries"]])
        pack = self.mcp.context_pack(dict(args, task="delegationneedle"))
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
                "agent": "codex", "worker": "worker-1", "task": "delegationneedle", "project": "alpha",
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
