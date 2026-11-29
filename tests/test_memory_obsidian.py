import contextlib
from datetime import datetime
import io
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import unittest
from unittest import mock

import test_memory_foundation as foundation

sys.path.insert(0, str(foundation.ROOT / "scripts"))
import memory_changes
import memory_obsidian
from memory_episodes import digest


class ObsidianTests(unittest.TestCase):
    memory = foundation.FoundationTests.memory

    def setUp(self):
        foundation.FoundationTests.setUp(self)
        self.m.SOURCE_INDEX_PATH = self.root / "indexes/source-index.json"
        self.m.load_policy = lambda: self.m.yaml_like_load(
            (self.root / "policies/agent-permissions.yaml").read_text(encoding="utf-8")
        )
        repo = foundation.ROOT
        for name in (".gitignore", "policies/agent-permissions.yaml", "agents/registry.md"):
            self.write(name, (repo / name).read_text(encoding="utf-8"))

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
        )
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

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
        current = self.memory("current", "ours", "project", title="Review process")
        self.memory("hidden", "ours", "project", sensitivity="confidential", title="Review process")
        self.memory("elsewhere", "other", "project", title="Review process")
        proposal = self.m.propose_write({
            "title": "Review process", "project": "ours", "body": "Review process update.",
        })
        self.write("sources/web/src_example.md", self.m.markdown_with_frontmatter(
            {"id": "src_example", "status": "proposed", "type": "source"}, "Original evidence",
        ))
        self.write("inbox/needs-review/node_example.md", self.m.markdown_with_frontmatter(
            {"id": "node_example", "title": "Review process evidence", "status": "proposed",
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
        ignored = self.run_git("check-ignore", "obsidian/Dashboard.md", ".obsidian/graph.json", ".trash/removed.md")
        self.assertEqual(3, len(ignored.splitlines()))
        dashboard = (directory / "Dashboard.md").read_text()
        self.assertIn("Repo edits, tests, code review, local automation", dashboard)
        self.assertIn("| public | 2 |", dashboard)
        self.assertIn("| confidential | 1 |", dashboard)
        ident = proposal["proposal_id"]
        self.assertIn(f"[[inbox/proposals/{ident}|Review process]]", dashboard)
        self.assertIn(f"proposals approve {ident}", dashboard)
        self.assertIn(f'proposals reject {ident} --reason "..."', dashboard)
        self.assertIn("[[inbox/needs-review/node_example|Review process evidence]]", dashboard)
        matches = [line for line in dashboard.splitlines() if "Similar active memories:" in line]
        self.assertEqual(2, len(matches))
        self.assertTrue(all("[[wiki/nodes/current|current]]" in line for line in matches))
        self.assertTrue(all("hidden" not in line and "elsewhere" not in line for line in matches))
        self.assertIn("[[wiki/nodes/current|current]] — ", dashboard.split("## Stale Memory Hygiene Alerts")[1])
        graph = (directory / "Lineage-Graph.md").read_text()
        self.assertIn("[[projects/ours/overview|ours]]", graph)
        self.assertIn("[[wiki/nodes/current|current]] -> [[wiki/nodes/legacy|legacy]]", graph)
        self.assertIn("[[inbox/needs-review/node_example|node_example]] -> [[sources/web/src_example|src_example]]", graph)
        for file, state, label, last_column in (
            ("Active-Memories.base", "active", "Active Canonical Memories", "note.updated_at"),
            ("Review-Inbox.base", "proposed", "Pending Review Queue", "note.created_at"),
        ):
            content = (directory / file).read_text()
            self.assertIn(f"'status == \"{state}\"'", content)
            self.assertIn("- not:\n        - 'file.inFolder(\"obsidian\")'", content)
            self.assertIn(f'type: table\n    name: "{label}"', content)
            self.assertIn(f"{last_column}]", content)
        self.assertEqual(before, {path: path.read_bytes() for path in (old, current)})

    def test_cli_data_uses_engine_policy_and_reports_reviews_and_lineage(self):
        self.install_cli()
        self.memory("private", sensitivity="local-private", title="本地私有记忆")
        self.memory("public", title="Shared review process")
        self.memory("legacy", status="superseded", superseded_by="public")
        self.memory("restricted", "ours", "project", sensitivity="project-public",
                    agent_visibility={"codex": False}, updated_at="")
        self.write("sources/web/active.md", self.m.markdown_with_frontmatter(
            {"id": "raw_source", "title": "Raw source", "status": "active"}, "Zone B.",
        ))
        proposal = self.m.propose_write({
            "type": "decision", "title": "Shared review process", "project": "ours",
            "body": "Shared review process update.",
        })
        capture = self.m.write_capture_source("text", {
            "text": "Shared review process and supporting evidence.", "project": "ours",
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
        self.assertEqual(proposal["proposal_id"], entry["id"])
        self.assertEqual(proposal["path"], entry["path"])
        self.assertEqual("codex", entry["proposed_by"])
        self.assertIn("Shared review process update.", entry["summary"])
        self.assertEqual({"id": "public", "path": "wiki/nodes/public.md", "type": "pitfall"}, entry["similar"][0])
        self.assertEqual(f"wiki/decisions/{entry['proposal_key']}.md", entry["approval_target"])
        node, = snapshot["captures"]
        self.assertEqual(capture["source_id"], node["source_id"])
        self.assertEqual(capture["source_path"], node["source_path"])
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
        self.assertEqual(5, len(hub["items"]))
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
        self.assertIn(f"{backlink} -> [[wiki/nodes/current|current]]", (self.root / "obsidian/Lineage-Graph.md").read_text())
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
