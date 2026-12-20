import contextlib
from datetime import date, datetime
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import test_memory_foundation as foundation

sys.path.insert(0, str(foundation.ROOT / "scripts"))
import memory_changes
import memory_obsidian
from memory_episodes import digest
from memory_trace import append_pack


class ObsidianTests(unittest.TestCase):
    memory = foundation.FoundationTests.memory

    def setUp(self):
        foundation.FoundationTests.setUp(self)
        self.m.SOURCE_INDEX_PATH = self.root / "indexes/source-index.json"
        self.m.load_policy = lambda: self.m.yaml_like_load(
            (self.root / "policies/agent-permissions.yaml").read_text(encoding="utf-8")
        )
        repo = foundation.ROOT
        for name in (".gitignore", "policies/agent-permissions.yaml"):
            self.write(name, (repo / name).read_text(encoding="utf-8"))
        # Avoid the registry's historical authoring date aging the copied test fixture.
        registry = (repo / "agents/registry.md").read_text(encoding="utf-8")
        self.write("agents/registry.md", registry.replace(
            "\nupdated_at:", f"\nlast_validated_at: {date.today().isoformat()}\nupdated_at:", 1))

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def run_git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True)

    def install_cli(self):
        repo = foundation.ROOT
        shutil.copytree(repo / "bin", self.root / "bin")
        shutil.copytree(repo / "scripts", self.root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(repo / "integrations/obsidian-plugin", self.root / "integrations/obsidian-plugin")
        self.run_git("init", "-q")

    def command(self, *args):
        proc = subprocess.run(
            [sys.executable, str(self.root / "bin/agent-memory-cli"), *args],
            cwd=self.root, capture_output=True, text=True, check=False,
            env={**os.environ, "HOME": str(self.root / "test-home")},
        )
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    @staticmethod
    def canvas_files(canvas):
        return {node["id"]: re.search(r"\[\[([^|]+)\|打开原笔记\]\]", node["text"])[1] + ".md"
                for node in canvas["nodes"]}

    def test_index_and_get_exclude_obsidian_artifacts_including_legacy_rows(self):
        artifacts = [
            ".obsidian/settings.md", ".trash/removed.md", "obsidian/Dashboard.md",
            "2026-11-29.md", "Untitled.md", "integrations/obsidian-plugin/internal.md",
        ]
        with contextlib.closing(self.m.connect_db()) as conn:
            self.m.init_db(conn)
            for i, relative in enumerate(artifacts):
                note = self.write(relative, self.m.markdown_with_frontmatter(
                    {"id": f"excluded-{i}", "sensitivity": "public"}, "Excluded note",
                ))
                self.assertTrue(self.m.index_file(conn, note))
            conn.commit()

        self.assertEqual("deny", self.m.get_memory({"id_or_path": artifacts[-1]})["access"])
        (self.root / "integration-alias.md").symlink_to(self.root / artifacts[-1])
        (self.root / "root-alias.md").symlink_to(self.root / "obsidian/Dashboard.md")
        for relative in ("Untitled.canvas", "Untitled.base"):
            self.write(relative, "Obsidian scaffold")
        keep = self.write("projects/ours/2026-11-29.md", "A project note")
        report = self.m.refresh_index()
        self.assertEqual(len(artifacts), report["removed"])
        with contextlib.closing(self.m.connect_db()) as conn:
            indexed = {row["path"] for row in conn.execute("SELECT path FROM files")}
        self.assertIn(keep.relative_to(self.root).as_posix(), indexed)
        self.assertTrue(indexed.isdisjoint(artifacts + ["integration-alias.md", "root-alias.md", "Untitled.canvas", "Untitled.base"]))
        for relative in artifacts + [
            str(self.root / ".obsidian/settings.md"), "projects/../.trash/removed.md", "root-alias.md",
            ".obsidian", ".trash", "obsidian", "integrations", "integration-alias.md",
            str(self.root / artifacts[-1]), "projects/../" + artifacts[-1],
        ]:
            with self.subTest(relative=relative):
                self.assertEqual("deny", self.m.get_memory({"id_or_path": relative})["access"])
        for i in range(len(artifacts)):
            with self.assertRaises(KeyError):
                self.m.get_memory({"id": f"excluded-{i}"})

    def test_cli_sync_generates_private_views_from_existing_memory(self):
        self.install_cli()
        self.write("projects/ours/overview.md", "# Project overview")
        old = self.memory("legacy", "ours", "project", status="superseded", superseded_by="current")
        current = self.memory("current", "ours", "project", title="Deployment checklist")
        self.memory("hidden", "ours", "project", sensitivity="confidential", title="Deployment checklist")
        self.memory("elsewhere", "other", "project", title="Deployment checklist")
        proposal = self.m.propose_write({
            "title": "Deployment checklist", "project": "ours", "body": "Deployment checklist update.",
        })
        self.write("sources/web/src_example.md", self.m.markdown_with_frontmatter(
            {"id": "src_example", "status": "proposed", "type": "source"}, "Original evidence",
        ))
        self.write("inbox/needs-review/node_example.md", self.m.markdown_with_frontmatter(
            {"id": "node_example", "title": "Deployment checklist evidence", "status": "proposed",
             "type": "knowledge_node", "sensitivity": "project-public", "project": "ours"},
            "Pending evidence",
        ))
        self.write("indexes/source-index.json", json.dumps({
            "sources": {"src_example": {"path": "sources/web/src_example.md"}},
            "nodes": {"node_example": {"source_id": "src_example"}},
        }))
        before = {path: path.read_bytes() for path in (old, current)}
        self.assertFalse(self.command("obsidian", "status")["views_synced"])
        status = self.command("obsidian", "sync")
        self.assertEqual({
            "obsidian_dir_present": False,
            "plugin_version": "3.7.0",
            "views_synced": True,
            "graph_color_groups": 0,
            "bookmarks_configured": False,
            "plugin_installed": False,
            "plugin_enabled_in_config": False,
            "active_count": 4,
            "pending_proposals_count": 1,
            "needs_review_count": 1,
            "gitignore_protected": True,
        }, status)
        self.assertEqual(status, self.command("obsidian", "status"))
        directory = self.root / "obsidian"
        self.assertEqual(0o700, stat.S_IMODE(directory.stat().st_mode))
        self.assertEqual(set(memory_obsidian.VIEWS), {p.name for p in directory.iterdir()})
        for view in directory.iterdir():
            self.assertEqual(0o600, stat.S_IMODE(view.stat().st_mode))
        ignored = self.run_git("check-ignore", "obsidian/Dashboard.md", ".obsidian/graph.json", ".trash/removed.md",
                               "obsidian/Lineage.canvas", "obsidian/Governance-Alerts.base")
        self.assertEqual(5, len(ignored.splitlines()))
        dashboard = (directory / "Dashboard.md").read_text()
        self.assertIn("Repo edits, tests, code review, local automation", dashboard)
        self.assertNotIn("| Sensitivity | Active memories |", dashboard)
        headings = [line for line in dashboard.splitlines() if line.startswith("#")]
        self.assertTrue(all(re.search(r"[\u4e00-\u9fff]", heading) for heading in headings), headings)
        self.assertIn("## 日常维护", headings)
        self.assertIn("## 待审收件箱（B 区）", headings)
        ident = proposal["proposal_id"]
        self.assertIn(f"[[inbox/proposals/{ident}|Deployment checklist]]", dashboard)
        self.assertIn(f"proposals approve {ident}", dashboard)
        self.assertIn(f'proposals reject {ident} --reason "..."', dashboard)
        self.assertIn("[[inbox/needs-review/node_example|Deployment checklist evidence]]", dashboard)
        matches = [line for line in dashboard.splitlines() if "相似正式记忆 ·" in line]
        self.assertEqual(2, len(matches))
        self.assertTrue(all("[[wiki/nodes/current|current]]" in line for line in matches))
        self.assertTrue(all("hidden" not in line and "elsewhere" not in line for line in matches))
        self.assertIn("[[wiki/nodes/current|current]] — ", dashboard.split("## 超期记忆预警")[1])
        graph = (directory / "Lineage-Graph.md").read_text()
        self.assertIn("[[projects/ours/overview|ours]]", graph)
        self.assertRegex(graph, r"\[\[wiki/nodes/legacy\|.*?\]\] — 覆盖演化 → \[\[wiki/nodes/current\|Deployment checklist\]\]")
        self.assertIn("[[sources/web/src_example|src_example]] — 拆解切片 → [[inbox/needs-review/node_example|Deployment checklist evidence]]", graph)
        for file, state, label, last_column in (
            ("Active-Memories.base", "active", "Active Canonical Memories", "note.updated_at"),
            ("Review-Inbox.base", "proposed", "Pending Review Queue", "note.created_at"),
        ):
            content = (directory / file).read_text()
            self.assertIn(f"'status == \"{state}\"'", content)
            self.assertIn("- not:\n        - 'file.inFolder(\"obsidian\")'", content)
            self.assertIn(f'type: table\n    name: "{label}"', content)
            self.assertIn(f"{last_column}]", content)
            self.assertIn("note.topic_key", content)
        alerts = (directory / "Governance-Alerts.base").read_text()
        self.assertIn("""- not:
        - 'file.inFolder("obsidian")'
    - or:
        - 'status == "proposed"'
        - 'topic_key != null'""", alerts)
        self.assertIn('type: table\n    name: "Governance Alerts"', alerts)
        self.assertIn("note.topic_key", alerts)
        canvas = json.loads((directory / "Lineage.canvas").read_text())
        files = self.canvas_files(canvas)
        self.assertEqual({"wiki/nodes/current.md", "wiki/nodes/legacy.md", "inbox/needs-review/node_example.md",
                          "sources/web/src_example.md", "projects/ours/overview.md", proposal["path"]}, set(files.values()))
        self.assertTrue({
            ("wiki/nodes/legacy.md", "wiki/nodes/current.md", "5"),
            ("sources/web/src_example.md", "inbox/needs-review/node_example.md", "3"),
        }.issubset({(files[edge["fromNode"]], files[edge["toNode"]], edge["color"]) for edge in canvas["edges"]}))
        self.assertIn("Original evidence", next(node["text"] for node in canvas["nodes"]
                                                if files[node["id"]] == "sources/web/src_example.md"))
        self.assertEqual(before, {path: path.read_bytes() for path in (old, current)})

    def test_lineage_reconnects_real_approval_history_and_typed_links(self):
        self.install_cli()
        def write_note(path, body, **meta):
            self.write(path, self.m.markdown_with_frontmatter(meta, body))
            return path

        source = write_note("sources/web/document.md", "# Original\n\nRecover the saved configuration.",
                            id="src_chain", title="Original source", type="source")
        capture = write_note("inbox/needs-review/slice.md", "The backup includes the environment configuration.",
                             id="slice", title="Capture slice", source_id="src_chain", status="proposed")
        pending = self.m.propose_write({"title": "Recovery decision", "body": "Read the latest backup before recovering."})
        proposal, ident = pending["path"], pending["proposal_id"]
        meta, body = self.m.split_frontmatter((self.root / proposal).read_text())
        revision = write_note("wiki/nodes/revision.md", "Use the reviewed snapshot instead.",
                              id="revision", supersedes=[ident], derived_from=[ident], status="active")
        citation = write_note("wiki/nodes/citation.md", "[[revision#How to restore|Reference]]",
                              id="citation", status="active")
        followup = write_note("wiki/nodes/followup.md", f"Use [[{ident}]] as a baseline.",
                              id="followup", evidence_refs=[f"proposal:{ident}"], status="active")
        write_note(proposal, body, **dict(meta, captured_from="slice", target_page=revision))
        before = self.command("obsidian", "data")["lineage"]
        self.assertIn((capture, proposal, "refine"), {(e["from"], e["to"], e["kind"]) for e in before["edges"]})
        self.assertIn((proposal, revision, "target"), {(e["from"], e["to"], e["kind"]) for e in before["edges"]})
        approved = self.command("proposals", "approve", ident, "--exact")["to"]
        self.assertFalse((self.root / proposal).exists())

        snapshot = self.command("obsidian", "data")
        lineage = snapshot["lineage"]
        edges = {(e["from"], e["to"], e["kind"]) for e in lineage["edges"]}
        self.assertTrue({
            (source, capture, "slice"), (capture, proposal, "refine"), (proposal, approved, "archive"),
            (approved, revision, "supersede"), (citation, revision, "cite"),
            (proposal, followup, "evidence"), (followup, approved, "cite"),
        } <= edges)
        self.assertNotIn((approved, revision, "derive"), edges)
        archive = lineage["nodes"][proposal]
        self.assertEqual(("proposal", "approved", None, approved),
                         (archive["layer"], archive["status"], archive["path"], archive["archive_path"]))
        for key, excerpt in ((source, "saved configuration"), (capture, "environment configuration"),
                             (proposal, "latest backup"), (approved, "latest backup"), (revision, "reviewed snapshot")):
            self.assertIn(excerpt, lineage["nodes"][key]["summary"])
        self.assertTrue(all(edge["label"] and edge["label_en"] for edge in lineage["edges"]))
        self.command("obsidian", "sync")
        canvas = json.loads((self.root / "obsidian/Lineage.canvas").read_text())
        self.assertTrue(any("审批归档" == edge["label"] for edge in canvas["edges"]))
        self.assertTrue(any("打开归档记忆" in node["text"] and "latest backup" in node["text"] for node in canvas["nodes"]))

    def test_lineage_ignores_ambiguous_names_prepared_approval_and_code_examples(self):
        self.install_cli()
        proposal = "inbox/proposals/historical.md"
        path = self.memory("historical")
        self.write("wiki/other/same.md", "# Other file")
        self.write("wiki/nodes/same.md", "# Different file")
        self.write("wiki/links.md", "# Links\n\n[[same]]\n\n```md\n[[historical]]\n```\n\n[[wiki/other/same|Exact link]]")
        self.write("inbox/transactions/historical.json", json.dumps({
            "state": "prepared", "operation": "create", "files": {
                proposal: {"before": self.m.markdown_with_frontmatter({"id": "historical", "status": "proposed"}, "Pending"),
                           "after": None},
                path.relative_to(self.root).as_posix(): {"before": None, "after": path.read_text()},
            },
        }))
        lineage = memory_obsidian.lineage_data(self.m, memory_obsidian.vault_notes(self.root, self.m))
        self.assertNotIn(proposal, lineage["nodes"])
        self.assertEqual([("wiki/links.md", "wiki/other/same.md", "cite")],
                         [(edge["from"], edge["to"], edge["kind"]) for edge in lineage["edges"]])

    def test_health_facets_separate_validation_and_age_from_policy_warnings(self):
        today = date.today().isoformat()
        self.assertEqual({"age_days": 0, "verification": "verified"}, memory_obsidian.health_facets({
            "last_validated_at": today, "observed_at": "2000-01-01", "verification_kind": "inferred",
        }))
        self.assertEqual({"age_days": None, "verification": "inferred"}, memory_obsidian.health_facets({
            "created_at": "2999-01-01", "authority_level": "inferred",
        }))
        self.assertEqual({"age_days": 0, "verification": "unverified"}, memory_obsidian.health_facets({
            "last_validated_at": "invalid", "observed_at": today,
        }))

    def test_health_dashboard_compares_live_metrics_and_splits_stale_memory_by_m4_policy(self):
        self.install_cli()
        today = date.today().isoformat()
        fact = self.memory("fact", type="knowledge_node")
        self.memory("preference", type="preference")
        self.memory("protected", type="procedural", authority_level="project_rule")
        self.memory("project-rule", type="project_rule")
        self.memory("refreshed", type="knowledge_node", last_validated_at=today)
        self.memory("retired", type="decision", status="superseded", superseded_at=today)
        self.m.propose_write({"title": "Pending", "body": "Pending proposal evidence."})
        self.write("inbox/needs-review/capture.md", self.m.markdown_with_frontmatter(
            {"id": "capture", "status": "proposed", "type": "knowledge_node"}, "Pending capture",
        ))
        self.write("sources/web/proposed.md", self.m.markdown_with_frontmatter(
            {"id": "external", "status": "proposed", "type": "source"}, "Outside the review inbox",
        ))
        self.write("exports/codex/AGENTS.md", "x\n" * 180)
        self.write("exports/claude/CLAUDE.md", "x\n" * 181)
        self.write("test-home/.codex/AGENTS.md", "x" * 25001)
        for idx in range(10):
            append_pack(self.root, {"pack_id": f"pack-{idx}", "source_ids": ["fact", "fact"], "created_at": today,
                                    "agent": "codex" if idx < 7 else "gemini_cli"})
        append_pack(self.root, {"pack_id": "pack-0", "agent": "duplicate", "source_ids": ["fact"]})
        dashboard = self.root / "obsidian/Dashboard.md"
        views = self.command("obsidian", "sync", "--configure-vault")
        self.assertTrue(views["plugin_installed"])
        self.assertEqual(1, views["pending_proposals_count"])
        self.assertEqual(1, views["needs_review_count"])
        content = dashboard.read_text()
        for label in ("总体运行诊断", "默认上下文召回已有运行记录", "尚无反馈",
                      "近 30 天有记忆被替代", "提案与采集收件箱有待分拣",
                      "exports/claude/CLAUDE.md 接近宿主读取上限", "AGENTS.md 超过高水位",
                      "已自动移出默认上下文注入（保留按需搜索）", "尚无深读或有用反馈",
                      "bin/agent-memory-cli evolve renew", "bin/agent-memory-cli proposals list",
                      "hygiene feedback MEMORY_ID --helpful", "memory recall MEMORY_ID --reason"):
            self.assertIn(label, content)
        self.assertNotIn("| Signal |", content)
        self.assertNotIn("| Startup file |", content)
        protected, decays = content.split("### 排序保护的规则与偏好")[1].split("### 超期的事实与推断记忆")
        for ident in ("preference", "protected", "project-rule"):
            self.assertIn(f"[[wiki/nodes/{ident}|{ident}]]", protected)
        self.assertIn("[[wiki/nodes/fact|fact]]", decays)
        self.assertNotIn("[[wiki/nodes/refreshed|refreshed]]", decays)
        alerts = json.loads(subprocess.check_output(
            ["ruby", "-ryaml", "-rjson", "-e", "puts JSON.generate(YAML.safe_load(File.read(ARGV[0])))",
             str(self.root / "obsidian/Governance-Alerts.base")],
            text=True,
        ))
        expressions = alerts["filters"]["and"][1]["or"]
        self.assertIn('file.path == "wiki/nodes/fact.md"', expressions)
        self.assertNotIn('file.path == "wiki/nodes/refreshed.md"', expressions)
        views_by_name = {view["name"]: view for view in alerts["views"]}
        decay_view = views_by_name["Decay-Demoted Factual / Inferred Notes"]
        self.assertEqual(['file.path == "wiki/nodes/fact.md"'], decay_view["filters"]["or"])
        snapshot = self.command("obsidian", "data")
        self.assertEqual("3.7.0", snapshot["vault_status"]["plugin_version"])
        telemetry = snapshot["telemetry"]
        self.assertEqual({"codex": 7, "gemini_cli": 3}, telemetry["packs_by_agent"])
        self.assertEqual(1, telemetry["source_notes"])
        self.assertEqual(int(dashboard.stat().st_mtime),
                         int(datetime.fromisoformat(telemetry["dashboard_updated_at"]).timestamp()))
        diagnosis = snapshot["diagnostics"]
        self.assertEqual({"helpful": 0, "misleading": 0, "verified": 0}, diagnosis["feedback_counts"])
        self.assertEqual("pack", diagnosis["recall_state"])
        self.assertEqual("unobserved", diagnosis["feedback_state"])
        self.assertTrue(diagnosis["recent_lifecycle_changes"])
        self.assertEqual("warning", diagnosis["startup_state"])
        self.assertEqual({"warning", "high"}, {file["level"] for file in diagnosis["startup_warnings"]})
        self.assertIn("提案与采集收件箱有待分拣", diagnosis["overview"]["review"]["headline"])
        self.assertIn("提案《Pending》", diagnosis["overview"]["review"]["detail"])
        suppressed, = diagnosis["auto_suppressed_from_pack"]
        self.assertEqual("fact", suppressed["id"])
        self.assertTrue(suppressed["auto_demoted_from_pack"])
        self.assertIn("尚无深读或有用反馈", suppressed["explanation"])
        groups = {note["id"]: note["stale_group"] for note in snapshot["active_memories"]
                  if note["path"].startswith("wiki/")}
        self.assertEqual({"fact": "decay", "refreshed": "decay", "preference": "protected",
                          "protected": "protected", "project-rule": "protected"}, groups)
        metrics = self.command("hygiene", "metrics", "--json")
        self.assertEqual(10, metrics["total_recalled_entries"])
        stale = self.command("hygiene", "stale", "--json", "--with-metrics")
        self.assertEqual(metrics, stale["metrics"])
        self.assertEqual({"fact", "preference", "protected", "project-rule"}, {item["id"] for item in stale["items"]})

        before = fact.read_bytes()
        self.command("hygiene", "feedback", "fact", "--helpful", "--json")
        self.command("hygiene", "feedback", "fact", "--misleading", "--json")
        self.command("hygiene", "feedback", "fact", "--signal", "misleading", "--json")
        content = dashboard.read_text()
        self.assertNotIn("尚无反馈", content)
        self.assertNotIn("已自动移出默认上下文注入（保留按需搜索）", content)
        self.assertIn("已收到 2 次误导反馈", content)
        self.assertEqual(before, fact.read_bytes())

    def test_governance_renewal_confirmation_rejects_changed_preview_then_applies_current_revisions(self):
        self.install_cli()
        first = self.memory("first")
        second = self.memory("second")
        for index in range(2):
            append_pack(self.root, {"pack_id": f"pack-{index}", "source_ids": ["first", "second"]})
        self.command("hygiene", "feedback", "first", "--helpful", "--json")
        preview = self.command("evolve", "renew", "--json")
        self.assertEqual(["first"], [item["id"] for item in preview["eligible"]])
        before = (first.read_bytes(), second.read_bytes())
        self.command("hygiene", "feedback", "second", "--helpful", "--json")
        apply = ("evolve", "renew", "--apply", "--if-preview")
        result = subprocess.run(
            [sys.executable, str(self.root / "bin/agent-memory-cli"), *apply, preview["preview_revision"], "--json"],
            cwd=self.root, capture_output=True, text=True,
        )
        self.assertEqual(1, result.returncode)
        self.assertIn("Preview again", json.loads(result.stdout)["error"])
        self.assertEqual(before, (first.read_bytes(), second.read_bytes()))
        reviewed = self.command("evolve", "renew", "--json")
        applied = self.command(*apply, reviewed["preview_revision"], "--json")
        self.assertEqual(["wiki/nodes/first.md", "wiki/nodes/second.md"], applied["updated_paths"])
        self.command("obsidian", "sync")
        self.assertIn("巡检范围内没有超期记忆", (self.root / "obsidian/Dashboard.md").read_text())

    def test_cli_simulate_pack_explains_without_creating_or_appending_pack_log(self):
        self.install_cli()
        self.memory("visible", "ours", "project")
        self.memory("private", "ours", "project", sensitivity="local-private")
        self.memory("denied", "ours", "project", agent_visibility={"codex": False})
        args = ("obsidian", "simulate-pack", "--agent", "codex", "--task", "memory overview sharedneedle",
                "--project", "ours", "--cwd", str(self.root), "--budget", "6000", "--json")
        log = self.root / "logs/packs.ndjson"
        self.assertFalse(log.exists())
        pack = self.command(*args)
        self.assertFalse(log.exists())
        self.assertIn("visible", pack["source_ids"])
        self.assertIn("private", pack["source_ids"])
        self.assertNotIn("denied", pack["source_ids"])
        self.assertIn("sharedneedle", pack["content"])
        self.assertEqual(6000, pack["budget_tokens"])
        self.assertEqual(len(pack["content"].encode("utf-8")), pack["estimated_tokens"])
        by_id = {item["id"]: item for item in pack["explanations"]}
        self.assertIn("overview", by_id["visible"]["matched_terms"])
        self.assertIsNotNone(by_id["visible"]["bm25_score"])
        self.assertIsNone(by_id["private"]["bm25_score"])
        self.assertIn("reference_only", {item["reason"] for item in pack["filtered_items"]})
        self.assertGreater(pack["filtered_summary"]["denied_count"], 0)
        append_pack(self.root, {"pack_id": "existing", "source_ids": ["visible"], "created_at": "2025-01-01"})
        before = log.read_bytes()
        limited = self.command(*args[:-3], "--budget", "1", "--json")
        self.assertGreater(limited["filtered_summary"]["budget_omitted_count"], 0)
        self.assertEqual("", limited["content"])
        self.assertEqual(before, log.read_bytes())

    def test_cli_data_reports_runtime_and_environment_team_overlay(self):
        self.install_cli()
        self.memory("personal")
        empty = {"attached": False, "team_vault_path": None, "team_memory_count": 0,
                 "team_firewall_blocked": 0}
        with mock.patch.dict(os.environ, {"AGENT_MEMORY_TEAM_VAULT": ""}):
            self.assertEqual(empty, self.command("obsidian", "data")["overlay"])
            with tempfile.TemporaryDirectory() as folder:
                team = Path(folder).resolve()
                (team / "wiki/nodes").mkdir(parents=True)
                for ident, sensitivity, status in (
                    ("shared", "project-public", "active"),
                    ("private-team", "local-private", "active"),
                    ("proposed-team", "public", "proposed"),
                ):
                    (team / "wiki/nodes" / f"{ident}.md").write_text(self.m.markdown_with_frontmatter(
                        dict(id=ident, title=ident, type="decision", sensitivity=sensitivity, status=status),
                        "Team note",
                    ))
                before = sorted((path.relative_to(team), path.read_bytes()) for path in team.rglob("*.md"))
                expected = {"attached": True, "team_vault_path": str(team), "team_memory_count": 1,
                            "team_firewall_blocked": 1}
                with mock.patch.dict(os.environ, {"AGENT_MEMORY_TEAM_VAULT": str(team)}):
                    data = self.command("obsidian", "data")
                self.assertEqual(expected, data["overlay"])
                self.assertEqual({"agents_registry": "personal", "personal": "personal", "shared": "team"},
                                 {item["id"]: item["layer"] for item in data["active_memories"]})
                self.assertEqual(3, data["counts"]["active"])
                self.command("overlay", "attach", str(team), "--json")
                self.assertEqual(expected, self.command("obsidian", "data")["overlay"])
                self.assertEqual(before, sorted((p.relative_to(team), p.read_bytes()) for p in team.rglob("*.md")))
                self.command("overlay", "detach", "--json")
                self.assertEqual(empty, self.command("obsidian", "data")["overlay"])

    def test_cli_delegation_preview_caps_personal_and_team_recall_without_issuing_token(self):
        self.install_cli()
        self.memory("public", "ours", "project")
        self.memory("shared", "ours", "project", sensitivity="project-public")
        self.memory("personal-private", "ours", "project", sensitivity="local-private")
        self.memory("foreign", "other", "project")
        args = ("obsidian", "simulate-pack", "--agent", "codex", "--task", "memory overview sharedneedle",
                "--project", "ours", "--json")
        with tempfile.TemporaryDirectory() as folder:
            team = Path(folder).resolve()
            note = team / "wiki/nodes/team-public.md"
            note.parent.mkdir(parents=True)
            note.write_text(self.m.markdown_with_frontmatter(
                dict(id="team-public", title="memory overview sharedneedle", sensitivity="public",
                     scope="global", type="decision"), "Team note",
            ))
            with mock.patch.dict(os.environ, {"AGENT_MEMORY_TEAM_VAULT": str(team)}):
                full = self.command(*args)
                public = self.command(*args, "--delegation-sensitivity", "public")
                project = self.command(*args, "--delegation-sensitivity", "project-public")
                parent_capped = self.command(
                    *args[:3], "chatgpt", *args[4:], "--delegation-sensitivity", "project-public",
                )
        fixtures = {"public", "shared", "personal-private", "team-public", "foreign"}
        self.assertEqual(fixtures - {"foreign"}, fixtures.intersection(full["source_ids"]))
        self.assertEqual({"public", "team-public"}, fixtures.intersection(public["source_ids"]))
        self.assertEqual({"public", "shared", "team-public"}, fixtures.intersection(project["source_ids"]))
        self.assertEqual({"team-public": "team", "public": "personal"},
                         {item["id"]: item["layer"] for item in public["explanations"] if item["id"] in fixtures})
        self.assertNotIn("shared", parent_capped["source_ids"])
        self.assertNotIn("personal-private", json.dumps(project))
        self.assertFalse((self.root / "logs/packs.ndjson").exists())
        self.assertFalse((self.root / "logs/delegation-revoked.json").exists())
        self.assertEqual([], list((self.root / "indexes").glob("*.key")))

    def test_cli_inspect_reports_policy_recalls_feedback_anchors_and_lineage(self):
        self.install_cli()
        old = self.memory("old", status="superseded", superseded_by="current")
        current = self.memory("current", "ours", "project", sensitivity="local-private", topic_key="retry:limits",
                              anchors=["present.txt", "missing.txt", "../invalid.txt"],
                              supersedes=[old.relative_to(self.root).as_posix()])
        self.memory("peer", "ours", "project", topic_key="retry:limits")
        self.memory("successor", status="superseded", supersedes=["current"])
        self.write("external/present.txt", "A valid repository anchor")
        self.command("hygiene", "feedback", "current", "--signal", "helpful", "--json")
        self.command("hygiene", "feedback", "current", "--signal", "misleading", "--json")
        for pack_id, created_at in [
            ("second", "2026-09-02T02:00:00Z"),
            ("first", "2026-09-02T08:00:00+08:00"),
            ("second", "2026-12-01T00:00:00Z"),
        ]:
            append_pack(self.root, {"pack_id": pack_id, "created_at": created_at, "source_ids": ["current", "current"]})
        relative = current.relative_to(self.root).as_posix()
        def inspect(value):
            return self.command("obsidian", "inspect", value, "--repo", str(self.root / "external"), "--json")

        item = inspect(relative)
        self.assertEqual(item, inspect("current"))
        self.assertEqual(item, inspect(str(current)))
        self.assertTrue(item["found"])
        self.assertEqual(("current", "active", "ours", "local-private", "retry:limits"),
                         tuple(item[key] for key in ("id", "status", "project", "sensitivity", "topic_key")))
        self.assertEqual(2, item["recall_count"])
        self.assertEqual("2026-09-02T02:00:00Z", item["last_recalled_at"])
        self.assertEqual({"helpful": 1, "misleading": 1}, item["feedback"])
        self.assertEqual(["missing.txt"], item["anchor_missing"])
        self.assertEqual(["../invalid.txt"], item["anchor_invalid"])
        visibility = {agent["agent"]: agent for agent in item["agent_visibility"]}
        self.assertEqual(set(self.m.load_policy()["agents"]), set(visibility))
        self.assertEqual("deny", visibility["chatgpt"]["access"])
        self.assertEqual("reference", visibility["codex"]["access"])
        self.assertIn("code review", visibility["codex"]["role"])
        self.assertEqual(["peer"], [peer["id"] for peer in item["conflict_with"]])
        self.assertEqual(["old"], [note["id"] for note in item["lineage"]["supersedes"]])
        self.assertEqual(["successor"], [note["id"] for note in item["lineage"]["superseded_by"]])
        self.assertIsNone(item["lineage"]["source_path"])

        proposal = self.m.propose_write({"title": "Inspect me", "type": "decision", "body": "Review this decision."})
        pending = inspect(proposal["path"])
        self.assertEqual("proposed", pending["status"])
        self.assertEqual(proposal["proposal_id"], pending["proposal_key"])
        self.assertEqual(f"wiki/decisions/{proposal['proposal_id']}.md", pending["approval_target"])
        capture = self.m.write_capture_source("text", {"text": "Source evidence."})
        captured = inspect(capture["node_paths"][0])
        self.assertEqual(capture["source_path"], captured["lineage"]["source_path"])
        self.assertEqual({"found": False}, inspect("missing.md"))
        self.assertEqual({"found": False}, inspect("/outside/test.md"))

    def test_cli_timeline_and_conflict_canvas_track_only_related_notes(self):
        self.install_cli()
        self.command("obsidian", "sync")
        canvas_path = self.root / "obsidian/Lineage.canvas"
        self.assertEqual({"nodes": [], "edges": []}, json.loads(canvas_path.read_text()))
        left = self.memory("left", "ours", "project", topic_key="retry:limits",
                           created_at="2026-09-01", approved_at="2026-09-02", updated_at="2026-09-03")
        meta, body = self.m.split_frontmatter(left.read_text())
        left.write_text(self.m.markdown_with_frontmatter(meta, body + " word" * 160))
        right = self.memory("right", "ours", "project", topic_key="retry:limits")
        self.memory("old", "ours", "project", status="superseded", superseded_by="left", superseded_at="2026-09-04")
        self.memory("recalled", "other", "project", status="recalled", recalled_at="2026-09-05")
        self.memory("unrelated", topic_key="retry:validity")
        append_pack(self.root, {"pack_id": "real", "created_at": "2026-09-06", "source_ids": ["left"]})
        event = {"memory_id": "left", "updated_at": "2026-09-07", "signal": "helpful"}
        self.write("logs/memory-feedback.ndjson", "malformed\n" + json.dumps(event) + "\n")
        snapshot = self.command("obsidian", "data")
        summary = snapshot["action_summary"]
        self.assertEqual({"L1": 0, "L2": 0, "L3": 0}, summary["pending_by_tier"])
        self.assertEqual(1, summary["conflicts_count"])
        self.assertEqual("normal", summary["emergency_mode"])
        self.assertEqual(snapshot["counts"]["flagged"], summary["flagged_count"])
        conflict, = snapshot["conflicts"]
        self.assertEqual(("retry:limits", "ours", "project"),
                         (conflict["topic_key"], conflict["project"], conflict["scope"]))
        item, peer = conflict["items"]
        self.assertEqual("left", item["id"])
        self.assertEqual("right", peer["id"])
        self.assertEqual(480, len(item["body_preview"]))
        self.assertTrue(item["body_preview"].endswith("…"))
        self.assertIn("sharedneedle", item["summary"])
        self.assertNotIn("body", item)

        active = {item["id"]: item for item in snapshot["active_memories"]}
        self.assertEqual((1, "2026-09-06", "retry:limits"),
                         tuple(active["left"][key] for key in ("recall_count", "last_recalled_at", "topic_key")))
        self.assertEqual((0, None, None), tuple(active["agents_registry"][key]
                         for key in ("recall_count", "last_recalled_at", "topic_key")))
        timeline = [item for item in snapshot["timeline"] if item["path"].startswith("wiki/")]
        self.assertEqual(
            ["feedback", "recalled", "superseded", "updated", "approved", "created"],
            [item["kind"] for item in timeline[:6]],
        )
        self.assertEqual({"id": "left", "path": left.relative_to(self.root).as_posix(), "title": meta["title"],
                          "project": "ours", "timestamp": "2026-09-07", "kind": "feedback", "detail": "helpful"},
                         timeline[0])
        self.assertEqual("left", timeline[2]["detail"])

        self.command("obsidian", "sync")
        canvas = json.loads(canvas_path.read_text())
        nodes = canvas["nodes"]
        files = self.canvas_files(canvas)
        self.assertEqual({"wiki/nodes/left.md", "wiki/nodes/right.md", "wiki/nodes/old.md"}, set(files.values()))
        self.assertEqual(len(nodes), len({(node["x"], node["y"]) for node in nodes}))
        self.assertTrue(all(node["type"] == "text" and node["width"] > 0 and node["height"] > 0 for node in nodes))
        self.assertEqual({"1", "5"}, {edge["color"] for edge in canvas["edges"]})
        self.assertTrue(all(edge["fromNode"] in files and edge["toNode"] in files for edge in canvas["edges"]))
        self.assertEqual(len(canvas["edges"]), len({edge["id"] for edge in canvas["edges"]}))

        # A second scope in the same project requires both selectors in the console.
        self.memory("global-left", "ours", "global", topic_key="retry:limits")
        self.memory("global-right", "ours", "global", topic_key="retry:limits")
        before = (left.read_bytes(), right.read_bytes())
        response = self.command("conflicts", "resolve", "retry:limits", "--keep", "right",
                                "--project=ours", "--scope=project", "--json")
        self.assertEqual(["left"], response["targets"])
        self.assertTrue(response["path"].startswith("inbox/proposals/"))
        proposal = self.command("obsidian", "inspect", response["path"], "--json")
        self.assertEqual(right.relative_to(self.root).as_posix(), proposal["approval_target"])
        self.assertEqual(before, (left.read_bytes(), right.read_bytes()))
        self.assertEqual(2, self.command("obsidian", "data")["action_summary"]["conflicts_count"])

    def test_timeline_keeps_newest_100_events_even_when_log_is_unordered(self):
        self.install_cli()
        self.memory("memory")
        self.write("logs/memory-feedback.ndjson", "".join(json.dumps(
            {"memory_id": "memory", "updated_at": f"2030-01-01T{minute // 60:02}:{minute % 60:02}:00Z",
             "signal": "misleading"}
        ) + "\n" for minute in (*range(0, 105, 2), *range(1, 105, 2))))
        snapshot = self.command("obsidian", "data")
        timeline = snapshot["timeline"]
        self.assertEqual(100, len(timeline))
        self.assertEqual("2030-01-01T01:44:00Z", timeline[0]["timestamp"])
        self.assertEqual("2030-01-01T00:05:00Z", timeline[-1]["timestamp"])
        self.assertTrue(all(event["kind"] == "feedback" for event in timeline))

    def test_review_snapshot_links_only_eligible_pending_peers(self):
        self.install_cli()
        metadata = {"type": "knowledge_node", "scope": "project", "project": "identity",
                    "status": "proposed", "sensitivity": "local-private", "proposed_by": "codex"}
        title = "IAM federation and workload identity"
        body = "Identity provider federation and workload identity for service accounts."
        for ident, extra in (("left", {}), ("right", {}), ("denied", {"agent_visibility": {"codex": False}}),
                             ("history", {"status": "rejected"}), ("foreign", {"project": "website"})):
            self.write(f"inbox/proposals/{ident}.md", self.m.markdown_with_frontmatter(
                {**metadata, **extra, "id": ident, "title": title}, body))
        self.write("wiki/nodes/private.md", self.m.markdown_with_frontmatter(
            {**metadata, "id": "private", "title": title, "status": "active"}, body))
        snapshot = self.command("obsidian", "data")
        proposals = {entry["id"]: entry for entry in snapshot["proposals"]}
        self.assertEqual(["right"], [peer["id"] for peer in proposals["left"]["similar_pending"]])
        self.assertEqual(["left"], [peer["id"] for peer in proposals["right"]["similar_pending"]])
        self.assertEqual(["private"], [peer["id"] for peer in proposals["left"]["similar"]])
        self.assertEqual([], proposals["foreign"]["similar_pending"])
        self.assertNotIn("history", proposals)

    def test_cli_data_uses_engine_policy_and_reports_reviews_and_lineage(self):
        self.install_cli()
        self.memory("private", sensitivity="local-private", title="本地私有记忆")
        self.memory("public", title="Shared deployment checklist")
        self.memory("legacy", status="superseded", superseded_by="public")
        self.memory("restricted", "ours", "project", sensitivity="project-public",
                    agent_visibility={"codex": False}, updated_at="")
        self.write("sources/web/active.md", self.m.markdown_with_frontmatter(
            {"id": "raw_source", "title": "Raw source", "status": "active"}, "Zone B.",
        ))
        proposal = self.m.propose_write({
            "type": "decision", "title": "Shared deployment checklist", "project": "ours",
            "body": "Shared deployment checklist update.",
            "evidence_refs": ["raw_source", "sources/web/active.md", "memory:public",
                              "session:event", "../outside.md"],
        })
        capture = self.m.write_capture_source("text", {
            "text": "Shared deployment checklist and supporting evidence.", "project": "ours",
        })
        snapshot = self.command("obsidian", "data")
        self.assertIsNotNone(datetime.fromisoformat(snapshot["generated_at"]).tzinfo)
        self.assertFalse(snapshot["vault_status"]["views_synced"])
        self.assertEqual({"private", "public", "restricted", "agents_registry"},
                         {item["id"] for item in snapshot["active_memories"]})
        self.assertEqual(4, snapshot["counts"]["active"])
        self.assertEqual(1, snapshot["counts"]["proposals"])
        self.assertEqual(1, snapshot["counts"]["captures"])
        self.assertGreater(snapshot["counts"]["stale"], 0)
        self.assertEqual(1, snapshot["counts"]["by_sensitivity"]["local-private"])
        self.assertEqual(4, sum(snapshot["counts"]["by_sensitivity"].values()))
        memory = next(item for item in snapshot["active_memories"] if item["id"] == "private")
        self.assertEqual("本地私有记忆", memory["title"])
        self.assertIn("中文经验", memory["summary"])
        self.assertGreater(memory["stale_warning"]["days_since"], 0)
        roster = {agent["id"]: agent for agent in snapshot["agents"]}
        self.assertIn("code review", roster["codex"]["role"])
        self.assertEqual("proposal_only", roster["codex"]["write_mode"])
        self.assertIs(roster["codex"]["cloud_processing"], True)
        self.assertEqual(set(roster), set(snapshot["exposure_by_agent"]))
        for agent in roster:
            exposure = snapshot["exposure_by_agent"][agent]
            self.assertEqual(4, sum(exposure[access + "_count"] for access in ("allow", "reference", "deny")))
            self.assertEqual(4, len(exposure["items"]))
        for agent, expected in (("chatgpt", "deny"), ("codex", "reference"), ("antigravity", "reference")):
            items = {item["id"]: item for item in snapshot["exposure_by_agent"][agent]["items"]}
            self.assertEqual(expected, items["private"]["access"])
            self.assertEqual("allow", items["public"]["access"])
            if agent == "codex":
                self.assertEqual("deny", items["restricted"]["access"])
            self.assertNotIn("summary", items["private"])

        entry, = snapshot["proposals"]
        self.assertEqual({tier: int(entry["tier"] == tier) for tier in ("L1", "L2", "L3")},
                         snapshot["action_summary"]["pending_by_tier"])
        self.assertEqual(proposal["proposal_id"], entry["id"])
        self.assertEqual(proposal["path"], entry["path"])
        self.assertEqual("codex", entry["proposed_by"])
        self.assertIn("Shared deployment checklist update.", entry["summary"])
        self.assertEqual({"id": "public", "path": "wiki/nodes/public.md", "type": "pitfall",
                          "title": "Shared deployment checklist"}, entry["similar"][0])
        self.assertEqual([
            {"title": "Raw source", "path": "sources/web/active.md"},
            {"title": "Shared deployment checklist", "path": "wiki/nodes/public.md"},
            {"title": "session:event", "path": None},
            {"title": "../outside.md", "path": None},
        ], entry["evidence"])
        self.assertEqual(f"wiki/decisions/{entry['proposal_key']}.md", entry["approval_target"])
        node, = snapshot["captures"]
        self.assertEqual(capture["source_id"], node["source_id"])
        self.assertEqual(capture["source_path"], node["source_path"])
        self.assertEqual([capture["source_path"]], [item["path"] for item in node["evidence"]])
        self.assertEqual(capture["node_paths"][0], node["path"])
        self.assertEqual("codex", node["captured_by"])
        self.assertIn("supporting evidence", node["summary"])
        replaced, = snapshot["lineage"]["supersessions"]
        self.assertEqual(("public", "legacy", "superseded"),
                         (replaced["new_id"], replaced["old_id"], replaced["status"]))
        edge, = snapshot["lineage"]["evidence"]
        self.assertEqual(node["id"], edge["node_id"])
        self.assertEqual(capture["source_path"], edge["source_path"])

    def test_cli_console_review_uses_exact_pending_filename_and_safe_reason(self):
        self.install_cli()
        approve = self.m.propose_write({"title": "Approve me", "body": "A reviewed memory."})
        reject = self.m.propose_write({"title": "Reject me", "body": "A rejected memory."})
        canonical, rejected = approve["proposal_id"], reject["proposal_id"]
        for action, extra in (("approve", ("--by", "obsidian_ui")), ("reject", ("--reason=example",))):
            proc = subprocess.run(
                [sys.executable, str(self.root / "bin/agent-memory-cli"), "proposals",
                 action, canonical[:-1], "--exact", *extra], cwd=self.root, capture_output=True, text=True,
            )
            self.assertEqual(1, proc.returncode, proc.stderr)
            self.assertEqual("not_found", json.loads(proc.stdout)["error"])
        result = self.command("proposals", "approve", canonical, "--by", "obsidian_ui", "--exact")
        meta, _ = self.m.split_frontmatter((self.root / result["to"]).read_text(encoding="utf-8"))
        self.assertEqual("obsidian_ui", meta["approved_by"])
        reason = "--reviewer note with spaces and quotes"
        result = self.command("proposals", "reject", rejected, "--exact", f"--reason={reason}")
        self.assertEqual(reason, result["reason"])
        snapshot = self.command("obsidian", "data")
        self.assertFalse(snapshot["proposals"])
        self.assertIn(canonical, {item["id"] for item in snapshot["active_memories"]})
        self.assertNotIn(rejected, {item["id"] for item in snapshot["active_memories"]})

    def test_plugin_javascript_and_interactions(self):
        subprocess.run(["node", "--check", "integrations/obsidian-plugin/main.js"],
                       cwd=foundation.ROOT, check=True)
        result = subprocess.run(["node", "--test", "tests/test_obsidian_plugin.cjs"],
                                cwd=foundation.ROOT, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_cli_vault_configuration_preserves_user_settings_and_is_idempotent(self):
        self.install_cli()
        custom = [{"query": "example", "color": {"a": 0.5, "rgb": 123}}]
        physics = {"centerStrength": 0.4, "repelStrength": 12, "showTags": True}
        graph = self.write(".obsidian/graph.json", json.dumps({**physics, "colorGroups": custom}))
        user_file = {"type": "file", "path": "profile/example.md", "ctime": 101}
        existing = {"type": "file", "path": "obsidian/Dashboard.md", "ctime": 102, "title": "My dashboard"}
        group = {"type": "group", "title": "Agent Memory Hub", "ctime": 100, "items": [existing, user_file]}
        bookmarks = self.write(".obsidian/bookmarks.json", json.dumps({"custom": True, "items": [user_file, group]}))
        plugins = self.write(".obsidian/community-plugins.json", '["existing-plugin", "another-plugin"]')
        initial_graph = graph.read_bytes()
        status = self.command("obsidian", "sync", "--configure-vault")
        self.assertEqual(initial_graph, graph.read_bytes())
        self.assertTrue(status["obsidian_dir_present"])
        self.assertTrue(status["bookmarks_configured"])
        self.assertTrue(status["plugin_installed"])
        self.assertTrue(status["plugin_enabled_in_config"])
        self.assertEqual(status, self.command("obsidian", "status"))
        self.assertEqual(["existing-plugin", "another-plugin", "agent-memory-hub"], json.loads(plugins.read_text()))
        installed = self.root / ".obsidian/plugins/agent-memory-hub"
        source = foundation.ROOT / "integrations/obsidian-plugin"
        self.assertEqual(set(memory_obsidian.PLUGIN_FILES), {path.name for path in installed.iterdir()})
        for name in memory_obsidian.PLUGIN_FILES:
            self.assertEqual((source / name).read_bytes(), (installed / name).read_bytes())
        manifest = json.loads((installed / "manifest.json").read_text())
        self.assertEqual("agent-memory-hub", manifest["id"])
        self.assertEqual("1.5.0", manifest["minAppVersion"])
        self.assertIs(manifest["isDesktopOnly"], True)
        self.assertEqual(1, status["graph_color_groups"])
        configured = json.loads(bookmarks.read_text())
        self.assertTrue(configured["custom"])
        self.assertEqual(user_file, configured["items"][0])
        hub = configured["items"][1]
        self.assertEqual(100, hub["ctime"])
        self.assertEqual([existing, user_file], hub["items"][:2])
        self.assertEqual(1 + len(memory_obsidian.VIEWS), len(hub["items"]))
        self.assertTrue({f"obsidian/{name}" for name in memory_obsidian.VIEWS} <= memory_obsidian.bookmark_paths(hub))
        before = bookmarks.read_bytes()
        plugins_before = plugins.read_bytes()
        self.command("obsidian", "sync", "--configure-vault")
        self.assertEqual(before, bookmarks.read_bytes())
        self.assertEqual(plugins_before, plugins.read_bytes())
        status = self.command("obsidian", "sync", "--configure-vault", "--force-colors")
        result = json.loads(graph.read_text())
        self.assertEqual(6, status["graph_color_groups"])
        self.assertEqual(physics, {key: result[key] for key in physics})
        self.assertEqual([10980346, 6583435, 16096779, 16478597, 3462041, 3718648],
                         [group["color"]["rgb"] for group in result["colorGroups"]])
        self.assertEqual(before, bookmarks.read_bytes())

    def test_plain_sync_repairs_stale_or_partial_plugin_without_enabling_it(self):
        self.install_cli()
        source = self.root / "integrations/obsidian-plugin"
        # A byte comparison catches newline-only differences too.
        (source / "main.js").write_bytes(b"// fixture\r\n")
        config = self.write(".obsidian/community-plugins.json", '["another-plugin"]\n')
        before = config.read_bytes()
        installed = self.root / ".obsidian/plugins/agent-memory-hub"
        installed.mkdir(parents=True)
        for name in memory_obsidian.PLUGIN_FILES:
            (installed / name).write_text("stale\n")
        for missing in (None, "styles.css"):
            with self.subTest(missing=missing):
                if missing:
                    (installed / missing).unlink()
                status = self.command("obsidian", "sync")
                self.assertTrue(status["plugin_installed"])
                self.assertFalse(status["plugin_enabled_in_config"])
                self.assertEqual(before, config.read_bytes())
                for name in memory_obsidian.PLUGIN_FILES:
                    self.assertEqual((source / name).read_bytes(), (installed / name).read_bytes())
        mtimes = {name: (installed / name).stat().st_mtime_ns for name in memory_obsidian.PLUGIN_FILES}
        self.command("obsidian", "sync")
        self.assertEqual(mtimes, {name: (installed / name).stat().st_mtime_ns for name in memory_obsidian.PLUGIN_FILES})

    def test_plain_sync_validates_asset_destinations_before_replacing_any(self):
        self.install_cli()
        installed = self.root / ".obsidian/plugins/agent-memory-hub"
        installed.mkdir(parents=True)
        main = installed / "main.js"
        main.write_bytes(b"stale")
        target = self.root / "unrelated.css"
        target.write_bytes(b"untouched")
        (installed / "styles.css").symlink_to(target)
        proc = subprocess.run(
            [sys.executable, str(self.root / "bin/agent-memory-cli"), "obsidian", "sync"],
            cwd=self.root, capture_output=True, text=True,
        )
        self.assertNotEqual(0, proc.returncode)
        self.assertIn("cannot be a symbolic link: styles.css", proc.stderr)
        self.assertEqual(b"stale", main.read_bytes())
        self.assertEqual(b"untouched", target.read_bytes())
        self.assertFalse((installed / "manifest.json").exists())

    def test_cli_plugin_configuration_defaults_to_array_and_rejects_invalid_config(self):
        self.install_cli()
        self.command("obsidian", "sync", "--configure-vault")
        plugins = self.root / ".obsidian/community-plugins.json"
        self.assertEqual(["agent-memory-hub"], json.loads(plugins.read_text()))
        invalid = '{"existing-plugin":true}'
        plugins.write_text(invalid, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(self.root / "bin/agent-memory-cli"), "obsidian", "sync", "--configure-vault"],
            cwd=self.root, capture_output=True, text=True,
        )
        self.assertNotEqual(0, proc.returncode)
        self.assertIn("must be a JSON array of plugin IDs", proc.stderr)
        self.assertEqual(invalid, plugins.read_text())
        status = self.command("obsidian", "status")
        self.assertTrue(status["plugin_installed"])
        self.assertFalse(status["plugin_enabled_in_config"])

    def test_capture_propose_and_supersede_keep_markers_and_link_both_ways(self):
        self.install_cli()
        self.write("projects/ours/overview.md", "# Project overview")
        old = self.memory("current", "ours", "project")
        capture = self.m.write_capture_source("text", {"text": "Review evidence.", "project": "ours"})
        node_path = self.root / capture["node_paths"][0]
        node_meta, node = self.m.split_frontmatter(node_path.read_text())
        self.assertEqual(capture["source_id"], node_meta["source_id"])
        self.assertIn(f'- Source: `{capture["source_id"]}`', node)
        self.assertIn(f'[[{capture["source_path"][:-3]}|{capture["source_id"]}]]', node)
        self.assertIn("- Project: [[projects/ours/overview|ours]]", node)

        proposal = self.m.propose_write({
            "title": "Updated review", "project": "ours", "type": "knowledge_node", "body": "Keep the new review decision.",
        })
        proposal_path = self.root / proposal["path"]
        meta, body = self.m.split_frontmatter(proposal_path.read_text())
        self.assertIn("## Provenance\n- Proposed by `codex` from a session task.", body)
        self.assertIn("- Project: [[projects/ours/overview|ours]]", body.split("## Review")[0])
        meta["change_plan"] = json.dumps({
            "operation": "supersede",
            "targets": {"current": {"path": "wiki/nodes/current.md", "hash": digest(old.read_text())}},
        })
        proposal_path.write_text(self.m.markdown_with_frontmatter(meta, body))
        before = self.command("obsidian", "sync")
        self.assertEqual(1, before["pending_proposals_count"])

        result = self.command("proposals", "approve", proposal["proposal_id"])
        new_meta, new_body = self.m.split_frontmatter((self.root / result["to"]).read_text())
        old_meta, old_body = self.m.split_frontmatter(old.read_text())
        self.assertEqual(["current"], new_meta["supersedes"])
        self.assertEqual(proposal["proposal_id"], old_meta["superseded_by"])
        self.assertEqual("superseded", old_meta["status"])
        self.assertIn(body.rstrip(), new_body)
        self.assertIn("## Lineage\n- Supersede: [[wiki/nodes/current|current]]", new_body)
        backlink = self.m.obsidian_wikilink(result["to"], proposal["proposal_id"])
        self.assertIn(f"- Superseded by: {backlink}", old_body)
        revised = self.m.obsidian_wikilink(result["to"], "Updated review")
        graph = (self.root / "obsidian/Lineage-Graph.md").read_text()
        self.assertIn("— 覆盖演化 → " + revised, graph)
        self.assertNotIn(proposal["proposal_id"], (self.root / "obsidian/Dashboard.md").read_text())
        self.assertFalse((self.root / ".obsidian").exists())

    def test_approval_stays_committed_if_view_refresh_fails(self):
        (self.root / "obsidian").mkdir()
        proposed = self.m.propose_write({"title": "A memory", "body": "Preserve this memory."})
        path = self.root / proposed["path"]
        meta, body = self.m.split_frontmatter(path.read_text())
        target = self.root / "wiki/decisions"
        err = io.StringIO()
        with mock.patch.object(memory_obsidian, "sync_views", side_effect=OSError), contextlib.redirect_stderr(err):
            result = memory_changes.approve(self.root, self.m, path, meta, body, target, "test")
        self.assertIn("view refresh failed after approval", err.getvalue())
        self.assertFalse(path.exists())
        self.assertTrue((self.root / result["to"]).is_file())
        journal = self.root / f"inbox/transactions/{proposed['proposal_id']}.json"
        self.assertEqual("committed", json.loads(journal.read_text())["state"])

    def test_lineage_reuses_existing_section_without_duplicating_target(self):
        body = "## Lineage\n- [[wiki/nodes/old.md|Original]]\n\n## Review\nKeep this note.\n"
        entries = [
            ("Merge", "wiki/nodes/old.md", "[[wiki/nodes/old|old]]"),
            ("Merge", "wiki/nodes/extra.md", "[[wiki/nodes/extra|extra]]"),
        ]
        self.assertEqual(
            body.replace("\n\n## Review", "\n- Merge: [[wiki/nodes/extra|extra]]\n\n## Review"),
            memory_changes.append_lineage(body, entries),
        )


if __name__ == "__main__":
    unittest.main()
