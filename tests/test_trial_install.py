import http.cookiejar
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from zipfile import ZipFile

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
        shutil.copy2(ROOT / "VERSION", self.source / "VERSION")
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
        self.assertEqual("1.2.0", (self.target / "VERSION").read_text().strip())
        for folder in ("scripts", "web"):
            for file in (self.source / folder).rglob("*"):
                if file.is_file() and "__pycache__" not in file.parts:
                    self.assertEqual(file.read_bytes(), (self.target / file.relative_to(self.source)).read_bytes())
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

    def test_macos_package_preserves_executable_and_unicode_instructions(self):
        destination = self.root / "installer package"
        subprocess.run(["bash", str(ROOT / "scripts/build_macos_installer.sh"), str(destination)], check=True)
        command = destination / "Install-Agent-Memory-Hub.command"
        self.assertEqual(0o755, command.stat().st_mode & 0o777)
        with ZipFile(destination / "Install-Agent-Memory-Hub-macOS.zip") as archive:
            self.assertEqual([command.name, "双击安装说明.txt"], archive.namelist())
            self.assertEqual(0o755, archive.getinfo(command.name).external_attr >> 16 & 0o777)
            self.assertEqual(command.read_bytes(), archive.read(command.name))

    @unittest.skipUnless(sys.platform == "darwin", "double-click launcher targets macOS")
    def test_macos_launcher_opens_authorized_console_on_free_port(self):
        import socket

        commands = self.root / "commands"
        commands.mkdir()
        for name, body in {
            "git": 'if [[ $1 != clone ]]; then exec /usr/bin/git "$@"; fi\n'
                   'for dest in "$@"; do :; done\ncp -R "$AMH_FIXTURE" "$dest"',
            "open": 'printf "%s\\n" "$1" >"$AMH_OPENED"',
        }.items():
            command = commands / name
            command.write_text("#!/bin/bash\nset -eu\n" + body + "\n")
            command.chmod(0o755)
        opened = self.root / "opened"
        env = dict(self.env, AMH_FIXTURE=str(self.source), AMH_OPENED=str(opened),
                   AMH_INSTALL_NO_OPEN="0", PATH=str(commands) + os.pathsep + os.environ["PATH"])
        with socket.socket() as occupied:
            try:
                occupied.bind(("127.0.0.1", 8765))
            except OSError:
                pass  # A running loopback service already occupies the default port.
            else:
                occupied.listen(1)
            result = subprocess.run(["bash", str(ROOT / "scripts/Install-Agent-Memory-Hub.command")],
                                    cwd=self.root, env=env, capture_output=True, timeout=60)
            output = result.stdout.decode("utf-8")
            match = re.search(r"控制台进程\s+(\d+)", output)
            if match:
                self.addCleanup(os.kill, int(match[1]), signal.SIGTERM)
            # Native macOS tools can emit localized diagnostics in another encoding.
            self.assertEqual(0, result.returncode, output + result.stderr.decode("utf-8", errors="backslashreplace"))
            launch = opened.read_text().strip()
            self.assertNotIn(":8765/", launch)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            with opener.open(launch, timeout=10) as response:
                self.assertEqual(launch.split("/launch")[0] + "/", response.url)
            with opener.open(response.url + "api/bootstrap", timeout=10) as snapshot:
                self.assertEqual(200, snapshot.status)
                self.assertIn("graph", json.load(snapshot))
