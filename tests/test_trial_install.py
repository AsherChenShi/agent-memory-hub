import http.cookiejar
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


class TrialInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        home = self.root / "home with spaces"
        home.mkdir()
        self.env = dict(os.environ, HOME=str(home), GIT_CONFIG_GLOBAL=os.devnull)
        self.env.pop("AGENT_MEMORY_HOME", None)
        self.target = home / ".agent-memory-hub"
        self.source = self.root / "offline archive"
        self.source.mkdir()
        for name in ("agents", "bin", "docs", "exports", "gateway", "integrations",
                     "packs", "policies", "scripts", "secrets", "web"):
            shutil.copytree(ROOT / name, self.source / name,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy2(ROOT / "install.sh", self.source / "install.sh")

    def install(self, check=True):
        return subprocess.run(["bash", "install.sh"], cwd=self.source, env=self.env,
                              capture_output=True, text=True, check=check, timeout=30)

    def cli(self, *args):
        return subprocess.run([str(self.target / "bin/agent-memory-cli"), *args],
                              env=self.env, capture_output=True, text=True,
                              check=True, timeout=30)

    def test_install_and_reinstall_preserve_vault_and_bootstrap(self):
        self.install()
        for path in ("wiki/nodes", "sources/conversations", "inbox/proposals",
                     "indexes/vectors"):
            self.assertTrue((self.target / path).is_dir())
        self.assertTrue((self.target / "indexes/memory.sqlite").is_file())
        self.assertFalse((self.target / "indexes/vectors/.venv").exists())
        self.assertFalse((Path(self.env["HOME"]) / ".codex").exists())
        self.assertTrue(json.loads(self.cli("doctor", "--portable", "--json").stdout)["ok"])
        self.assertEqual("lexical", json.loads(self.cli("index", "status").stdout)["mode"])
        note = self.target / "wiki/nodes/fixture.md"
        note.write_text("local data")
        self.assertIn("Using existing installation", self.install().stdout)
        self.assertEqual("local data", note.read_text())

        process = subprocess.Popen(
            [str(self.target / "bin/agent-memory-cli"), "ui", "--no-open", "--port", "0"],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            line = process.stdout.readline()
            url = re.search(r"http://\S+", line)
            self.assertIsNotNone(url, line)
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            with opener.open(url[0], timeout=10) as response:
                self.assertEqual(200, response.status)
            with opener.open(url[0].split("/launch")[0] + "/api/bootstrap", timeout=10) as response:
                self.assertEqual(200, response.status)
                self.assertIsInstance(json.load(response), dict)
        finally:
            process.terminate()
            process.communicate(timeout=10)

    def test_refuses_existing_directory_and_symlink(self):
        destination = self.root / "existing"
        destination.mkdir()
        marker = destination / "user-data.txt"
        marker.write_text("preserve me")
        self.env["AGENT_MEMORY_HOME"] = str(destination)
        self.assertIn("already exists", self.install(check=False).stderr)
        link = self.root / "link"
        link.symlink_to(destination)
        self.env["AGENT_MEMORY_HOME"] = str(link)
        self.assertIn("symlink", self.install(check=False).stderr)
        self.assertEqual(["user-data.txt"], [p.name for p in destination.iterdir()])
        self.assertEqual("preserve me", marker.read_text())
