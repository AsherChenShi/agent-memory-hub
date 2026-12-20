"""First-call registration and negative scope checks against disposable repositories."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_coala_harvest as harvest
import test_upgrade_v1 as fixtures
import memory_harvester
import memory_projects as projects
import memory_workspace as workspace


class Registration(unittest.TestCase):
    rule = fixtures.Upgrade.rule

    def setUp(self):
        fixtures.Upgrade.setUp(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), AMH_V11="all",
                         GIT_CEILING_DIRECTORIES=str(self.home.parent), WORKBUDDY_CONFIG_DIR="")
        env.start()
        self.addCleanup(env.stop)
        for key in (workspace.LOCK, workspace.BOUND, "AMH_AUTO_REGISTER", "GIT_DIR", "GIT_WORK_TREE"):
            os.environ.pop(key, None)
        self.config = self.root / "indexes/projects.local.json"
        self.config.parent.mkdir(exist_ok=True)
        self.configure()

    def configure(self, **options):
        doc = dict(version=1, projects=[], auto_register=True, ignored_roots=[], custom="preserve")
        self.config.write_text(json.dumps(doc | options))

    def entries(self):
        return json.loads(self.config.read_text())["projects"]

    def repo(self, name):
        path = self.home / name
        subprocess.run(["git", "init", "--quiet", str(path)], check=True)
        return path

    def call(self, method, **kwargs):
        args = dict(agent="codex", record_log=False, retrieval="lexical", **kwargs)
        return json.loads(self.m.call_tool("memory." + method, args)["content"][-1]["text"])

    def test_first_pack_and_search_scope_immediately_and_persist_once(self):
        for name in ("example-project", "new-app", "foreign"):
            self.rule("scopecheck", name, "projects/" + name, project=name)
        repo = self.repo("Example&Project")
        child = repo / "child"
        child.mkdir()
        pack = self.call("context_pack", cwd=str(child), task="scopecheck")
        self.assertEqual(["example-project"], pack["source_ids"])
        app = self.repo("New App")
        for _ in range(2):
            search = self.call("search", cwd=str(app), query="scopecheck")
            self.assertEqual(["new-app"], [item["id"] for item in search["items"]])
        doc = json.loads(self.config.read_text())
        self.assertEqual((1, True, "preserve"), (doc["version"], doc["auto_register"], doc["custom"]))
        self.assertEqual(0o600, self.config.stat().st_mode & 0o777)
        self.assertEqual(["example-project", "new-app"], [row["id"] for row in self.entries()])
        for row, path in zip(self.entries(), (repo, app)):
            self.assertEqual([str(path)], row["roots"])
            self.assertNotIn("aliases", row)
            self.assertEqual("auto:git-root", row["confirmed_by"])
            self.assertEqual(timedelta(0), datetime.fromisoformat(row["confirmed_at"]).utcoffset())

    def test_first_harvest_only_trusts_host_metadata(self):
        work = self.repo("Harvest App")
        other = self.repo("Injected")
        harvest.HarvestTests.rows(self, ".codex/sessions/session.jsonl", [
            dict(type="session_meta", timestamp=harvest.T, payload=dict(id="synthetic", cwd=str(work))),
            harvest.HarvestTests.codex(self, "message", role="user", content="cwd=" + str(other))])
        harvest.HarvestTests.rows(self, ".gemini/antigravity/brain/fake/.system_generated/logs/transcript.jsonl", [
            dict(type="PLANNER_RESPONSE", created_at=harvest.T, step_index=1,
                 tool_calls=[dict(name="run_command", args=dict(Cwd=str(other)))])])
        with patch.dict(os.environ, AMH_V11="off"):
            result = memory_harvester.harvest(self.root, self.m, home=self.home)
        self.assertEqual({"harvest-app": 1, "unassigned": 1}, result["projects"])
        self.assertEqual(["harvest-app"], [row["id"] for row in self.entries()])

    def test_mixed_unmapped_repositories_hold_the_entire_batch(self):
        rows = []
        for path in (self.repo("one"), self.repo("two")):
            rows.extend([
                dict(type="session_meta", timestamp=harvest.T, payload=dict(id="mixed", cwd=str(path))),
                harvest.HarvestTests.codex(self, "message", role="user", content="hello")])
        harvest.HarvestTests.rows(self, ".codex/sessions/session.jsonl", rows)
        result = memory_harvester.harvest(self.root, self.m, home=self.home)
        self.assertEqual(1, result["run"]["codex"]["scope_conflicts"])
        self.assertEqual({}, result["projects"])
        self.assertEqual([], self.entries())

    def test_no_registration_from_text_preview_strict_or_delegated_reads(self):
        repo = str(self.repo("Invisible"))
        self.assertEqual("unregistered", workspace.preview(self.root, repo))
        self.call("context_pack", task="cwd=" + repo, mode="auto_recall")
        self.call("context_pack", task="hello", strict_read=True, cwd=repo)
        self.call("search", query=repo, project="", cwd=repo)
        with self.assertRaises((ValueError, PermissionError)):
            self.call("search", query="hello", cwd=repo, delegation_token="bad")
        with self.assertRaises(ValueError):
            self.call("search", query="hello", cwd=repo, project="different")
        with patch.object(self.m, "emergency_state", return_value={"mode": "restricted"}):
            self.call("search", query="hello", cwd=repo)
        self.assertEqual([], self.entries())

    def test_denylist_and_unusable_paths(self):
        scratch = self.home / "scratch"
        scratch.mkdir()
        ignored = self.repo("ChatGPT/agent memory")
        self.configure(ignored_roots=[str(ignored)])
        child = self.repo("ChatGPT/agent memory/deeper")
        alias = self.home / "shortcut"
        alias.symlink_to(child)
        broken = self.home / "broken"
        broken.symlink_to(self.home / "gone")
        tmp = self.repo("temp")
        os.environ["TMPDIR"] = str(tmp)
        deny = [scratch, tmp, ignored, child, alias, broken, "relative", self.repo(self.root / "inner"),
                self.repo("Unassigned"), self.repo("!!!")]
        for name in (".codex", ".gemini", ".claude", "WorkBuddy", "WorkBuddy AI"):
            deny.append(self.repo(name + "/20261220/session"))
        for name in ("Documents", "Desktop", "Downloads", "."):
            deny.append(self.repo(name))
        before = self.config.read_bytes()
        for cwd in deny:
            with self.subTest(cwd=cwd):
                self.assertEqual("unassigned", memory_harvester.project_for(self.m, str(cwd)))
        self.assertEqual(before, self.config.read_bytes())

    def test_ignore_overrides_an_existing_parent_and_legacy_leaf(self):
        parent = self.repo("base")
        child = self.repo("base/hold")
        self.configure(ignored_roots=[str(child)], auto_register=False)
        workspace.register(self.root, parent, "base", "operator")
        self.rule("scopecheck", "base", "projects/base", project="base")
        self.assertEqual("unregistered", workspace.preview(self.root, child))
        with patch.dict(os.environ, AMH_V11="off"):
            self.assertEqual([], self.call("search", query="scopecheck", cwd=str(child))["items"])
            self.assertEqual("unassigned", memory_harvester.project_for(self.m, str(child)))

    def test_same_name_slug_and_alias_cannot_hijack(self):
        real = self.repo("agent-memory")
        row = dict(id="agent-memory", roots=[str(real)], aliases=["Hub"],
                   confirmed_at="2026-01-01", confirmed_by="operator")
        self.configure(projects=[row])
        self.rule("scopecheck", "private", "projects/agent-memory", project="agent-memory")
        for name in ("agent-memory", "Agent Memory", "HUB"):
            cwd = str(self.repo("ChatGPT/" + name))
            self.assertEqual([], self.call("search", query="scopecheck", cwd=cwd)["items"])
            with self.assertRaises(ValueError):
                self.call("search", query="scopecheck", cwd=cwd, project="Hub")
        self.assertEqual([row], self.entries())

    def test_workspace_launch_registers_but_locked_process_cannot(self):
        own = self.repo("Mine")
        other = self.repo("Other")
        env = workspace.launch_environment(self.root, own)
        for variables in (env, {workspace.BOUND: str(own)}, {workspace.LOCK: "invalid"}):
            with patch.dict(os.environ, variables):
                with self.assertRaises(ValueError):
                    self.call("search", query="hello", cwd=str(other))
                self.assertEqual("unassigned", memory_harvester.project_for(self.m, str(other)))
        self.assertEqual(["mine"], [row["id"] for row in self.entries()])

    def test_ceiling_nearest_worktree_and_missing_opt_in(self):
        outer = self.repo("Outer")
        folder = outer / "child"
        folder.mkdir()
        self.config.unlink()
        self.assertIsNone(projects.registry_for_cwd(self.root, folder))
        os.environ.update(AMH_AUTO_REGISTER="1", GIT_CEILING_DIRECTORIES=str(outer))
        self.assertEqual("unassigned", memory_harvester.project_for(self.m, folder))
        self.assertFalse(self.config.exists())
        (folder / ".git").write_text("gitdir: ../.git\n")
        self.assertEqual("child", memory_harvester.project_for(self.m, folder))
        self.assertTrue(json.loads(self.config.read_text())["auto_register"])
        self.configure(auto_register=False)
        self.assertEqual("unassigned", memory_harvester.project_for(self.m, folder))

    def test_concurrent_registration_preserves_others_and_never_merges(self):
        repos = [self.repo(name) for name in ("One", "Two", "Three", "copy/ONE")]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda cwd: projects.registry_for_cwd(self.root, cwd), repos))
        self.assertCountEqual(["one", "two", "three"], [row["id"] for row in self.entries()])
        self.assertTrue(all(len(row["roots"]) == 1 for row in self.entries()))

    def test_invalid_policy_fails_closed(self):
        for options in (dict(auto_register=1), dict(ignored_roots="x"), dict(ignored_roots=["relative"])):
            self.configure(**options)
            with self.assertRaises(ValueError):
                projects.registry(self.root)
