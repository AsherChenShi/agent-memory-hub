"""Exercise public package contents and synthetic native client event streams."""
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_windows_installer
import memory_public_client as client
import memory_release as release


class Distribution(unittest.TestCase):
    def test_runtime_archive_requires_complete_console_and_engine(self):
        paths = {"bin/agent-memory-cli", "bin/agent-memory-mcp", "scripts/initialize_layout.py",
                 "VERSION", *(p.relative_to(ROOT).as_posix() for folder, glob in
                              (("scripts", "*.py"), ("web", "*")) for p in (ROOT / folder).glob(glob))}
        for missing in (None, "VERSION", "scripts/memory_projection.py", "web/review.js", "web/graph-space.js"):
            with self.subTest(missing=missing):
                data = BytesIO()
                with ZipFile(data, "w") as archive:
                    for name in paths - {missing}:
                        self.assertTrue(release.runtime_path(name))
                        archive.write(ROOT / name, name)
                if missing:
                    with self.assertRaisesRegex(ValueError, "incomplete"):
                        release.verify(data.getvalue())
                else:
                    self.assertEqual(paths, set(release.verify(data.getvalue())))

    def test_windows_release_uses_selected_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            for tag in ("", "v1.2.1-rc1"):
                with patch.dict("os.environ", VERSION=tag):
                    with ZipFile(build_windows_installer.build(Path(tmp))) as archive:
                        script = archive.read("install-windows.ps1").decode("utf-8-sig")
                    self.assertIn(f"$Version = '{tag or 'v1.2.0'}'", script)
            with patch.dict("os.environ", VERSION="../bad"):
                with self.assertRaises(ValueError):
                    build_windows_installer.build(Path(tmp))


class PublicClient(unittest.TestCase):
    def test_private_text_rejected(self):
        for sample in ("~/notes", "user@example.com", r"C:\work\file", "https://example.com"):
            self.assertTrue(client.UNSAFE.search(sample))

    def test_tool_free_turn_only(self):
        codex = [dict(type="thread.started"), dict(type="turn.started"),
                 dict(type="item.completed", item=dict(type="agent_message", phase="final_answer", text="ok")),
                 dict(type="turn.completed", usage=dict(input_tokens=1, output_tokens=1, cached_input_tokens=0))]
        agy = [dict(event="init", init=dict(model="fixture")),
               dict(event="result", result=dict(status="SUCCESS", num_turns=1, response="ok"))]
        for agent, frames, invalid in (
                ("codex", codex, dict(type="item.completed", item=dict(type="tool_call"))),
                ("antigravity", agy, dict(event="step_update", step_update=dict(step_type="tool_call")))):
            with self.subTest(agent=agent):
                stream = "\n".join(map(json.dumps, frames))
                self.assertEqual("ok", client.response(agent, stream, "fixture")[0])
                frames.insert(-1, invalid)
                with self.assertRaises(ValueError):
                    client.response(agent, "\n".join(map(json.dumps, frames)), "fixture")
