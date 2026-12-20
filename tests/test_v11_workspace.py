"""Host process isolation with synthetic projects, private temporary HOME and real stdio."""
import json
import os
from pathlib import Path
from select import select
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_memory_foundation import ROOT
sys.path.insert(0, str(ROOT / "scripts"))
import hashlib
import shutil
import memory_projects
import memory_workspace as ws


def tree_digest(root):
    return {path.relative_to(root): hashlib.sha256(path.read_bytes()).digest()
            for path in root.rglob("*") if path.is_file()}


def workspace_fixture(base):
    from evaluate_live_scenarios import load_mcp
    root = base / "vault"
    for folder in ("bin", "scripts", "policies"):
        shutil.copytree(ROOT / folder, root / folder, ignore=shutil.ignore_patterns("__pycache__"))
    engine = load_mcp(root)
    (base / "unmapped").mkdir()
    for name in ("alpha", "beta"):
        (base / name / "sub").mkdir(parents=True)
        ws.register(root, base / name, name, "fixture")
        folder = root / "projects" / name
        folder.mkdir(parents=True)
        fields = dict(id="sample-" + name, project=name, title="潮汐水位", scope="project",
                      type="project_rule", status="active", sensitivity="project-public")
        (folder / "rules.md").write_text(engine.markdown_with_frontmatter(fields, "潮汐水位"))
    engine.refresh_index()
    return root


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = workspace_fixture(self.base)
        self.config = self.root / "indexes/projects.local.json"
        self.doc = json.loads(self.config.read_bytes())
        self.a, self.b = self.base / "alpha", self.base / "beta"
        self.cli = [sys.executable, "-IB", str(self.root / "scripts/memory_workspace.py")]
        env = patch.dict(os.environ, clear=True, AMH_V11="all", HOME=str(self.base), TMPDIR=str(self.base),
                         PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1", LANG="en_US.UTF-8")
        env.start()
        self.addCleanup(env.stop)

    def save(self):
        self.config.write_text(json.dumps(self.doc))

    def command(self, *args):
        return subprocess.run(self.cli + list(args), input="", capture_output=True, text=True, timeout=15)

    def test_preview_status_only_and_read_only(self):
        before = tree_digest(self.root)
        proc = self.command("preview", self.a / "sub", self.b, self.base / "unmapped", "--project", "alpha")
        self.assertEqual(0, proc.returncode)
        self.assertEqual("", proc.stderr)
        self.assertEqual({"statuses": ["confirmed", "conflict", "unregistered"]}, json.loads(proc.stdout))
        self.assertEqual(before, tree_digest(self.root))

    def test_unregistered_and_pending_confirmation_cannot_serve(self):
        self.config.unlink()
        for value in (None, "", " ", True, 1):
            if value is not None:
                self.doc["projects"][1]["confirmed_by"] = value
                self.save()
            expected = "unregistered" if value is None else "unconfirmed"
            self.assertEqual(expected, ws.preview(self.root, self.b))
            with self.assertRaises(ws.Refused):
                ws.launch_environment(self.root, self.b)
        proc = self.command("serve", self.b)
        self.assertEqual((2, "", "unconfirmed\n"), (proc.returncode, proc.stdout, proc.stderr))

    def test_bad_registry_never_reports_directory_or_project(self):
        for raw in ("invalid", "null", '{"version":1,"projects":[{}]}'):
            self.config.write_text(raw)
            self.assertEqual("conflict", ws.preview(self.root, self.a))
        self.doc["projects"][1]["roots"] = [str(self.a)]
        self.save()
        self.assertEqual("conflict", ws.preview(self.root, self.a))
        self.config.unlink()
        self.config.symlink_to(self.base / "missing")
        self.assertEqual("conflict", ws.preview(self.root, self.a))
        proc = self.command("serve", self.a, self.b)
        self.assertEqual((2, "", "invalid workspace arguments\n"), (proc.returncode, proc.stdout, proc.stderr))

    def test_alias_must_match_deepest_registered_root(self):
        self.doc["projects"][1].update(aliases=["other"], roots=[str(self.a / "sub")])
        self.save()
        self.assertEqual("confirmed", ws.preview(self.root, self.a / "sub", "OTHER"))
        self.assertEqual("conflict", ws.preview(self.root, self.a / "sub", "alpha"))
        with self.assertRaises(ws.Refused):
            ws.launch_environment(self.root, self.a, "other")
        env = ws.launch_environment(self.root, self.a / "sub", "OTHER")
        with patch.dict(os.environ, env):
            self.assertEqual("beta", memory_projects.normalize(self.root, {})["project"])

    def test_no_implicit_rebinding_or_silent_feature_fallback(self):
        for key, value in [(ws.LOCK, "malformed"), (ws.BOUND, str(self.b)), ("AMH_V11", "off"),
                           ("AMH_V11", "scope")]:
            with patch.dict(os.environ, {key: value}), self.assertRaises(ws.Refused):
                ws.launch_environment(self.root, self.a)
        for path in ("", ".", self.base, self.a / "gone"):
            with self.assertRaises(ws.Refused):
                ws.launch_environment(self.root, path)

    def test_same_project_distinct_registered_roots_are_not_interchangeable(self):
        alt = self.base / "unmapped"
        self.doc["projects"][0]["roots"].append(str(alt))
        self.save()
        with patch.dict(os.environ, ws.launch_environment(self.root, self.a)):
            self.assertEqual("alpha", memory_projects.normalize(self.root, {"cwd": str(self.a / "sub")})["project"])
            with self.assertRaises(ValueError):
                memory_projects.normalize(self.root, {"cwd": str(alt), "project": "alpha"})

    def test_registry_removal_or_drift_refuses_previously_bound_reads(self):
        env = ws.launch_environment(self.root, self.a)
        with patch.dict(os.environ, env):
            self.config.write_bytes(self.config.read_bytes() + b"\n")
            self.assertEqual("alpha", memory_projects.normalize(self.root, {})["project"])
            self.doc["projects"][0]["aliases"] = ["new-alias"]
            self.save()
            with self.assertRaisesRegex(ValueError, "conflicting"):
                memory_projects.normalize(self.root, {"project": "alpha"})
            self.config.unlink()
            with self.assertRaisesRegex(ValueError, "conflicting"):
                memory_projects.normalize(self.root, {})

    def test_host_root_replacement_and_symlink_retarget_are_detected(self):
        link = self.base / "active"
        link.symlink_to(self.a)
        with patch.dict(os.environ, ws.launch_environment(self.root, link)):
            link.unlink()
            link.symlink_to(self.b)
            with self.assertRaises(ValueError):
                memory_projects.normalize(self.root, {})
        with patch.dict(os.environ, ws.launch_environment(self.root, self.a)):
            self.a.rename(self.base / "old")
            self.a.mkdir()
            with self.assertRaises(ValueError):
                memory_projects.normalize(self.root, {})

    def test_lock_cannot_be_downgraded_or_substituted_via_tool_arguments(self):
        with patch.dict(os.environ, ws.launch_environment(self.root, self.a)):
            for key, value in [("AMH_V11", "scope"), (ws.BOUND, str(self.b)), (ws.LOCK, "")]:
                with patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                    memory_projects.normalize(self.root, {ws.BOUND: str(self.a)})
            del os.environ[ws.BOUND]
            with self.assertRaises(ValueError):
                memory_projects.normalize(self.root, {})

    def test_dedicated_stdio_processes_recheck_registry_each_call(self):
        def start(path):
            return subprocess.Popen(self.cli + ["serve", str(path)], text=True,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def request(proc, **args):
            params = dict(name="memory.context_pack", arguments=dict(agent="codex", task="潮汐水位",
                          strict_read=True, record_log=False, retrieval="lexical", **args))
            proc.stdin.write(json.dumps(dict(jsonrpc="2.0", id=1, method="tools/call", params=params)) + "\n")
            proc.stdin.flush()
            self.assertTrue(select([proc.stdout], [], [], 10)[0])
            return json.loads(proc.stdout.readline())

        before = tree_digest(self.root)
        with start(self.a / "sub") as first, start(self.b / "sub") as second:
            self.assertNotEqual(first.pid, second.pid)
            for proc, name in [(first, "alpha"), (second, "beta"), (first, "alpha")]:
                result = request(proc)
                meta = json.loads(result["result"]["content"][-1]["text"])
                self.assertEqual(name, meta["project"])
                self.assertEqual(["sample-" + name], meta["source_ids"])
            self.assertIn("error", request(first, cwd=str(self.b)))
            self.assertEqual(before, tree_digest(self.root))
            self.doc["projects"].reverse()
            self.save()
            for proc in [first, second]:
                self.assertIn("result", request(proc))
            self.doc["projects"][0]["aliases"] = ["new-beta"]
            self.save()
            self.assertIn("result", request(first))
            self.assertIn("error", request(second))

    def test_atomic_registration_only_invalidates_overlapping_roots(self):
        env = ws.launch_environment(self.root, self.a)
        gamma = self.base / "gamma"
        gamma.mkdir()
        result = self.command("register", gamma, "--project", "gamma", "--by", "fixture")
        self.assertEqual(0, result.returncode, result.stderr)
        original = self.config.read_bytes()
        for name in ("unassigned", "alpha"):
            with self.assertRaises(ValueError):
                ws.register(self.root, gamma, name, "fixture")
            self.assertEqual(original, self.config.read_bytes())
        with patch.dict(os.environ, env):
            self.assertEqual("alpha", memory_projects.normalize(self.root, {})["project"])
            ws.register(self.root, self.a / "sub", "nested", "fixture")
            with self.assertRaises(ValueError):
                memory_projects.normalize(self.root, {})
