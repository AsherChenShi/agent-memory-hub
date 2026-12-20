"""Isolated upgrade acceptance fixtures."""
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from test_memory_foundation import ROOT, load


class Upgrade(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.m = load("upgrade_test", ROOT / "bin/agent-memory-mcp")
        self.m.ROOT = self.root
        self.m.DB_PATH = self.root / "indexes/memory.sqlite"
        self.m.SOURCE_INDEX_PATH = self.root / "indexes/source-index.json"
        shutil.copytree(ROOT / "policies", self.root / "policies")
        self.args = dict(task="添加 lodash", agent="workbuddy", project="demo",
                         mode="auto_recall", retrieval="lexical", record_log=False)

    def rule(self, body="使用 pnpm", ident="tool", folder="projects/demo", **attrs):
        file = self.root / folder / (ident + ".md")
        file.parent.mkdir(parents=True, exist_ok=True)
        meta = dict(id=ident, type="project_rule", title="中文规则", project="demo",
                    scope="project", sensitivity="project-public", status="active")
        meta.update(attrs)
        file.write_text(self.m.markdown_with_frontmatter(meta, body))
        return file

    def test_trusted_reads(self):
        self.rule("junk", "cache", ".cache/public_benchmarks")
        self.rule("junk", "candidate", "inbox/proposals", status="proposed")
        self.assertEqual([], self.m.answer_memory(dict(project="demo", query="junk"))["source_ids"])
        self.assertFalse(any(".cache" in str(f) for f in self.m.iter_indexable_files()))
        self.rule()
        for mode in (None, "auto_recall"):
            self.assertIn("使用 pnpm", self.m.context_pack(dict(self.args, mode=mode))["content"])

    def test_prepared_transaction(self):
        for logged in (False, True):
            path = self.rule()
            journal = self.root / "inbox/transactions/op.json"
            journal.parent.mkdir(parents=True, exist_ok=True)
            journal.write_text(json.dumps(dict(state="prepared", files={
                "projects/demo/tool.md": dict(before=None, after=path.read_text())})))
            pack = self.m.context_pack(dict(self.args, record_log=logged))
            self.assertNotIn("tool", pack["source_ids"])
            self.assertFalse(path.exists())

    def test_revision_delta_and_withdrawal(self):
        state = {}
        def turn():
            with patch.dict(os.environ, AMH_DELIVERY=json.dumps(state)):
                pack = self.m.context_pack(self.args)
            state.update(pack["delivery"])
            return pack
        self.rule()
        self.assertIn("pnpm", turn()["content"])
        self.assertEqual([], turn()["source_ids"])
        self.rule("使用 yarn")
        self.assertIn("yarn", turn()["content"])
        two = self.rule("另一条", "second")
        self.assertEqual(["second"], turn()["source_ids"])
        two.unlink()
        self.assertTrue(turn()["reset_required"])
        self.rule()
        self.assertIn("pnpm", turn()["content"])

    def test_installed_hooks_revision_change(self):
        import subprocess
        import sys
        shutil.copytree(ROOT / "scripts", self.root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "bin", self.root / "bin")
        program = str(self.root / "bin/agent-memory-mcp")
        (self.root / "scripts/mcp_config.json").write_text(json.dumps(
            {"mcpServers": {"agent_memory": {"command": program, "args": ["serve"]}}}))
        for name in ("antigravity", "workbuddy"):
            script = self.root / "scripts/hooks" / (name + "_auto_recall.py")
            script.write_text(script.read_text().replace("__AGENT_MEMORY_MCP__", program))
            env = dict(PATH=os.environ["PATH"], HOME=str(self.root), TMPDIR=str(self.root),
                       PLUGIN_DATA=str(self.root / "state"), PYTHONDONTWRITEBYTECODE="1")
            def send(question):
                data = dict(cwd=str(self.root / "projects/demo"), session_id=name,
                            conversationId=name, prompt=question, lastUserInput=question)
                return subprocess.check_output([sys.executable, str(script)], input=json.dumps(data),
                                               env=env, text=True, timeout=12)
            self.rule()
            self.assertIn("pnpm", send("install lodash"))
            self.assertEqual("{}\n" if name == "antigravity" else "", send("install lodash"))
            self.rule("use yarn")
            self.assertIn("yarn", send("install lodash"))
            self.rule("use bun")
            self.assertIn("bun", send("now add lodash"))
            more = self.rule("use stable", "extra")
            result = send("now add lodash")
            self.assertIn("stable", result)
            self.assertNotIn("use bun", result)
            more.unlink()
            self.assertIn("expired", send("now add lodash"))
            if name == "workbuddy":
                long_rule = "规则正文" * 329 + "完"
                self.rule(long_rule)
                self.rule("全局要求", "global", "wiki", type="hard_rule", scope="global", project="")
                result = json.loads(send("now add lodash"))["hookSpecificOutput"]["additionalContext"]
                self.assertIn(long_rule, result)
                self.assertIn("全局要求", result)

    def test_independent_card_pins(self):
        from contextlib import closing
        import memory_den_compile as compiler
        import memory_den_ingest as ingest
        import memory_den_export as export
        lines = ["Acme's budget is 120 USD.", "Acme was founded in 1998."]
        for i, line in enumerate(lines):
            self.rule(line, "card" + str(i), type="knowledge_node")
        path = self.root / "facts.txt"
        path.write_text("\n\n".join(lines))
        self.m.refresh_index()
        sid = ingest.ingest(self.m, path, project="demo", local=True)["source_id"]
        compiler.operation(self.m, {"source_id": sid, "card_ids": ["card0", "card1"]},
                           agent="codex", project="demo", local=True)
        with closing(self.m.connect_db()) as db:
            def evidence(i):
                return export.card_evidence(db, self.m, "card" + str(i), agent="codex")
            for i, line in enumerate(lines):
                self.assertEqual([line], [c["statement"] for c in evidence(i)["claims"]])
            self.rule("Acme was founded in 2001.", "card1", type="knowledge_node")
            self.assertEqual({"verified": 1}, evidence(0)["health"])
            self.assertEqual({"stale_dirty": 1}, evidence(1)["health"])

    def test_explicit_project_aliases(self):
        from memory_projects import registry
        self.rule()
        path = self.root / "indexes/projects.local.json"
        path.parent.mkdir(exist_ok=True)
        row = dict(id="demo", roots=["/a/demo"], aliases=["app"], confirmed_by="fixture", confirmed_at="2026-12-12")
        path.write_text(json.dumps(dict(version=1, projects=[row])))
        self.assertEqual("demo", self.m.detect_project("/a/demo/sub"))
        self.assertIsNone(self.m.detect_project("/b/demo"))
        self.assertEqual("demo", self.m.context_pack(dict(self.args, project="app"))["project"])
        path.write_text(json.dumps(dict(version=1, projects=[row, dict(row, id="dup")])))
        with self.assertRaises(ValueError):
            registry(self.root)

    def test_budget_and_revision(self):
        self.rule()
        small = self.m.context_pack(dict(self.args, window_bytes=50))
        self.assertTrue(small["rules_incomplete"])
        if self.m.v11.enabled():
            self.assertEqual("reload_required", small["action"])
            self.assertEqual("STOP: reload rules", small["content"])
        else:
            self.assertFalse(small["content"])
        pack = self.m.context_pack(self.args)
        self.assertEqual(pack["cost"]["turn"], len(pack["content"].encode()))
        args = dict(id="tool", expected_revision=pack["items"][0]["source_revision"], record_log=False)
        self.assertEqual("tool", self.m.get_memory(args)["item"]["id"])
        self.rule("new rule")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.m.get_memory(args)

    def test_revision_receipt(self):
        import memory_changes
        changes = {"projects/demo/a.md": dict(before=None, after="# first\n")}
        def apply():
            return memory_changes._apply_transaction(self.root, self.m, "fixture", "test", changes)
        first = apply()
        self.assertEqual(first, apply())
        path = self.root / "inbox/transactions/fixture.json"
        self.assertTrue(json.loads(path.read_text())["revisions"]["projects/demo/a.md"]["revision"])
        changes["projects/demo/a.md"]["after"] = "conflict"
        with self.assertRaisesRegex(ValueError, "conflict"):
            apply()

    def test_index_checkpoint_external_replace_and_force(self):
        path = self.rule()
        self.m.refresh_index()
        with patch.object(self.m, "file_hash", wraps=self.m.file_hash) as file_hash:
            self.m.refresh_index()
            self.assertNotIn(path, [call.args[0] for call in file_hash.call_args_list])
            old = path.stat()
            self.rule("使用 yarn")
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
            self.assertEqual(1, self.m.refresh_index()["indexed"])
            file_hash.reset_mock()
            with patch.dict(os.environ, AMH_VERIFY_INDEX="1"):
                self.assertEqual(0, self.m.refresh_index()["indexed"])
            self.assertIn(path, [call.args[0] for call in file_hash.call_args_list])

    def test_strict_read(self):
        self.rule()
        def files():
            return {p:p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        for initialized in (False, True):
            if initialized:
                self.m.refresh_index()
            before = files()
            self.assertIn("tool", self.m.context_pack(dict(self.args, strict_read=True))["source_ids"])
            self.assertEqual(before, files())
        journal = self.root / "inbox/transactions/w.json"
        journal.parent.mkdir(parents=True)
        journal.write_text('{"state":"prepared"}')
        with self.assertRaisesRegex(RuntimeError, "recovery"):
            self.m.context_pack(dict(self.args, strict_read=True))

    def test_identity(self):
        import memory_embeddings as embeddings
        import sqlite3
        with patch.dict(os.environ, AGENT_MEMORY_EMBEDDING_MODEL="bge-m3"):
            info = embeddings.identity(self.root)
            self.assertEqual((info["model"], info["dimensions"]), ("BAAI/bge-m3",1024))
            self.m.refresh_index()
            with self.m.connect_db() as disk, sqlite3.connect(":memory:") as ram:
                embeddings.init_db(ram)
                for key, size in (("good",1024),("bad",384)):
                    disk.execute("INSERT INTO memory_embeddings VALUES (?,?,?,?,?)",
                                 (key,"a","b",info["model_version"],bytes(size*4)))
                disk.commit()
                embeddings.copy_cache(self.root, self.m.DB_PATH, ram)
                self.assertEqual([("good",)], ram.execute("SELECT doc_id FROM memory_embeddings").fetchall())

    def test_local_gateway(self):
        import http.client
        from http.server import HTTPServer, BaseHTTPRequestHandler
        from threading import Thread
        import memory_model_gateway as gw
        import secrets
        seen = []
        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"data: first\n\n" if seen[-1].get("stream") else b"{}")
        def run(server):
            Thread(target=server.serve_forever, args=(.02,), daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            return server.server_port
        self.rule()
        opts = dict(agent="codex", project="demo", model="fixture", upstream_port=run(HTTPServer(("127.0.0.1",0), Mock)),
                    token=secrets.token_hex(24), allow_input=True)
        with self.assertRaises(PermissionError):
            gw.bind(self.m, **opts)
        port = run(gw.bind(self.m, enabled=True, **opts))
        def request(number, **extra):
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            payload = dict(model="fixture", messages=[dict(role="user", content="test")], **extra)
            client.request("POST", "/v1/chat/completions", json.dumps(payload),
                           {"Authorization":"Bearer " + opts["token"],"X-Request-ID":"fixture-test-" + str(number)})
            res = client.getresponse()
            body = res.read()
            client.close()
            return res.status, body
        self.assertEqual(200, request(1)[0])
        self.assertIn("pnpm", seen[0]["messages"][0]["content"])
        self.assertEqual(409, request(1)[0])
        self.assertEqual(403, request(2, tools=[])[0])
        self.assertEqual((200, b"data: first\n\n"), request(3, stream=True))
        self.assertEqual(409, request(3, stream=True)[0])
        self.rule("private", sensitivity="local-private")
        self.assertEqual(403, request(4)[0])
        self.assertEqual(2, len(seen))

    def test_receipts_measured_separately(self):
        from memory_outcomes import summarize
        from memory_trace import pack_records
        self.rule()
        pack = self.m.context_pack(dict(self.args, record_log=True))
        logs = list(pack_records(self.root))
        empty = summarize(logs, [])
        self.assertEqual(1, empty["unknown_delivery"])
        self.assertIsNone(empty["measured_tokens"])
        used = {"tool":pack["items"][0]["revision"]}
        row = dict(pack_id=pack["pack_id"], recipient="workbuddy", received=used, used=used,
                   receipt_hash="f"*64, result_hash="a"*64, success=True, tokens=100)
        actual = summarize(logs, [row])
        self.assertEqual(1, actual["verified"])
        self.assertEqual(100, actual["measured_tokens"])
        self.assertEqual(0, actual["unknown_outcome"])
        for bad in ([row,row], [dict(row, recipient="codex")], [dict(row, used={"tool":"obsolete"})]):
            with self.assertRaises(ValueError):
                summarize(logs, bad)

    def test_private_snapshot(self):
        import memory_snapshot as backup
        from evaluate_live_scenarios import load_mcp
        self.rule()
        self.rule("withdrawn", "obsolete", status="recalled")
        self.rule("pending", "proposal", "inbox/proposals", status="proposed")
        raw = self.root/"sources/conversations/demo/session.jsonl"
        raw.parent.mkdir(parents=True)
        raw.write_text("not included")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve()
            source, dest = path/"backup", path/"empty"
            manifest = backup.create(self.root, source, extras=True)
            key = manifest["sha256"]
            rebuilt = backup.restore(source, dest, key, compare=self.root)
            self.assertEqual(manifest["revisions"], rebuilt["revisions"])
            self.assertEqual(["tool"], load_mcp(dest).context_pack(self.args)["source_ids"])
            self.assertTrue((dest/"inbox/proposals/proposal.md").exists())
            self.assertFalse((dest/"sources/conversations").exists())
            with self.assertRaises(ValueError):
                backup.restore(source, dest, key)
            self.rule("withdrawn", status="recalled")
            with self.assertRaisesRegex(ValueError, "live data changed"):
                backup.restore(source, path/"old", key, compare=self.root)
            self.assertFalse((path/"old").exists())
            next((source/"objects").iterdir()).write_text("changed")
            with self.assertRaisesRegex(ValueError, "object hash"):
                backup.restore(source, path/"broken", key)
            self.assertFalse((path/"broken").exists())
            self.assertNotIn("tool", self.m.context_pack(self.args)["source_ids"])
            with self.assertRaisesRegex(ValueError, "manifest"):
                backup.restore(source, path/"broken", "0"*64)

    def test_skill_reuse_requires_same_approved_revision(self):
        from memory_outcomes import assess_reuse
        base = dict(promotion_candidates=[dict(id="fix", structured=True)], revision_candidates=[])
        first = dict(agent="codex", session="one", result_hash="a"*64,
                     memory_id="fix", source_revision="v1", success=True)
        second = dict(first, agent="workbuddy", session="two", result_hash="b"*64)
        def check(other):
            return assess_reuse(base, [first, other], {"fix":"v1"})
        self.assertEqual(["fix"], check(second)["review"])
        for field, value in (("source_revision","v2"),("session","one"),("agent","codex"),("result_hash","a"*64)):
            self.assertEqual(["fix"], check(dict(second, **{field:value}))["insufficient"])
        self.assertEqual(["fix"], check(dict(second, success=False))["paused"])

    def test_snapshot_rejects_symlinks_and_inflight_journal(self):
        import memory_snapshot as backup
        self.rule()
        with tempfile.TemporaryDirectory() as other:
            dest = Path(other)/"backup"
            link = self.root/"projects/alias.md"
            link.symlink_to("demo/tool.md")
            with self.assertRaisesRegex(ValueError, "linked"):
                backup.create(self.root, dest)
            link.unlink()
            journal = self.root/"inbox/transactions/inflight.json"
            journal.parent.mkdir(parents=True)
            journal.write_text('{"state":"prepared"}')
            with self.assertRaisesRegex(RuntimeError, "recovery"):
                backup.create(self.root, dest)
            self.assertFalse(dest.exists())

    def test_shadow_runtime_and_client(self):
        import subprocess
        import sys
        import zipfile
        from memory_release import prepare, verify, runtime_path
        from memory_snapshot import create, sha
        self.assertFalse(runtime_path("gateway/trusted-users.yaml"))
        self.assertFalse(runtime_path("scripts/../private"))
        self.rule()
        with tempfile.TemporaryDirectory() as folder:
            paths = Path(folder).resolve()
            code, data = paths/"code.zip", paths/"data"
            with zipfile.ZipFile(code,"w") as archive:
                for file in [ROOT/"VERSION", ROOT/"bin/agent-memory-mcp", ROOT/"bin/agent-memory-cli",
                             *(ROOT/"scripts").glob("*.py"), *(ROOT/"web").glob("*")]:
                    archive.write(file, file.relative_to(ROOT).as_posix())
            expected = sha(code.read_bytes())
            digest = create(self.root, data)["sha256"]
            shadow = paths/"trial"
            self.assertFalse(prepare(code, expected, data, digest, self.root, shadow)["switch_performed"])
            vault = shadow/"vault"
            calls = [("initialize", {}),("tools/call", dict(name="memory.context_pack", arguments=dict(self.args, agent="codex"))),
                     ("tools/call", dict(name="memory.context_pack", arguments=self.args))]
            payload = "".join(json.dumps(dict(jsonrpc="2.0", id=i, method=name, params=args))+"\n"
                              for i,(name,args) in enumerate(calls,1))
            proc = subprocess.run([sys.executable,"-B","bin/agent-memory-mcp","serve","--bound-agent","workbuddy"],
                                  input=payload, cwd=vault, capture_output=True, text=True, check=True, timeout=30)
            init, denied, allowed = map(json.loads, proc.stdout.splitlines())
            self.assertEqual(init["result"]["serverInfo"]["version"], (ROOT/"VERSION").read_text().strip())
            self.assertIn("bound", denied["error"]["message"])
            self.assertIn("pnpm", str(allowed["result"]))
            with self.assertRaisesRegex(ValueError, "digest"):
                prepare(code, "0"*64, data, digest, self.root, paths/"bad")
            with zipfile.ZipFile(code,"a") as archive:
                archive.writestr("../untrusted","oops")
            with self.assertRaises(ValueError):
                verify(code.read_bytes())

    def test_professional_synthetic_boundaries(self):
        for project, expected, hidden in (("legal","30 days under addendum 2","original 90 days"),
                                          ("finance","FY2026-Q2 120 CNY million","FY2026-Q1 90 CNY million"),
                                          ("class-a","class A autumn syllabus","class B spring syllabus")):
            self.rule(expected, project, "projects/"+project, project=project)
            self.rule(hidden, "prior-"+project, "projects/"+project, project=project, status="superseded")
            pack = self.m.context_pack(dict(self.args, project=project))
            self.assertEqual([project], pack["source_ids"])
            self.assertIn(expected, pack["content"])
            self.assertNotIn(hidden, pack["content"])

    def test_strict_context_is_independent_of_client_state(self):
        self.rule()
        with patch.dict(os.environ, AMH_DELIVERY='{"seen":{},"used":[96000]}'):
            result = self.m.context_pack(dict(self.args, strict_read=True))
            self.assertIn("tool",result["source_ids"])
            self.assertNotIn("delivery",result)

    def test_links_cannot_turn_pending_into_formal(self):
        target = self.rule("not trusted","draft","inbox/proposals")
        directory = self.root/"projects/demo"
        directory.mkdir(parents=True)
        (directory/"trusted.md").symlink_to(target)
        self.assertNotIn("draft",self.m.context_pack(self.args)["source_ids"])
