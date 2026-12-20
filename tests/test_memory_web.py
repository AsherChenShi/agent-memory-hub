"""HTTP and governance integration tests against isolated vaults."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
import http.client
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest
from unittest import mock

import memory_obsidian
import memory_overlay
import memory_web
from memory_episodes import digest, import_episode
from memory_trace import append_pack
from test_memory_foundation import ROOT, load


class ConsoleSummaryTests(unittest.TestCase):
    def test_registry_counts_personal_rows_and_reports_all_unbound_tags(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "indexes").mkdir()
            entry = dict(id="demo-service", roots=[str(root)], confirmed_by="user", confirmed_at="2026-01-01")
            (root / "indexes/projects.local.json").write_text(json.dumps(dict(version=1, projects=[entry])))
            rows = [dict(project="demo-service", layer="personal"), dict(project="demo-service", layer="team"),
                    dict(project="历史", layer="team"), dict(project="old", layer="personal")]
            snapshot = memory_obsidian.project_snapshot(root, rows, [])
            self.assertEqual(1, snapshot["projects"][0]["active_count"])
            self.assertEqual([dict(project="old", active_count=1), dict(project="历史", active_count=1)],
                             snapshot["unregistered_projects"])

    def test_legacy_compaction_counters_require_positive_recorded_values(self):
        for value in (0, None, "0", False, -1, 3):
            self.assertEqual(value == 3, memory_obsidian.has_pointers(
                {"filtered_summary": {"budget_compacted_count": value}}))


class WebConsoleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "vault"
        self.root.mkdir()
        home = self.root.parent / "home"
        home.mkdir()
        environment = mock.patch.dict("os.environ", {"HOME": str(home), "USERPROFILE": str(home)})
        environment.start()
        self.addCleanup(environment.stop)
        self.mcp = load("web_test_mcp", ROOT / "bin/agent-memory-mcp")
        self.mcp.ROOT = self.root
        self.mcp.DB_PATH = self.root / "indexes/memory.sqlite"
        self.mcp.SOURCE_INDEX_PATH = self.root / "indexes/source-index.json"
        for name in ("agent-permissions.yaml", "sensitivity-policy.yaml", "export-rules.yaml"):
            self.write(f"policies/{name}", (ROOT / "policies" / name).read_text())
        self.console = memory_web.Console(self.root, self.mcp)
        self.server = memory_web.bind("127.0.0.1", 0, self.console)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01})
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.cookie = self.token = None

    def stop_server(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def write(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def note(self, ident, body="Review and verify the deployment checklist.", relative=None, **fields):
        metadata = dict(id=ident, title=ident, status="active", type="knowledge_node", scope="global",
                        sensitivity="public", authority_level="trusted_source", created_at="2020-01-01",
                        updated_at="2020-01-01")
        metadata.update(fields)
        return self.write(relative or f"wiki/nodes/{ident}.md", self.mcp.markdown_with_frontmatter(metadata, body))

    def proposal(self, title, body="Review the checklist before handover.", **fields):
        return self.mcp.propose_write({"title": title, "body": body, "sensitivity": "public", **fields})

    def request(self, path, payload=None, headers=None):
        headers = dict(headers or {})
        if self.cookie:
            headers.setdefault("Cookie", self.cookie)
        content = None
        method = "GET"
        if payload is not None:
            method = "POST"
            content = json.dumps(payload)
            headers.setdefault("Content-Type", "application/json")
            if self.token:
                headers.setdefault("X-AMH-Token", self.token)
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=8)
        try:
            conn.request(method, path, body=content, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            data = json.loads(raw) if response.headers["Content-Type"].startswith("application/json") else raw
            return response.status, data, response.headers
        finally:
            conn.close()

    def ok(self, path, payload=None):
        status, body, _ = self.request(path, payload)
        self.assertEqual(200, status, body)
        return body

    def launch(self):
        status, _, headers = self.request("/launch?token=" + self.server.launch_token)
        self.assertEqual(302, status)
        self.assertEqual("/", headers["Location"])
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertIn("HttpOnly; SameSite=Strict; Path=/", headers["Set-Cookie"])
        snapshot = self.ok("/api/bootstrap")
        self.token = snapshot["csrf_token"]
        return snapshot

    def test_session_host_origin_and_static_headers(self):
        self.assertEqual(403, self.request("/api/bootstrap")[0])
        self.assertEqual(403, self.request("/api/workboard", {"action": "list"})[0])
        self.assertEqual(403, self.request("/launch?token=invalid")[0])
        self.assertEqual(403, self.request("/", headers={"Host": "example.test"})[0])
        self.assertEqual(403, self.request("/", headers={"Host": "localhost:1"})[0])
        self.launch()
        self.assertEqual(403, self.request("/launch?token=" + self.server.launch_token)[0])
        for headers in (
            {"X-AMH-Token": ""}, {"X-AMH-Token": "invalid"},
            {"Origin": "null"}, {"Origin": "http://example.test"}, {"Cookie": "amh_session=invalid"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(403, self.request("/api/workboard", {"action": "list"}, headers)[0])
        self.assertEqual(200, self.request("/api/workboard", {"action": "list"}, {"Origin": self.server.origin})[0])
        self.assertEqual(415, self.request("/api/workboard", {}, {"Content-Type": "text/plain"})[0])
        status, page, headers = self.request("/")
        self.assertEqual(200, status)
        self.assertIn('lang="zh-CN"'.encode(), page)
        self.assertIn("Agent Memory Hub · 治理中心".encode(), page)
        for path, mime in {
            "/styles.css": "text/css", "/app.js": "text/javascript", "/graph.js": "text/javascript",
            "/graph-space.js": "text/javascript", "/studio.js": "text/javascript", "/review.js": "text/javascript",
            "/markdown.js": "text/javascript", "/favicon.svg": "image/svg+xml",
        }.items():
            with self.subTest(asset=path):
                code, body, asset_headers = self.request(path)
                self.assertEqual(200, code)
                self.assertTrue(body)
                self.assertEqual(mime, asset_headers.get_content_type())
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual("no-referrer", headers["Referrer-Policy"])
        self.assertEqual(404, self.request("/../policies/agent-permissions.yaml")[0])
        with self.assertRaises(ValueError):
            memory_web.bind("0.0.0.0", 0, self.console)
        with mock.patch.object(memory_web, "DEFAULT_PORT", self.server.server_port):
            with memory_web.bind("127.0.0.1", None, self.console) as fallback:
                self.assertNotEqual(self.server.server_port, fallback.server_port)
            with self.assertRaises(OSError):
                memory_web.bind("127.0.0.1", self.server.server_port, self.console)
        with mock.patch.object(memory_web.ipaddress, "ip_address",
                               return_value=mock.Mock(is_loopback=False)):
            self.assertEqual(403, self.request("/api/bootstrap")[0])

    def test_den_session_card_scope_and_original_highlight(self):
        import memory_den_compile
        import memory_den_ingest

        card_id = "den-evidence-card"
        self.note(card_id, body="Acme's budget is 120 USD.", scope="project", project="contract", sensitivity="project-public")
        self.mcp.refresh_index()
        public = self.write("terms.md", "# Billing\n\nAcme's budget is 120 USD.")
        private = self.write("private.md", "# Billing\n\nAcme private-original marker.")
        options = {"project": "contract", "local": True}
        source = memory_den_ingest.ingest(self.mcp, public, **options)["source_id"]
        hidden = memory_den_ingest.ingest(self.mcp, private, visibility="local-private", **options)["source_id"]
        result = memory_den_compile.operation(self.mcp, {"source_id": source, "card_ids": [card_id]},
                                              agent="codex", **options)
        self.assertEqual(result["claims"], 1)
        card_route = f"/api/den/card-evidence?memory_id={card_id}"
        self.assertEqual(self.request(card_route)[0], 403)
        self.launch()
        card = self.ok(card_route)
        self.assertEqual(card["health"], {"verified": 1})
        sid = card["claims"][0]["span_refs"][0]["span_id"]
        span = self.ok(f"/api/den/span?span_id={sid}")
        self.assertEqual(span["context"]["highlight"], "Acme's budget is 120 USD.")
        self.assertTrue(span["hash_valid"])
        with closing(self.mcp.connect_db()) as conn:
            hidden_span = conn.execute("SELECT span_id FROM evidence_spans WHERE source_id=?", (hidden,)).fetchone()[0]
        self.assertEqual(self.request(f"/api/den/span?span_id={hidden_span}")[0], 404)
        self.assertEqual(self.request("/api/den/card-evidence?memory_id=missing")[0], 404)
        self.note(card_id, body="Acme's budget is 180 USD.", scope="project", project="contract", sensitivity="project-public")
        self.assertEqual(self.ok(card_route)["health"], {"stale_dirty": 1})
        self.note(card_id, body="Acme's budget is 120 USD.", scope="project", project="contract", sensitivity="project-public")
        self.assertEqual(self.ok(card_route)["health"], {"verified": 1})
        public.write_text("# Billing\n\nAcme's budget is 200 USD.")
        memory_den_ingest.ingest(self.mcp, public, **options)
        self.assertEqual(self.ok(card_route)["health"], {"stale_dirty": 1})

    def test_dreaming_review_is_fresh_private_and_read_only(self):
        result = self.launch()
        self.assertEqual({"runs": [], "count": 0, "unavailable": 0}, result["dreaming"])
        run = "dream_20261206T020845_0123abcd"
        folder = f"reports/dreams/{run}"
        event = {"session_id": "session", "event_id": "event", "kind": "tool_result",
                 "content": "Private transcript sentinel"}
        snapshot = json.dumps({"project": "demo", "events": [event], "memories": {}})
        change = {"operation": "create", "target_ids": [], "type": "pitfall", "title": "Verify a retry",
                  "claim": "The repeated verification passed.", "reason": "The tool result records the exit code.",
                  "applicability": "The sampled session only.", "verification_kind": "tool_observed",
                  "evidence_refs": ["session:event"]}
        plan = json.dumps({"changes": [change, change]})
        self.write(f"{folder}/input.json", snapshot)
        file = self.write(f"{folder}/plan.json", plan)
        status = self.write(f"{folder}/status.json", json.dumps({
            "state": "analyzed", "input_hash": digest(snapshot), "plan_hash": digest(plan),
            "proposed_ids": {"1": "prop_existing"},
        }))
        self.write("reports/dreams/dream_20261206T020846_0123abcd/status.json", '{"state":"prepared"}')
        code, result, headers = self.request("/api/bootstrap")
        self.assertEqual(200, code)
        self.assertEqual("no-store", headers["Cache-Control"])
        review = result["dreaming"]
        self.assertEqual({"runs": [{"run_id": run, "project": "demo", "changes": [{"number": 2, **change}]}],
                          "count": 1, "unavailable": 0}, review)
        self.assertNotIn(event["content"], json.dumps(result))
        self.assertEqual([], result["proposals"])
        self.assertEqual(plan, file.read_text())
        self.assertEqual("prop_existing", json.loads(status.read_text())["proposed_ids"]["1"])
        self.assertEqual(404, self.request("/" + folder + "/input.json")[0])
        self.assertEqual(403, self.request("/api/bootstrap", headers={"Cookie": ""})[0])

        outside = self.root / "outside-plan.json"
        outside.write_text(plan)
        file.unlink()
        file.symlink_to(outside)
        self.assertEqual({"runs": [], "count": 0, "unavailable": 1}, self.ok("/api/bootstrap")["dreaming"])
        file.unlink()
        file.write_text(plan + " ")
        self.assertEqual({"runs": [], "count": 0, "unavailable": 1}, self.ok("/api/bootstrap")["dreaming"])

    def test_session_survives_restart_and_cli_can_reauthorize_once(self):
        status, denied, _ = self.request("/api/bootstrap")
        self.assertEqual(403, status)
        self.assertEqual("session_required", denied["code"])
        self.launch()
        original_csrf = self.token
        port = self.server.server_port
        self.stop_server()
        self.server = memory_web.bind("127.0.0.1", port, self.console)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01})
        self.thread.start()
        self.assertEqual(403, self.request("/api/workboard", {"action": "list"})[0])
        self.token = self.ok("/api/bootstrap")["csrf_token"]
        self.assertNotEqual(original_csrf, self.token)
        self.ok("/api/workboard", {"action": "list"})

        current = time.time()
        with mock.patch.object(memory_web.time, "time", return_value=current + memory_web.SESSION_AGE + 1):
            self.assertEqual(403, self.request("/api/bootstrap")[0])
        self.cookie = None
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(0, memory_web.reopen(self.root, "127.0.0.1", port, True))
        link = output.getvalue().strip().split(self.server.origin)[1]
        status, _, headers = self.request(link)
        self.assertEqual(302, status)
        self.assertIn(f"Max-Age={memory_web.SESSION_AGE}", headers["Set-Cookie"])
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.ok("/api/bootstrap")
        self.assertEqual(403, self.request(link)[0])

    def test_snapshot_reuses_derived_data_and_detects_file_changes(self):
        with mock.patch.object(memory_obsidian, "data", wraps=memory_obsidian.data) as data, \
                mock.patch.object(memory_obsidian, "web_conflicts", wraps=memory_obsidian.web_conflicts) as conflicts, \
                mock.patch.object(memory_obsidian, "build_knowledge_graph", wraps=memory_obsidian.build_knowledge_graph) as graph:
            self.launch()
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(self.ok, ["/api/bootstrap"] * 4))
            self.assertEqual((1, 1, 1), (data.call_count, conflicts.call_count, graph.call_count))
            self.write("logs/packs.ndjson", "")
            self.ok("/api/bootstrap")
            self.assertEqual((2, 1, 1), (data.call_count, conflicts.call_count, graph.call_count))
            note = self.note("fresh-card")
            snapshot = self.ok("/api/bootstrap")
            self.assertIn("fresh-card", {item["id"] for item in snapshot["graph"]["nodes"]})
            self.assertEqual((3, 2, 2), (data.call_count, conflicts.call_count, graph.call_count))
            note.unlink()
            self.assertNotIn("fresh-card", {item["id"] for item in self.ok("/api/bootstrap")["graph"]["nodes"]})

    def test_optional_web_section_failure_leaves_core_and_can_retry(self):
        self.note("test-card")
        with mock.patch.object(memory_obsidian, "build_knowledge_graph", side_effect=KeyError("bad record")), \
                mock.patch.object(memory_web.memory_dream, "pending_review", side_effect=OSError("unavailable")):
            snapshot = self.launch()
        self.assertEqual({"graph": True, "dreaming": True}, snapshot["section_errors"])
        self.assertIn("test-card", {item["id"] for item in snapshot["active_memories"]})
        self.assertEqual({}, self.ok("/api/bootstrap")["section_errors"])

    def test_note_path_allowlist_and_outbound_symlink(self):
        self.launch()
        external = self.root.parent / "external.md"
        external.write_text("Outside the vault.")
        (self.root / "wiki").mkdir()
        (self.root / "wiki/linked.md").symlink_to(external)
        self.note("secret-note", sensitivity="secret")
        for query in ("..%2F..%2Fexternal.md", "%2Ftmp%2Foutside.md", "wiki%2F..%2Fsecrets%2Frefs.yaml",
                      "wiki%5Clinked.md", "wiki%2Flinked.md", "secrets%2Frefs.yaml",
                      "inbox%2Ftransactions%2Ffile.md", "wiki%2F%2Flinked.md"):
            with self.subTest(query=query):
                self.assertEqual(400, self.request("/api/note?id=" + query)[0])
        self.assertEqual(403, self.request("/api/note?id=wiki/nodes/secret-note.md")[0])
        self.assertNotIn("wiki/linked.md", {item["path"] for item in self.ok("/api/bootstrap")["graph"]["nodes"]})
        self.assertEqual("Outside the vault.", external.read_text())

    def test_bootstrap_graph_evidence_links_conflicts_and_history(self):
        self.note("older", relative="wiki/nodes/older.md", status="superseded", superseded_by="primary",
                  sensitivity="local-private")
        self.note("source-fixture", relative="sources/web/source-fixture.md", type="source")
        self.note("capture-fixture", body="[[primary]]", relative="captures/mobile/capture-fixture.md", type="capture")
        self.write("captures/inbox/cap_sample.json", json.dumps({
            "title": "Queued capture", "status": "processed", "source_path": "sources/web/source-fixture.md",
            "sensitivity": "public", "payload": {"text": "Captured sample text."},
        }))
        self.note("topic-hub", relative="profile/topics/team.md", type="hub")
        self.note("rejected", relative="inbox/rejected/rejected.md", status="rejected")
        self.note("primary", body="Wiki [[peer|peer reference]], [[source-fixture]] and profile/topics/team.md.",
                  topic_key="review-policy", supersedes=["older"], evidence_refs=["source-fixture", "session:event"],
                  scope="project", project="demo")
        self.note("peer", topic_key="review-policy", scope="project", project="demo",
                  body="An alternative review checklist.", sensitivity="local-private")
        self.note("decision", relative="wiki/decisions/decision.md", type="decision")
        fixture = self.root.parent / "episode.jsonl"
        fixture.write_text(json.dumps({"session_id": "session", "event_id": "event", "timestamp": "2026-07-01T00:00:00Z",
                                       "kind": "user_message", "content": "Sample source evidence."}) + "\n")
        import_episode(self.root, fixture, "demo", "public")
        self.proposal("A separate review item")
        result = self.launch()
        self.assertTrue({"workboard", "server", "agents", "active_memories", "diagnostics", "lineage",
                         "conflicts", "timeline", "exposure_by_agent", "proposals"} <= result.keys())
        graph = result["graph"]
        self.assertEqual(set(memory_obsidian.GRAPH_COLORS.values()), set(graph["color_legend"].values()))
        nodes = {node["id"]: node for node in graph["nodes"]}
        self.assertEqual("#64748B", nodes["older"]["color_hex"])
        self.assertEqual("#FB7185", nodes["peer"]["color_hex"])
        self.assertEqual("#A78BFA", nodes["topic-hub"]["color_hex"])
        self.assertEqual("#34D399", nodes["decision"]["color_hex"])
        self.assertEqual("#F59E0B", nodes["capture-fixture"]["color_hex"])
        self.assertEqual("#38BDF8", nodes["primary"]["color_hex"])
        self.assertEqual("rejected", nodes["rejected"]["status"])
        edges = [(edge["from"], edge["to"], edge["type"]) for edge in graph["edges"]]
        self.assertEqual(len(set(edges)), len(edges))
        self.assertIn(("wiki/nodes/primary.md", "wiki/nodes/older.md", "supersedes"), edges)
        self.assertIn(("wiki/nodes/primary.md", "sources/web/source-fixture.md", "evidence"), edges)
        self.assertIn(("wiki/nodes/primary.md", "episode:demo:session:event", "evidence"), edges)
        self.assertIn(("wiki/nodes/primary.md", "profile/topics/team.md", "wikilink"), edges)
        self.assertIn(("captures/mobile/capture-fixture.md", "wiki/nodes/primary.md", "wikilink"), edges)
        self.assertIn(("sources/web/source-fixture.md", "captures/inbox/cap_sample.json", "evidence"), edges)
        self.assertIn(("wiki/nodes/peer.md", "wiki/nodes/primary.md", "conflict"), edges)
        self.assertEqual(nodes["primary"]["degree"], sum("wiki/nodes/primary.md" in edge[:2] for edge in edges))
        self.assertEqual("Sample source evidence.", self.ok("/api/note?id=episode:demo:session:event")["body"])
        capture = self.ok("/api/note?id=cap_sample")
        self.assertEqual("Captured sample text.", capture["body"].strip())
        self.assertFalse(capture["editable"])
        self.assertTrue(result["proposals"][0]["revision"])
        note = self.ok("/api/note?id=primary")
        self.assertEqual("older", note["lineage"]["supersedes"][0]["id"])
        self.assertEqual("review-policy", note["frontmatter"]["topic_key"])

    def test_simulate_caps_without_recording(self):
        self.note("sample-needle", body="Review the verification checklist and sample needle.")
        self.note("project-needle", body="Project needle verification checklist.", project="demo", scope="project",
                  sensitivity="project-public")
        self.launch()
        result = self.ok("/api/simulate-pack", {
            "agent": "codex", "task": "sample needle verification checklist", "project": "demo",
            "budget": 5000, "delegation_sensitivity": "public",
        })
        self.assertIn("sample-needle", result["full"]["source_ids"])
        self.assertIn("project-needle", result["full"]["source_ids"])
        self.assertNotIn("project-needle", result["delegated"]["source_ids"])
        self.assertIn("denied_count", result["delegated"]["filtered_summary"])
        self.assertFalse((self.root / "logs/packs.ndjson").exists())
        self.assertFalse((self.root / "logs/recalls.jsonl").exists())

    def test_unicode_projects_and_readonly_cwd_simulation(self):
        self.note("security", project="信息安全", scope="project")
        self.launch()
        api = "/api/simulate-pack"
        query = {"agent": "codex", "task": "verification checklist"}
        for project in ("信息安全", "研发知识库", "安全架构"):
            self.assertEqual(project, self.ok(api, dict(query, project=project))["full"]["project"])
        for key, values in (("project", [".", "..", "a/b", "a\\b", "x" * 129, "a\n", [], False]),
                            ("cwd", ["relative", "/a/../b", "/bad\x00", "/" + "x" * 1024, 1, {}])):
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assertEqual(400, self.request(api, dict(query, **{key: value}))[0])

        base = self.root.parent / "workspace"
        ignored = base / "ignored"
        unknown = self.root.parent / "new-repo"
        for repo in (ignored, unknown):
            (repo / ".git").mkdir(parents=True)
        registry = self.write("indexes/projects.local.json", json.dumps({
            "version": 1, "auto_register": True, "ignored_roots": [str(ignored)],
            "projects": [{"id": "信息安全", "aliases": ["security"], "roots": [str(base)],
                          "confirmed_by": "user", "confirmed_at": "2026-01-01"}],
        }))
        before = registry.read_bytes(), registry.stat().st_mtime_ns
        with mock.patch("memory_projects.registry_for_cwd", side_effect=AssertionError("registration attempted")), \
                mock.patch("memory_security_state.save_ticket", side_effect=AssertionError("ticket written")):
            for cwd, project in ((base / "子目录", "信息安全"), (ignored, ""), (unknown, "")):
                packs = self.ok(api, dict(query, cwd=str(cwd), task_id="preview", delegation_sensitivity="public"))
                for pack in packs.values():
                    self.assertEqual(project, pack["project"] or "")
                    self.assertEqual(bool(project), "security" in pack["source_ids"])
            alias = self.ok(api, dict(query, project="security", delegation_sensitivity="public"))
            self.assertEqual("信息安全", alias["delegated"]["project"])
            self.assertEqual(400, self.request(api, dict(query, project="信息安全", cwd=str(ignored)))[0])
        self.assertEqual(before, (registry.read_bytes(), registry.stat().st_mtime_ns))
        self.assertFalse((self.root / "logs/packs.ndjson").exists())
        with self.assertRaisesRegex(ValueError, "personal"):
            self.mcp.context_pack(dict(query, strict_read=True, task_id="preview", local_preview=True))

    def test_bootstrap_registry_drift_and_pack_monitoring(self):
        for index, project in enumerate(("信息安全", "SEC", "安全架构", "global")):
            self.note("note-" + str(index), project=project, scope="project")
        self.note("prop_pending", relative="inbox/proposals/prop_pending.md", status="proposed",
                  scope="project", project="信息安全")
        initial = self.launch()
        self.assertFalse(initial["project_registry"]["configured"])
        self.assertEqual([], initial["project_registry"]["unregistered_projects"])
        empty = dict(total_packs=0, rules_blocked_count=0, avg_content_bytes=None,
                     pointer_packs_count=0, receipt_capable_count=0)
        self.assertEqual(empty, initial["telemetry"]["pack_summary"])
        entry = dict(id="信息安全", aliases=["sec"], roots=[str(self.root)], confirmed_by="user",
                     confirmed_at="2026-01-01")
        ignored = [str(self.root / "ignored")]
        self.write("indexes/projects.local.json", json.dumps(dict(
            version=1, projects=[entry], ignored_roots=ignored, auto_register=True)))
        registry = self.ok("/api/bootstrap")["project_registry"]
        self.assertEqual(dict(configured=True, auto_register=True, ignored_roots=ignored,
                              projects=[dict(entry, active_count=1, proposal_count=1)],
                              unregistered_projects=[dict(project="安全架构", active_count=1)]), registry)
        self.write("logs/packs.ndjson", "")
        self.assertEqual(empty, self.ok("/api/bootstrap")["telemetry"]["pack_summary"])
        for row in [
            dict(pack_id="a", action="reload_required", content_bytes=0, rules_incomplete_reasons=["rule_budget"]),
            dict(pack_id="b", content_bytes=101, receipt_capable=True, delivery_items=[{"render_kind": "compact"}]),
            dict(pack_id="c", pack_reference_ids=["a"], receipt_capable=1),
            dict(pack_id="d", rules_incomplete_reasons=["rule_count"]),
            dict(pack_id="e", delegation_jti="delegated", content_bytes=200),
            dict(pack_id="f", tool="get"), dict(pack_id="g", entry_point="delegated"),
        ]:
            append_pack(self.root, row)
        self.assertEqual(dict(total_packs=4, rules_blocked_count=2, avg_content_bytes=50,
                              pointer_packs_count=2, receipt_capable_count=1),
                         self.ok("/api/bootstrap")["telemetry"]["pack_summary"])

    def test_approve_reject_exact_and_batch_scope(self):
        proposal = self.proposal("Approve me")
        reject = self.proposal("Reject me")
        batch = self.proposal("Figure captions use sentence case", body="Figure captions use sentence case.", type="preference")
        untouched = self.proposal("Prefer double-sided booklet print", body="Duplex booklet print paper.", type="preference")
        snapshot = self.launch()
        records = {item["id"]: item for item in snapshot["proposals"]}
        ident = proposal["proposal_id"]
        api = "/api/proposals/action"
        self.assertEqual(409, self.request(api, {"action": "approve", "id": ident, "revision": "0" * 64})[0])
        to = self.ok(api, {"action": "approve", "id": ident, "revision": records[ident]["revision"]})["to"]
        self.assertEqual("web_ui", self.ok("/api/note?id=" + to)["frontmatter"]["approved_by"])
        archived = self.ok("/api/note?id=inbox/proposals/" + ident + ".md")
        self.assertEqual("approved", archived["status"])
        ident = reject["proposal_id"]
        payload = {"action": "reject", "id": ident, "revision": records[ident]["revision"]}
        self.assertEqual(400, self.request(api, payload)[0])
        moved = self.ok(api, dict(payload, reason="The sample is no longer relevant."))["to"]
        self.assertTrue((self.root / moved).exists())
        batch_id = batch["proposal_id"]
        self.assertEqual("L1", records[batch_id]["tier"])
        result = self.ok(api, {"action": "batch-approve", "confirmed": True,
                              "entries": [{"id": batch_id, "revision": records[batch_id]["revision"]}]})
        self.assertEqual([batch_id], [item["approved"] for item in result["approved"]])
        self.assertTrue((self.root / untouched["path"]).is_file())

    def test_studio_revision_conflict_and_save_approve(self):
        proposal = self.proposal("Studio fixture", "Check the schedule. Review the changes. Check the schedule.")
        self.launch()
        api = "/api/studio"
        item = self.ok(api, {"action": "open", "id": proposal["path"]})
        first = self.ok(api, {"action": "chat", "id": item["path"], "revision": item["revision"],
                              "instruction": "Condense into bullet points", "backend": "rule-assist"})
        self.assertIn("- Check the schedule.", first["draft"]["body"])
        second = self.ok(api, {"action": "chat", "id": item["path"], "revision": item["revision"],
                               "instruction": "title: Reviewed fixture", "backend": "rule-assist",
                               "draft": first["draft"]})
        self.assertEqual(4, len(second["chat_history"]))
        payload = dict(action="save", id=item["path"], revision=item["revision"], draft=second["draft"])
        saved = self.ok(api, payload)
        self.assertNotEqual(item["revision"], saved["revision"])
        path = self.root / item["path"]
        path.write_bytes(path.read_bytes() + b"\nExternal edit.\n")
        payload["revision"] = saved["revision"]
        self.assertEqual(409, self.request(api, payload)[0])
        self.assertTrue(path.read_bytes().endswith(b"External edit.\n"))
        current = self.ok(api, {"action": "open", "id": item["path"]})
        confirm = dict(payload, action="save-and-approve", confirmed=True, revision=current["revision"],
                       expected_tier=current["tier"], expected_target=current["target_path"])
        status, stale, _ = self.request(api, dict(confirm, expected_target="wiki/decisions/other.md"))
        self.assertEqual(409, status)
        self.assertTrue((self.root / stale["saved"]["path"]).is_file())
        result = self.ok(api, dict(confirm, revision=stale["saved"]["revision"]))
        self.assertEqual(item["id"], result["approval"]["approved"])

    def test_review_card_legacy_sections_sources_and_risk_peers(self):
        self.note("earlier", type="rule", topic_key="review.sample", applies_when="When the earlier rule applies")
        proposal = self.proposal("Sample review", type="pitfall", topic_key="review.sample")
        path = self.root / proposal["path"]
        meta, _ = self.mcp.split_frontmatter(path.read_text())
        meta.update(type="fact", sources=[{"url": "https://example.test/evidence"}],
                    supersedes=["earlier"], verification_kind="tool_observed")
        body = ("# Sample review\n\n## Summary\n**Check this.**\n\n## Detail\n# Sample review\n"
                "Observe `scripts/example.py` and [results](https://example.test/check).\n"
                "```text\n## Detail\n# Sample review\n```\n\n## Review\n"
                f"- Approve: `agent-memory-cli proposals approve {meta['id']}`\n")
        path.write_text(self.mcp.markdown_with_frontmatter(meta, body))
        snapshot = self.launch()
        item = snapshot["proposals"][0]
        self.assertEqual(("fact", "L3", ["governing_conflict"]),
                         (item["type"], item["tier"], item["risk_reasons"]))
        self.assertEqual(["earlier"], [peer["id"] for peer in item["topic_peers"]])
        self.assertEqual("**Check this.**", item["review_summary"])
        note = self.ok("/api/note?id=" + proposal["path"])
        review = note["review"]
        self.assertEqual("tool_observed", review["verification"])
        self.assertEqual(["earlier"], review["replacement_refs"])
        self.assertEqual(["https://example.test/evidence", "scripts/example.py", "https://example.test/check"],
                         review["source_refs"])
        self.assertEqual(1, review["detail"].count("# Sample review"))
        self.assertNotIn("agent-memory-cli", review["detail"])
        self.assertIn("agent-memory-cli", note["markdown"])

    def test_web_edit_preview_save_approve_and_audit(self):
        proposal = self.proposal("Review before handover", type="preference")
        path = self.root / proposal["path"]
        meta, body = self.mcp.split_frontmatter(path.read_text())
        sources = [{"url": "https://example.test/evidence"}]
        path.write_text(self.mcp.markdown_with_frontmatter(dict(meta, sources=sources), body))
        snapshot = self.launch()
        revision = snapshot["proposals"][0]["revision"]
        self.assertEqual("L1", snapshot["proposals"][0]["tier"])
        api = "/api/proposals/action"
        draft = {"title": "Check the retry", "type": "pitfall", "applies_when": "When a retry fails",
                 "summary": "**Verify the retry.**", "detail": "Inspect the exit status."}
        payload = {"id": proposal["proposal_id"], "draft": draft, "revision": revision}
        before = path.read_bytes()
        preview = self.ok(api, dict(payload, action="preview-edit"))
        self.assertEqual("L2", preview["tier"])
        self.assertIn("individual_type", preview["risk_reasons"])
        self.assertTrue(preview["target_path"].startswith("wiki/pitfalls/"))
        self.assertEqual(before, path.read_bytes())
        invalid = dict(payload, action="edit-and-approve", confirmed=True, confirmation="0" * 64)
        self.assertEqual(409, self.request(api, invalid)[0])
        self.assertEqual(before, path.read_bytes())
        saved = self.ok(api, dict(payload, action="edit"))
        self.assertNotEqual(revision, saved["revision"])
        self.assertEqual(digest(path.read_bytes()), saved["revision"])
        self.assertFalse((self.root / preview["target_path"]).exists())
        self.assertEqual(409, self.request(api, dict(payload, action="edit"))[0])
        loaded = self.ok("/api/note?id=" + proposal["path"])
        self.assertEqual(sources, loaded["frontmatter"]["sources"])
        self.assertEqual(draft["summary"], loaded["review"]["summary"])
        self.assertEqual(draft["detail"], loaded["review"]["detail"])
        self.assertNotIn("proposals approve", loaded["body"])
        saved_audit, = (self.root / "inbox/transactions").glob("web-edit-*.json")
        record = json.loads(saved_audit.read_text())
        self.assertEqual("committed", record["state"])
        self.assertEqual(set(draft), set(record["web_edit"]["fields"]))
        self.assertEqual(revision, record["web_edit"]["before_sha256"])
        self.assertEqual(saved["revision"], record["web_edit"]["after_sha256"])

        draft["detail"] = "Verify the status code and reread the diagnostic."
        payload["revision"] = saved["revision"]
        preview = self.ok(api, dict(payload, action="preview-edit"))
        confirm = dict(payload, action="edit-and-approve", confirmed=True, confirmation=preview["confirmation"])
        changed = dict(draft, detail="A different edit after the confirmation preview.")
        self.assertEqual(409, self.request(api, dict(confirm, draft=changed))[0])
        pending_raw = path.read_bytes()
        with mock.patch("memory_changes.check_tombstones", side_effect=ValueError("blocked")):
            self.assertEqual(400, self.request(api, confirm)[0])
        self.assertEqual(pending_raw, path.read_bytes())
        result = self.ok(api, confirm)
        approved = self.ok("/api/note?id=" + result["approval"]["to"])
        self.assertEqual("active", approved["status"])
        self.assertEqual("web_ui", approved["frontmatter"]["approved_by"])
        self.assertEqual(draft["detail"], approved["review"]["detail"].split("\n\n## Lineage")[0])
        self.assertEqual(sources, approved["frontmatter"]["sources"])
        self.assertFalse(path.exists())
        audit = self.root / "inbox/transactions" / (proposal["proposal_id"] + ".json")
        record = json.loads(audit.read_text())
        self.assertEqual(["detail"], record["web_edit"]["fields"])
        self.assertEqual(saved["revision"], record["web_edit"]["before_sha256"])
        self.assertEqual(pending_raw.decode(), record["files"][proposal["path"]]["before"])
        self.assertEqual(409, self.request(api, confirm)[0])

    def test_web_edit_approval_restores_original_bytes_after_index_failure(self):
        proposal = self.proposal("Line ending recovery")
        path = self.root / proposal["path"]
        raw = path.read_bytes().replace(b"\n", b"\r\n")
        path.write_bytes(raw)
        self.launch()
        api = "/api/proposals/action"
        payload = {"id": proposal["proposal_id"], "revision": digest(raw), "draft": {
            "title": "Updated recovery", "type": "decision", "applies_when": "",
            "summary": "Recovery choice.", "detail": "Use a journaled write.",
        }}
        preview = self.ok(api, dict(payload, action="preview-edit"))
        target = self.root / preview["target_path"]
        original_refresh = self.mcp._refresh_index

        def fail_after_write(*args, **kwargs):
            if target.is_file():
                raise OSError("synthetic index write failure")
            return original_refresh(*args, **kwargs)

        confirm = dict(payload, action="edit-and-approve", confirmation=preview["confirmation"], confirmed=True)
        with mock.patch.object(self.mcp, "_refresh_index", side_effect=fail_after_write):
            self.assertEqual(500, self.request(api, confirm)[0])
        self.assertFalse(target.exists())
        self.assertEqual(raw, path.read_bytes())
        audit = self.root / "inbox/transactions" / (proposal["proposal_id"] + ".json")
        self.assertEqual("rolled_back", json.loads(audit.read_text())["state"])
        self.assertEqual(preview["target_path"], self.ok(api, confirm)["approval"]["to"])

    def test_web_edit_blocks_secrets_and_externally_changed_bytes(self):
        proposal = self.proposal("Inspect the evidence")
        self.launch()
        path = self.root / proposal["path"]
        raw = path.read_bytes()
        api = "/api/proposals/action"
        draft = {"title": "Inspect the evidence", "type": "knowledge_node", "applies_when": "",
                 "summary": "Synthetic summary.", "detail": "Synthetic details."}
        payload = {"id": proposal["proposal_id"], "draft": draft, "revision": digest(raw)}
        fake_secret = "password" + " = " + '"' + "dummy-not-a-real-secret-value" + '"'
        for field in ("title", "summary", "detail", "applies_when"):
            for action in ("preview-edit", "edit", "edit-and-approve"):
                with self.subTest(field=field, action=action):
                    status, result, _ = self.request(api, dict(payload, action=action,
                                                               draft=dict(draft, **{field: fake_secret})))
                    self.assertEqual(400, status, result)
                    self.assertNotIn(fake_secret, repr(result))
                    self.assertEqual(raw, path.read_bytes())
        preview = self.ok(api, dict(payload, action="preview-edit"))
        path.write_bytes(raw + b"\nExternal change.\n")
        for action in ("preview-edit", "edit", "edit-and-approve"):
            status, error, _ = self.request(api, dict(payload, action=action, confirmed=True,
                                                       confirmation=preview["confirmation"]))
            self.assertEqual(409, status)
            self.assertTrue(error["error"].startswith("REVISION_CONFLICT:"))
        self.assertTrue(path.read_bytes().endswith(b"External change.\n"))
        self.assertFalse(list((self.root / "inbox/transactions").glob("*.json")))

    def test_capture_studio_promote_and_canonical_edit_supersede(self):
        self.note("source", relative="sources/web/source.md", type="source")
        self.note("captured", relative="inbox/needs-review/captured.md", status="proposed",
                  source_id="source", source_path="sources/web/source.md", body="## Summary\nSample captured material.")
        self.note("editable", relative="wiki/nodes/editable.md", body="Original body.", pack_id="sample",
                  agent_visibility={"codex": False})
        self.launch()
        entry = self.ok("/api/proposals/action", {"action": "promote-capture", "id": "captured"})
        promoted = self.ok("/api/studio", {"action": "save", "id": entry["path"], "revision": entry["revision"],
                                           "draft": entry["draft"]})
        self.assertTrue((self.root / promoted["path"]).is_file())
        old = self.ok("/api/note?id=editable")
        payload = {"id": "editable", "expected_sha256": old["sha256"], "body": "Edited governance note."}
        result = self.ok("/api/note/save", payload)
        self.assertEqual("Edited governance note.", result["body"].strip())
        self.assertEqual(old["frontmatter"]["agent_visibility"], result["frontmatter"]["agent_visibility"])
        self.assertEqual(409, self.request("/api/note/save", payload)[0])
        proposed = self.ok("/api/note/save", dict(payload, mode="supersede", expected_sha256=result["sha256"],
                                                  body="Replacement proposal body."))
        self.assertEqual("proposed", proposed["status"])
        self.assertEqual("Edited governance note.", self.ok("/api/note?id=editable")["body"].strip())

    def test_hygiene_renew_feedback_recall_and_restore(self):
        self.note("health")
        self.launch()
        api = "/api/hygiene"
        for index in range(12):
            append_pack(self.root, {"pack_id": f"pack-{index}", "agent": "codex", "source_ids": ["health"]})
        self.assertTrue(self.ok("/api/bootstrap")["diagnostics"]["auto_suppressed_from_pack"])
        self.ok(api, {"action": "restore-injection", "id": "health"})
        self.assertEqual([], self.ok("/api/bootstrap")["diagnostics"]["auto_suppressed_from_pack"])
        self.ok(api, {"action": "reset-injection", "id": "health"})
        self.assertTrue(self.ok("/api/bootstrap")["diagnostics"]["auto_suppressed_from_pack"])
        self.assertEqual(1, self.ok(api, {"action": "feedback", "id": "health", "signal": "helpful"})["helpful"])
        preview = self.ok(api, {"action": "renew-preview"})
        self.assertEqual(["health"], [item["id"] for item in preview["eligible"]])
        self.assertEqual(409, self.request(api, {"action": "renew-apply", "preview_revision": "0" * 64})[0])
        result = self.ok(api, {"action": "renew-apply", "preview_revision": preview["preview_revision"]})
        self.assertEqual(["wiki/nodes/health.md"], result["updated_paths"])
        self.assertEqual(400, self.request(api, {"action": "recall", "id": "health"})[0])
        self.ok(api, {"action": "recall", "id": "health", "reason": "Replaced operational checklist."})
        self.assertEqual("recalled", self.ok("/api/note?id=health")["status"])

    def test_episode_attribution_uses_preview_revision(self):
        self.note("episode-check", project="demo", scope="project", body="Checklist before opening a review.")
        recalled = self.mcp.search_memories({"agent": "codex", "query": "Checklist", "project": "demo",
                                            "session_key": "sample"})
        self.assertIn("episode-check", [item["id"] for item in recalled["items"]])
        when = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        shared = {"session_id": "sample", "timestamp": when, "agent": "codex", "tool_call_id": "check"}
        events = [
            dict(shared, event_id="request", kind="tool_call", content="Check memory:episode-check"),
            dict(shared, event_id="result", kind="tool_result", content="Local check finished.", exit_code=0),
        ]
        fixture = self.root.parent / "attribution.jsonl"
        fixture.write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf-8")
        import_episode(self.root, fixture, "demo", "public")
        self.launch()
        api = "/api/hygiene"
        preview = self.ok(api, {"action": "episode-preview"})
        self.assertEqual(["episode-check"], [item["memory_id"] for item in preview["candidates"]])
        self.assertFalse((self.root / "logs/feedback.jsonl").exists())
        self.assertEqual(409, self.request(api, {"action": "episode-apply", "preview_revision": "0" * 64})[0])
        self.ok(api, {"action": "episode-apply", "preview_revision": preview["preview_revision"]})
        stories = self.ok("/api/bootstrap")["diagnostics"]["evidence_stories"]
        self.assertEqual("episode_verified", stories[0]["signal_source"])

    def test_conflict_pins_peers_and_creates_pending_resolution(self):
        self.note("keep", topic_key="review-order")
        self.note("replace", topic_key="review-order", body="Review after collecting records.")
        snapshot = self.launch()
        conflict, = snapshot["conflicts"]
        revisions = {peer["id"]: peer["revision"] for peer in conflict["items"]}
        payload = dict(topic_key=conflict["topic_key"], scope=conflict["scope"], project=conflict["project"],
                       revisions=revisions, keep="keep", reason="Use the agreed ordering.")
        self.assertEqual(409, self.request("/api/conflicts/resolve", dict(payload, revisions={}))[0])
        result = self.ok("/api/conflicts/resolve", payload)
        self.assertEqual("keep", result["retained_id"])
        self.assertEqual("active", self.ok("/api/note?id=replace")["status"])
        self.assertTrue((self.root / result["path"]).is_file())

    def test_semantic_conflict_dismissal_reopens_on_edit_and_retain_syncs(self):
        older = self.note("older", "Always verify the deployment checklist and record the result.",
                          title="Deployment checklist verification")
        newer = self.note("newer", "Always verify the deployment checklist and record the result.",
                          title="Deployment checklist verification", supersedes=["prior"])
        stale = self.note("stale", title="本地环境未安装 Node 运行时")
        self.note("first-policy", "Deployment alerts 禁止并行发送。", title="Deployment alerts policy")
        self.note("second-policy", "Deployment alerts 允许并行发送。", title="Deployment alerts policy")
        scores = {
            frozenset(("wiki/nodes/older.md", "wiki/nodes/newer.md")): .96,
            frozenset(("wiki/nodes/first-policy.md", "wiki/nodes/second-policy.md")): .96,
        }
        api = "/api/conflicts/action"

        def request_body(group, action, keep=None):
            return dict(action=action, group_id=group["id"], confirmed=True, keep_path=keep,
                        reason="Reviewed synthetic card contents.",
                        revisions={item["id"]: item["revision"] for item in group["items"]})

        with mock.patch("memory_conflicts.shutil.which", return_value="/test/bin/node"), mock.patch(
            "memory_embeddings.review_similarity", return_value=lambda a, b: scores.get(frozenset((a, b)))
        ):
            snapshot = self.launch()
            groups = {group["type"]: group for group in snapshot["conflicts"]}
            self.assertEqual({"policy_conflict": 1, "active_overlap": 1, "stale_fact": 1},
                             snapshot["action_summary"]["conflicts_by_type"])
            self.assertIn("/test/bin/node", groups["stale_fact"]["evidence_note"])
            self.assertTrue(all(item["excerpt"] for item in groups["policy_conflict"]["items"]))
            group = groups["active_overlap"]
            payload = request_body(group, "dismiss")
            before = {path: path.read_bytes() for path in (older, newer)}
            self.assertEqual(403, self.request(api, payload, {"X-AMH-Token": "invalid"})[0])
            self.assertEqual(400, self.request(api, dict(payload, confirmed=False))[0])
            self.ok(api, payload)
            self.assertEqual(before, {path: path.read_bytes() for path in before})
            self.assertEqual(2, self.ok("/api/bootstrap")["action_summary"]["conflicts_count"])

            older.write_bytes(before[older] + b"\nRecord the issue number.\n")
            self.assertEqual(409, self.request(api, payload)[0])
            snapshot = self.ok("/api/bootstrap")
            updated = next(row for row in snapshot["conflicts"] if row["type"] == "active_overlap")
            self.assertNotEqual(group["id"], updated["id"])
            keep = newer.relative_to(self.root).as_posix()
            with mock.patch.object(self.mcp, "embedding_index", wraps=self.mcp.embedding_index) as sync:
                response = self.ok(api, request_body(updated, "retain", keep))
                sync.assert_called_once_with(update=True)
            journal = json.loads((self.root / f"inbox/transactions/{response['transaction']}.json").read_text())
            self.assertEqual("committed", journal["state"])
            self.assertEqual(keep, journal["resolution"]["kept_path"])
            self.assertEqual(["prior", "older"], self.mcp.split_frontmatter(newer.read_text())[0]["supersedes"])
            retired = self.mcp.split_frontmatter(older.read_text())[0]
            self.assertEqual(("superseded", "newer"), (retired["status"], retired["superseded_by"]))
            self.assertTrue(older.read_text().endswith("Record the issue number.\n"))

            self.ok(api, request_body(groups["stale_fact"], "expire"))
            self.assertEqual("expired", self.mcp.split_frontmatter(stale.read_text())[0]["status"])
            self.assertEqual("deny", self.mcp.get_memory({"id": "stale", "record_log": False})["access"])
            snapshot = self.ok("/api/bootstrap")
            self.assertEqual({"policy_conflict": 1}, snapshot["action_summary"]["conflicts_by_type"])
            self.assertTrue(any(event["id"] == "stale" and event["kind"] == "expired" for event in snapshot["timeline"]))

    def test_redundant_proposal_and_capture_archive_keep_body_and_audit(self):
        self.note("current", title="Stable ingestion review checklist", supersedes=["draft"])
        draft = self.note("draft", "Source statement retained for audit.", status="proposed",
                          relative="inbox/proposals/draft.md")
        text = "Validate ingestion checks, compare timestamps and retain the independent audit observations."
        self.note("capture-one", text, status="proposed", relative="inbox/needs-review/capture-one.md")
        capture = self.note("capture-two", text, status="proposed", relative="inbox/needs-review/capture-two.md",
                            created_at=None, captured_at="2020-01-02T04:00:00+08:00")
        groups = self.launch()["conflicts"]
        self.assertEqual(["inbox_redundant"] * 2, [group["type"] for group in groups])
        capture_item = next(item for group in groups for item in group["items"] if item["id"] == "capture-two")
        self.assertEqual("2020-01-02T04:00:00+08:00", capture_item["created_at"])
        api = "/api/conflicts/action"
        for group, keep, archived in (
            (next(row for row in groups if "kept_path" in row), "wiki/nodes/current.md", draft),
            (next(row for row in groups if "kept_path" not in row), "inbox/needs-review/capture-one.md", capture),
        ):
            payload = dict(action="archive", group_id=group["id"], confirmed=True, keep_path=keep,
                           reason="Compared sources and retained the other note.",
                           revisions={item["id"]: item["revision"] for item in group["items"]})
            original_body = self.mcp.split_frontmatter(archived.read_text())[1]
            wrong_path = archived.relative_to(self.root).as_posix() if archived == draft else "inbox/missing.md"
            self.assertEqual(400, self.request(api, dict(payload, keep_path=wrong_path))[0])
            response = self.ok(api, payload)
            self.assertFalse(archived.exists())
            destination = self.root / "inbox/rejected" / archived.name
            meta, archived_body = self.mcp.split_frontmatter(destination.read_text())
            self.assertEqual(original_body, archived_body)
            self.assertEqual("rejected", meta["status"])
            audit = json.loads((self.root / f"inbox/transactions/{response['transaction']}.json").read_text())
            self.assertEqual("conflict-archive", audit["operation"])
            self.assertEqual("committed", audit["state"])
        self.assertEqual([], self.ok("/api/bootstrap")["conflicts"])

    def test_dismissed_topic_pairs_stay_dismissed_if_another_peer_leaves(self):
        for ident in ("a", "b", "c"):
            self.note(ident, topic_key="three-peers")
        group, = self.launch()["conflicts"]
        self.ok("/api/conflicts/action", {
            "action": "dismiss", "group_id": group["id"], "confirmed": True, "reason": "Reviewed scope.",
            "revisions": {item["id"]: item["revision"] for item in group["items"]},
        })
        self.note("c", status="superseded", topic_key="three-peers")
        self.assertEqual([], self.ok("/api/bootstrap")["conflicts"])
        self.note("a", body="Check a changed requirement.", topic_key="three-peers")
        current, = self.ok("/api/bootstrap")["conflicts"]
        self.assertEqual({"a", "b"}, {item["id"] for item in current["items"]})

    def test_workboard_owner_update_retains_ttl_and_rejects_stale_version(self):
        self.launch()
        api = "/api/workboard"
        self.assertEqual(400, self.request(api, {"action": "post", "task_id": "../not-allowed", "note": "Sample."})[0])
        entry = self.ok(api, {"action": "post", "agent": "codex", "task_id": "handoff", "project": "demo",
                              "note": "## Blockers\nWaiting for input.", "ttl_hours": 10})
        payload = dict(action="update", task_id="handoff", entry_id=entry["entry_id"], note="Ready for verification.",
                       expected_updated_at=entry["created_at"])
        self.assertEqual(403, self.request(api, dict(payload, agent="claude_code"))[0])
        updated = self.ok(api, payload)
        self.assertEqual(entry["expires_at"], updated["expires_at"])
        self.assertEqual(409, self.request(api, payload)[0])
        task, = self.ok("/api/bootstrap")["workboard"]["tasks"]
        self.assertEqual("Ready for verification.", task["entries"][0]["note"])

    def test_team_overlay_is_inspectable_and_read_only(self):
        team = self.root.parent / "team"
        path = team / "wiki/nodes/shared.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(self.mcp.markdown_with_frontmatter(
            {"id": "shared", "title": "Team note", "status": "active", "sensitivity": "public"}, "Shared guidance.",
        ).replace("\n", "\r\n").encode())
        memory_overlay.configure(self.root, self.mcp.yaml_like_load, str(team))
        snapshot = self.launch()
        item = next(item for item in snapshot["active_memories"] if item["id"] == "shared")
        self.assertEqual("team", item["layer"])
        note = self.ok("/api/note?id=wiki/nodes/shared.md&layer=team")
        self.assertFalse(note["editable"])
        self.assertEqual(400, self.request("/api/note/save", {"id": item["path"], "layer": "team",
                                                            "expected_sha256": digest(path.read_bytes()), "body": "Overwrite"})[0])

    def test_cli_repo_isolation_and_no_open(self):
        self.note("cli-smoke", title="本机记忆测试")
        launch = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "bin/agent-memory-cli"), "ui", "--repo", str(self.root),
             "--port", "0", "--no-open"],
            cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            line = launch.stdout.readline()
            self.assertRegex(line, r"http://127\.0\.0\.1:\d+/launch\?token=")
            self.assert_cli_http(line.split()[-1])
        finally:
            launch.terminate()
            launch.communicate(timeout=8)

    def assert_cli_http(self, url):
        from urllib.parse import urlsplit
        launch = urlsplit(url)
        conn = http.client.HTTPConnection(launch.hostname, launch.port, timeout=8)
        try:
            conn.request("GET", launch.path + "?" + launch.query)
            response = conn.getresponse()
            self.assertEqual(302, response.status)
            cookie = response.headers["Set-Cookie"].split(";", 1)[0]
            response.read()
            for route in ("/", "/styles.css", "/app.js", "/graph.js", "/graph-space.js", "/studio.js", "/favicon.svg",
                          "/api/bootstrap", "/api/note?id=cli-smoke"):
                with self.subTest(route=route):
                    conn.request("GET", route, headers={"Cookie": cookie})
                    response = conn.getresponse()
                    self.assertEqual(200, response.status)
                    body = response.read()
                    self.assertTrue(body)
                    if route.startswith("/api/note"):
                        self.assertEqual("本机记忆测试", json.loads(body)["title"])
        finally:
            conn.close()

    def test_applies_when_indexed_for_recall_and_web_edit_project_and_hard_rule(self):
        import memory_embeddings
        self.note("trigger-indexed", title="Generic cache guide", body="Keep cache entries small.",
                  applies_when="When diagnosing quartz-beacon-991 failover spikes")
        self.mcp._refresh_index()
        recalled = self.mcp.search_memories({"agent": "codex", "query": "quartz-beacon-991"})
        self.assertIn("trigger-indexed", [item["id"] for item in recalled["items"]])
        passage = memory_embeddings.passage("Generic cache guide", "Keep cache entries small.",
                                            "Keep cache entries small.",
                                            applies_when="When diagnosing quartz-beacon-991 failover spikes")
        self.assertIn("quartz-beacon-991", passage)

        prop_path = self.root / "inbox/proposals/prop_proj_edit.md"
        prop_path.parent.mkdir(parents=True, exist_ok=True)
        prop_path.write_text(self.mcp.markdown_with_frontmatter({
            "id": "prop_proj_edit", "title": "Project norm test", "type": "preference",
            "status": "proposed", "scope": "project", "project": "/work/信息安全",
            "sensitivity": "public", "created_at": "2026-12-09T00:00:00Z", "updated_at": "2026-12-09T00:00:00Z",
        }, "## Summary\nOriginal summary.\n"), encoding="utf-8")
        self.launch()
        note = self.ok("/api/note?id=inbox/proposals/prop_proj_edit.md")
        preview = self.ok("/api/proposals/action", {
            "action": "preview-edit", "id": "prop_proj_edit", "revision": note["sha256"],
            "draft": {
                "title": "Project norm test", "type": "hard_rule", "project": "/work/信息安全/",
                "applies_when": "在信息安全仓库新增规则时", "summary": "Normalized summary.", "detail": "Normalized detail.",
            },
        })
        self.assertEqual("信息安全", preview["project"])
        self.assertEqual("project", preview["scope"])
        self.assertEqual("wiki/project-rules/prop_proj_edit.md", preview["target_path"])
        global_preview = self.ok("/api/proposals/action", {
            "action": "preview-edit", "id": "prop_proj_edit", "revision": note["sha256"],
            "draft": {
                "title": "Project norm test", "type": "hard_rule", "project": "",
                "applies_when": "跨项目交付代码时", "summary": "Global summary.", "detail": "Global detail.",
            },
        })
        self.assertEqual("", global_preview["project"])
        self.assertEqual("global", global_preview["scope"])


if __name__ == "__main__":
    unittest.main()
