import ast
import codecs
import http.cookiejar
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "agent-memory-hub-v0.3.0"
INSTALLER = "Install-Agent-Memory-Hub-Windows.zip"
POWERSHELL = shutil.which("powershell.exe" if os.name == "nt" else "pwsh")
SOURCE_DIRS = ("agents", "bin", "docs", "exports", "gateway", "integrations",
               "packs", "policies", "scripts", "secrets", "web")


class WindowsPackagingTests(unittest.TestCase):
    def test_runtime_text_io_and_posix_imports(self):
        for path in [*(ROOT / "bin").glob("agent-memory-*"), *(ROOT / "scripts").rglob("*.py")]:
            if path.suffix == ".cmd":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
            for node in ast.walk(tree):
                with self.subTest(path=path.name, line=getattr(node, "lineno", None)):
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        modules = {alias.name for alias in node.names} if isinstance(node, ast.Import) else {node.module}
                        if modules & {"fcntl", "pwd", "grp", "termios"}:
                            self.assertTrue(any(isinstance(parent, (ast.If, ast.Try))
                                                for parent in self.ancestors(node, parents)))
                    if not isinstance(node, ast.Call):
                        continue
                    name = ast.unparse(node.func)
                    self.assertNotEqual("os.uname", name)
                    keywords = {keyword.arg for keyword in node.keywords}
                    if name.endswith((".read_text", ".write_text")) or (
                            name.startswith("subprocess.") and "text" in keywords):
                        self.assertIn("encoding", keywords)

    @staticmethod
    def ancestors(node, parents):
        while node in parents:
            node = parents[node]
            yield node

    def test_zip_has_ascii_batch_bom_and_chinese_instructions(self):
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run([sys.executable, str(ROOT / "scripts/build_windows_installer.py"), folder],
                           check=True, capture_output=True, timeout=20)
            with ZipFile(Path(folder) / INSTALLER) as archive:
                self.assertEqual(["Install-Agent-Memory-Hub.bat", "install-windows.ps1",
                                  "Windows双击安装说明.txt"], archive.namelist())
                batch = archive.read("Install-Agent-Memory-Hub.bat").decode("ascii")
                self.assertTrue(batch.startswith("@echo off\r\nchcp 65001 >nul\r\n"))
                self.assertIn(
                    'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1"', batch)
                self.assertIn("\r\npause\r\n", batch)
                for name in ("install-windows.ps1", "Windows双击安装说明.txt"):
                    self.assertTrue(archive.read(name).startswith(codecs.BOM_UTF8))
                source = (ROOT / "scripts/install-windows.ps1").read_bytes()
                self.assertTrue(source.startswith(codecs.BOM_UTF8))
                instructions = "Windows双击安装说明.txt"
                self.assertTrue(archive.getinfo(instructions).flag_bits & 0x800)
                readme = archive.read(instructions).decode("utf-8-sig")
                self.assertIn("更多信息 → 仍要运行", readme)
                self.assertIn("Start-Agent-Memory-Hub-UI.bat", readme)


@unittest.skipUnless(POWERSHELL, "requires Windows PowerShell or pwsh")
class WindowsInstallerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="amh-windows-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.home = self.root / "中文 home"
        self.home.mkdir()
        self.target = self.home / ".agent-memory-hub"
        self.env = dict(os.environ, USERPROFILE=str(self.home), HOME=str(self.home),
                        PYTHONUTF8="0", PYTHONIOENCODING="cp936" if os.name == "nt" else "utf-8",
                        AMH_INSTALL_NO_OPEN="1",
                        AMH_TEST_PYTHON=sys.executable, AMH_TEST_TARGET=str(self.target),
                        AMH_TEST_SCRIPT=str(ROOT / "scripts/install-windows.ps1"))

    def powershell(self, script, env=None):
        path = self.root / "test-script.ps1"
        path.write_text('[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)\n' + script,
                        encoding="utf-8-sig")
        return self.run_command([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)],
                                env=env, cwd=self.root)

    def run_command(self, command, *, env=None, cwd=None, input=None):
        result = subprocess.run(command, cwd=cwd, env=env or self.env, input=input, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=90)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return result.stdout

    def python(self, binary, *args):
        return self.run_command([sys.executable, str(self.target / "bin" / binary), *args])

    def launch_state(self):
        return json.loads((self.target / "indexes/windows-ui.json").read_text(encoding="utf-8"))

    def stop(self, pid):
        if os.name == "nt":
            subprocess.run(["taskkill.exe", "/F", "/PID", str(pid)], capture_output=True, timeout=10)
        else:
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                pass

    def console(self, output, *, fallback=False):
        match = re.search(r"http://127\.0\.0\.1:(\d+)/launch\?token=[\w-]+", output)
        self.assertIsNotNone(match, output)
        if fallback:
            self.assertNotEqual(8765, int(match[1]))
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        with opener.open(match[0], timeout=10) as opened:
            self.assertEqual(200, opened.status)
            self.assertEqual(match[0].split("/launch")[0] + "/", opened.url)
        with opener.open(opened.url + "api/bootstrap", timeout=10) as response:
            self.assertIn("graph", json.load(response))

    def test_powershell_ast(self):
        self.powershell(r"""
$items = $null
[void][System.Management.Automation.Language.Parser]::ParseFile($env:AMH_TEST_SCRIPT, [ref]$null, [ref]$items)
if ($items) { $items | Out-Host; exit 1 }
""")

    def test_release_fallback_installs_reopens_and_preserves_utf8(self):
        fixture = self.root / "published-source.zip"
        with ZipFile(fixture, "w") as archive:
            for directory in SOURCE_DIRS:
                for path in (ROOT / directory).rglob("*"):
                    if path.is_file() and "__pycache__" not in path.parts:
                        archive.write(path, f"{PREFIX}/{path.relative_to(ROOT).as_posix()}")
        self.env["AMH_TEST_ZIP"] = str(fixture)
        setup = r"""
. $env:AMH_TEST_SCRIPT
function Invoke-WebRequest {
    param([switch]$UseBasicParsing, [string]$Uri, [string]$OutFile, [int]$TimeoutSec)
    if (!$UseBasicParsing -or $Uri -cne 'https://github.com/AsherChenShi/agent-memory-hub/releases/download/v0.3.0/agent-memory-hub-v0.3.0.zip') {
        throw 'Wrong source fallback'
    }
    Copy-Item -LiteralPath $env:AMH_TEST_ZIP -Destination $OutFile
}
Install-Hub $env:AMH_TEST_TARGET $env:AMH_TEST_PYTHON ''
"""
        with socket.socket() as occupied:
            try:
                occupied.bind(("127.0.0.1", 8765))
            except OSError:
                pass  # Already occupied by another test or service.
            else:
                occupied.listen(1)
            out = self.powershell(setup + "\nOpen-Console $env:AMH_TEST_TARGET $env:AMH_TEST_PYTHON\n")
            state = self.launch_state()
            self.addCleanup(self.stop, state["pid"])
            self.console(out, fallback=True)

        note = self.target / "wiki/nodes/中文.md"
        title = "中文治理 🧭"
        note.write_text("---\nid: windows_fixture\ntype: knowledge_node\nscope: global\n"
                        f"sensitivity: public\ntitle: {title}\nstatus: active\n---\n\n{title}\n", encoding="utf-8")
        self.assertEqual(title, json.loads(self.python("agent-memory-mcp", "get", r"wiki\nodes\中文.md"))["item"]["title"])
        self.assertTrue(json.loads(self.python("agent-memory-cli", "doctor", "--portable", "--json"))["ok"])
        self.assertEqual("正常", json.loads(self.python("agent-memory-cli", "emergency",
                                                      "set", "normal", "--reason", "正常", "--json"))["reason"])
        capture = json.loads(self.python("agent-memory-mcp", "capture-text", "中文治理内容", "--title", title))
        self.assertTrue(capture["source_path"].startswith("sources/"))
        self.assertIn(title, (self.target / capture["source_path"]).read_text(encoding="utf-8"))
        queued = json.loads(self.python("agent-memory-message-gateway", "local", "--text",
                                       "/save https://example.com/fixture 中文"))["result"]
        self.assertTrue((self.target / "captures/inbox" / f'{queued["capture_id"]}.json').is_file())
        gateway_pack = json.loads(self.python("agent-memory-message-gateway", "local", "--text", "/context 中文治理"))
        self.assertIn("content", gateway_pack["result"])
        self.powershell(setup)
        self.assertIn(title, note.read_text(encoding="utf-8"))
        for name in ("agent-memory-cli", "agent-memory-mcp"):
            wrapper = self.target / "bin" / f"{name}.cmd"
            self.assertIn(f'-X utf8 "%~dp0{name}" %*', wrapper.read_text(encoding="utf-8"))
            self.assertIn("\r\n", wrapper.read_bytes().decode("utf-8"))
        if os.name == "nt":
            self.run_command(["cmd.exe", "/d", "/c", "agent-memory-cli.cmd doctor --portable"],
                             cwd=self.target / "bin")
            self.run_command(["cmd.exe", "/d", "/c", "agent-memory-mcp.cmd index"], cwd=self.target / "bin")
            reopened = self.run_command(["cmd.exe", "/d", "/c", "Start-Agent-Memory-Hub-UI.bat"], cwd=self.target)
        else:
            reopened = self.run_command([POWERSHELL, "-NoProfile", "-File",
                                         str(self.target / "scripts/install-windows.ps1"), "-LaunchOnly"])
        self.console(reopened)
        self.assertEqual(state, self.launch_state())

    @unittest.skipUnless(os.name == "nt", "requires native Windows batch execution")
    def test_double_click_git_install_and_fast_forward_update(self):
        upstream = self.root / "local-upstream"
        upstream.mkdir()
        for directory in SOURCE_DIRS:
            shutil.copytree(ROOT / directory, upstream / directory, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(ROOT / ".gitignore", upstream / ".gitignore")
        git = shutil.which("git")
        self.assertIsNotNone(git)
        git_config = self.root / "isolated.gitconfig"
        self.env.update(GIT_CONFIG_GLOBAL=str(git_config), GIT_CONFIG_NOSYSTEM="1")
        self.run_command([git, "config", "--global", "user.email", "fixtures@example.com"])
        self.run_command([git, "config", "--global", "user.name", "Windows Fixture"])
        self.run_command([git, "config", "--global", f"url.{upstream.as_uri()}.insteadOf",
                          "https://github.com/AsherChenShi/agent-memory-hub.git"])
        self.run_command([git, "init", "-b", "main"], cwd=upstream)
        self.run_command([git, "add", "."], cwd=upstream)
        self.run_command([git, "commit", "-m", "Fixture"], cwd=upstream)

        package = self.root / "中文 installer"
        self.run_command([sys.executable, "-X", "utf8", str(ROOT / "scripts/build_windows_installer.py"), str(self.root)])
        self.env.update(AMH_TEST_INSTALLER_ZIP=str(self.root / INSTALLER), AMH_TEST_PACKAGE=str(package))
        self.powershell("Expand-Archive -LiteralPath $env:AMH_TEST_INSTALLER_ZIP -DestinationPath $env:AMH_TEST_PACKAGE")
        self.assertTrue((package / "Windows双击安装说明.txt").is_file())
        command = ["cmd.exe", "/d", "/c", "Install-Agent-Memory-Hub.bat"]
        result = self.run_command(command, cwd=package, input="\n")
        state = self.launch_state()
        self.addCleanup(self.stop, state["pid"])
        self.console(result)
        self.assertTrue((self.target / ".git").exists())
        note = self.target / "wiki/nodes/keep.md"
        note.write_text("保留", encoding="utf-8")
        (upstream / "docs/update.md").write_text("更新", encoding="utf-8")
        self.run_command([git, "add", "docs/update.md"], cwd=upstream)
        self.run_command([git, "commit", "-m", "Fixture update"], cwd=upstream)
        result = self.run_command(command, cwd=package, input="\n")
        self.console(result)
        self.assertEqual("更新", (self.target / "docs/update.md").read_text(encoding="utf-8"))
        self.assertEqual("保留", note.read_text(encoding="utf-8"))
        updated = self.launch_state()
        self.addCleanup(self.stop, updated["pid"])
        self.assertNotEqual(state["pid"], updated["pid"])


if __name__ == "__main__":
    unittest.main()
