from contextlib import closing
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import test_memory_foundation as foundation


GUARDRAILS = "multi-agent-guardrails"
PITFALLS = "cross-platform-coding-pitfalls"
GUARDRAIL = "read-only-preflight.md"
PITFALL = "yaml-wikilinks.md"


class MemoryPackTests(unittest.TestCase):
    def setUp(self):
        foundation.FoundationTests.setUp(self)
        repo = foundation.ROOT
        for directory in ("bin", "scripts", "packs", "docs/startup"):
            shutil.copytree(repo / directory, self.root / directory, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
        for name in (".gitignore", "agents/registry.md", "policies/agent-permissions.yaml",
                     "profile/preferences.md"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(repo / name, path)
        shutil.copytree(repo / "exports", self.root / "exports")

    def cli(self, *args, code=0, json_output=True):
        command = [sys.executable, "-B", str(self.root / "bin/agent-memory-cli"), *args]
        if json_output:
            command.append("--json")
        result = subprocess.run(command, cwd=self.root, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout) if json_output else result.stdout

    def target(self, pack_id):
        return self.root / "wiki" / "packs" / pack_id

    def indexed_paths(self):
        with closing(self.m.connect_db()) as conn:
            tables = ("files", "memories", "memory_fts")
            return {table: {row["path"] for row in conn.execute(f"SELECT path FROM {table}")}
                    for table in tables}

    def template_id(self, pack_id, name):
        path = self.root / "packs" / pack_id / name
        return self.m.split_frontmatter(path.read_text(encoding="utf-8"))[0]["id"]

    def assert_recalled(self, pack_id, name, query):
        ident = self.template_id(pack_id, name)
        expected_path = (self.target(pack_id) / name).relative_to(self.root).as_posix()
        results = self.m.search_memories({"query": query})["items"]
        self.assertIn(expected_path, {item["path"] for item in results if item["id"] == ident})
        pack = self.m.context_pack({"task": query, "budget_tokens": 12000})
        self.assertIn(ident, pack["source_ids"])

    def test_uninstalled_templates_and_aliases_are_never_recalled(self):
        source = self.root / "packs" / GUARDRAILS / GUARDRAIL
        relative = source.relative_to(self.root).as_posix()
        ident = self.template_id(GUARDRAILS, GUARDRAIL)
        alias = self.root / "template-alias.md"
        alias.symlink_to(source)
        with closing(self.m.connect_db()) as conn:
            self.m.init_db(conn)
            self.assertTrue(self.m.index_file(conn, source))  # Simulate a legacy index row.
            conn.commit()

        for path in (relative, str(source), "wiki/../" + relative, alias.name, "packs"):
            with self.subTest(path=path):
                self.assertEqual("deny", self.m.get_memory({"path": path})["access"])
        self.assertEqual([], self.m.search_memories({"query": "destructive preflight"})["items"])
        pack = self.m.context_pack({"task": "destructive preflight", "budget_tokens": 12000})
        self.assertNotIn(ident, pack["source_ids"])
        with self.assertRaises(KeyError):
            self.m.get_memory({"id": ident})
        for paths in self.indexed_paths().values():
            self.assertTrue(all(not path.startswith("packs/") and path != alias.name for path in paths))

    def test_list_and_install_refresh_recall_and_obsidian(self):
        entries = {pack["id"]: pack for pack in self.cli("packs", "list")["packs"]}
        self.assertEqual(set(entries), {GUARDRAILS, PITFALLS})
        for ident, entry in entries.items():
            self.assertEqual("1.0.0", entry["version"])
            self.assertTrue(entry["title"] and entry["description"])
            self.assertEqual(6, entry["item_count"])
            self.assertEqual(f"wiki/packs/{ident}", entry["target_dir"])
            self.assertFalse(entry["installed"])
            self.assertIsNone(entry["installed_version"])
        self.assertFalse(self.m.DB_PATH.exists())
        self.assertIn(GUARDRAILS, self.cli("packs", "list", json_output=False))

        (self.root / "obsidian").mkdir()
        result = self.cli("packs", "install", GUARDRAILS)
        self.assertEqual(6, result["packs"][0]["written"])
        self.assertTrue(result["obsidian"]["views_synced"])
        path = self.target(GUARDRAILS) / GUARDRAIL
        for paths in self.indexed_paths().values():
            self.assertIn(path.relative_to(self.root).as_posix(), paths)
        self.assert_recalled(GUARDRAILS, GUARDRAIL, "destructive preflight")
        active = self.cli("obsidian", "data", json_output=False)
        note = next(item for item in json.loads(active)["active_memories"] if item["path"].endswith(GUARDRAIL))
        self.assertEqual(GUARDRAILS, note["pack_id"])

        before = (path.stat().st_ino, path.stat().st_mtime_ns)
        result = self.cli("packs", "install", "all")
        self.assertEqual({GUARDRAILS: 0, PITFALLS: 6},
                         {item["id"]: item["written"] for item in result["packs"]})
        self.assertEqual(before, (path.stat().st_ino, path.stat().st_mtime_ns))
        self.assert_recalled(PITFALLS, PITFALL, "yaml wikilinks")
        self.assertTrue(all(item["status"] == "unchanged"
                            for item in self.cli("packs", "install", "--all")["packs"]))
        for item in self.cli("packs", "list")["packs"]:
            self.assertTrue(item["installed"])
            self.assertEqual("1.0.0", item["installed_version"])
            for file in self.target(item["id"]).glob("*.md"):
                meta, _ = self.m.split_frontmatter(file.read_text(encoding="utf-8"))
                self.assertEqual(item["id"], meta["pack_id"])
                self.assertEqual("1.0.0", meta["pack_version"])
                self.assertEqual("global", meta["scope"])
                self.assertEqual("project-public", meta["sensitivity"])
                self.assertEqual("active", meta["status"])
                self.assertEqual("accepted_decision", meta["authority_level"])
                self.assertEqual("trusted_source", meta["source_trust"])
                if item["id"] == PITFALLS:
                    self.assertEqual("pitfall", meta["type"])

    def test_local_edits_are_protected_and_force_is_explicit(self):
        target = self.target(PITFALLS)
        self.cli("packs", "install", PITFALLS)
        path = target / PITFALL
        bundled = path.read_bytes()
        modified = bundled + b"\nLocal follow-up.\n"
        path.write_bytes(modified)
        for verb in ("install", "remove"):
            reply = self.cli("packs", verb, PITFALLS, code=1)
            self.assertIn("--force", reply["error"])
            self.assertEqual(modified, path.read_bytes())
            self.assertEqual(6, len(list(target.glob("*.md"))))
        self.cli("packs", "install", PITFALLS, "--force")
        self.assertEqual(bundled, path.read_bytes())

        local = target / "local.md"
        local.write_text("---\nid: unrelated\nsensitivity: public\n---\nLocal note\n", encoding="utf-8")
        path.write_bytes(bundled.replace(b"pack_id:", b"former_pack_id:"))
        reply = self.cli("packs", "remove", PITFALLS, code=1)
        self.assertIn("local.md", reply["error"])
        self.assertTrue(local.exists())
        local.unlink()
        self.assertIn(PITFALL, self.cli("packs", "remove", PITFALLS, code=1)["error"])
        self.assertEqual("removed", self.cli("packs", "remove", PITFALLS, "--force")["packs"][0]["status"])
        self.assertFalse(target.exists())
        self.assertTrue(all(not any(path.startswith(f"wiki/packs/{PITFALLS}/") for path in paths)
                            for paths in self.indexed_paths().values()))

    def test_remove_clean_pack_purges_recall_and_refreshes_views(self):
        (self.root / "obsidian").mkdir()
        self.cli("packs", "install", "--all")
        removed = self.cli("packs", "remove", GUARDRAILS)
        self.assertEqual(6, removed["index"]["removed"])
        self.assertTrue(removed["obsidian"]["views_synced"])
        self.assertFalse(self.target(GUARDRAILS).exists())
        self.assertTrue(self.target(PITFALLS).exists())
        for paths in self.indexed_paths().values():
            self.assertFalse(any(path.startswith(f"wiki/packs/{GUARDRAILS}/") for path in paths))
        self.assertEqual([], self.m.search_memories({"query": "destructive preflight"})["items"])
        with self.assertRaises(KeyError):
            self.m.get_memory({"id": self.template_id(GUARDRAILS, GUARDRAIL)})
        self.assertEqual("not_installed", self.cli("packs", "remove", GUARDRAILS)["packs"][0]["status"])

    def test_install_all_preflights_all_packs_and_refuses_symlink_targets(self):
        source = self.root / "packs" / GUARDRAILS / GUARDRAIL
        original = source.read_text(encoding="utf-8")
        sensitive_url = "https://example.com/?to" + "ken=" + "synthetic-fixture"
        source.write_text(original + "\n" + sensitive_url, encoding="utf-8")
        reply = self.cli("packs", "install", "all", code=1)
        self.assertIn("Invalid pack template", reply["error"])
        self.assertFalse(self.target(PITFALLS).exists())
        self.assertFalse(self.target(GUARDRAILS).exists())
        source.write_text(original, encoding="utf-8")

        outside = self.root / "untouched"
        outside.mkdir()
        (outside / GUARDRAIL).write_text("local contents", encoding="utf-8")
        target = self.target(GUARDRAILS)
        target.parent.mkdir(parents=True)
        target.symlink_to(outside, target_is_directory=True)
        for verb in ("install", "remove"):
            self.assertIn("symlink", self.cli("packs", verb, GUARDRAILS, "--force", code=1)["error"])
        self.assertIn("Unknown starter pack", self.cli("packs", "remove", "../untouched", "--force", code=1)["error"])
        self.assertEqual("local contents", (outside / GUARDRAIL).read_text(encoding="utf-8"))

    def test_obsidian_refresh_failure_keeps_successful_install(self):
        (self.root / "obsidian").mkdir()
        (self.root / "obsidian" / "Dashboard.md").symlink_to("missing.md")
        result = self.cli("packs", "install", GUARDRAILS)
        self.assertTrue(result["ok"])
        self.assertIn("symbolic link", result["obsidian_warning"])
        self.assert_recalled(GUARDRAILS, GUARDRAIL, "destructive preflight")

    def test_init_preview_and_apply_install_packs_end_to_end(self):
        with tempfile.TemporaryDirectory() as client_home:
            common = ["--home", client_home, "--agents", "codex", "--no-obsidian"]
            preview = self.cli("init", "--with-packs", f"{GUARDRAILS},{PITFALLS}", *common)
            self.assertFalse(preview["applied"])
            planned = next(action for action in preview["actions"] if action["action"] == "packs_install")
            self.assertEqual([GUARDRAILS, PITFALLS], planned["packs"])
            self.assertFalse(self.target(GUARDRAILS).exists())
            self.assertFalse(self.m.DB_PATH.exists())

            result = self.cli("init", "--yes", "--with-packs", "all", *common)
            self.assertTrue(result["applied"])
            installed = next(action for action in result["actions"] if action["action"] == "packs_install")
            self.assertEqual({6}, {entry["written"] for entry in installed["result"]["packs"]})
            self.assertTrue((Path(client_home) / ".codex" / "AGENTS.md").is_file())
            self.assert_recalled(GUARDRAILS, GUARDRAIL, "destructive preflight")
            self.assert_recalled(PITFALLS, PITFALL, "yaml wikilinks")
            alias_result = self.cli("init", "--install-packs", *common)
            self.assertFalse(alias_result["applied"])
            self.assertEqual(2, len(next(action["packs"] for action in alias_result["actions"]
                                         if action["action"] == "packs_install")))


if __name__ == "__main__":
    unittest.main()
