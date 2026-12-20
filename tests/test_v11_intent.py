"""End-to-end guards for same-turn, bounded intent and explicit MCP topic words."""
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_upgrade_v1 as fixtures


class Intent(unittest.TestCase):
    rule = fixtures.Upgrade.rule

    def setUp(self):
        fixtures.Upgrade.setUp(self)
        env = patch.dict(os.environ, AMH_V11="all", AMH_DELIVERY="{}", AMH_RECEIPT_CAPABLE="")
        env.start()
        self.addCleanup(env.stop)
        self.args.update(task="整理反馈", mode=None, agent="codex", explain=True, strict_read=True)
        self.intent = self.m.memory_intent

    def pack(self, **updates):
        return self.m.context_pack(self.args | updates)

    def call(self, **updates):
        return self.m.handle_mcp(dict(jsonrpc="2.0", id=1, method="tools/call",
                                      params=dict(name="memory.context_pack", arguments=self.args | updates)))

    def test_explicit_only_bounded_validated_and_never_crosses_scope(self):
        self.rule("采样", "target", type="decision", title="潮汐水位")
        self.rule("foreign", "foreign", "projects/other", project="other", type="decision", title="潮汐水位")
        self.rule("hidden", "hidden", type="decision", title="潮汐水位", agent_visibility={"codex": False})
        hints = ["ab", "cd", "ef", "gh", "ij", "kl", "mn", "潮汐水位"]
        for mode in (None, "auto_recall"):
            pack = self.pack(mode=mode, task=" ".join("topic%d" % i for i in range(50)), intent_terms=hints)
            self.assertEqual(["target"], pack["source_ids"])
        self.assertFalse(self.pack()["source_ids"])
        for invalid in ("ab", None, ["x"], ["a/b"], [None], ["a"*25], hints+["extra"]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.pack(intent_terms=invalid)

    def test_clean_contract(self):
        schema = next(t for t in self.m.tool_schemas() if t["name"] == "memory.context_pack")
        self.assertTrue({"metadata_view", "more_pointers"}.isdisjoint(schema["inputSchema"]["properties"]))
        with patch.dict(os.environ, AMH_V11="unknown"), self.assertRaises(ValueError):
            self.pack()
        for mode in ("on", "all"):
            with patch.dict(os.environ, AMH_V11=mode):
                parts = self.call(task="a" * 4096)["result"]["content"]
                raw = parts[-1]["text"]
                meta = json.loads(raw)
                self.assertEqual(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), raw)
                self.assertEqual(len(raw.encode()), meta["metadata_bytes"])
                self.assertNotIn("task", meta)
                self.assertEqual(self.m.text_hash(parts[0]["text"]), meta["content_sha256"])

    def test_stdio_schema_and_topic_words_reach_real_handler(self):
        self.rule("brief", "doc", type="preference", title="约定", applies_when="海图")
        for folder in ("bin", "scripts"):
            shutil.copytree(fixtures.ROOT / folder, self.root / folder,
                            ignore=shutil.ignore_patterns("__pycache__"))
        args = self.args | {"intent_terms": ["海图", "secretsentinel"]}
        rpc = [dict(jsonrpc="2.0", id=1, method="tools/list"),
               dict(jsonrpc="2.0", id=2, method="tools/call",
                    params=dict(name="memory.context_pack", arguments=args))]
        proc = subprocess.run([sys.executable, "-IB", str(self.root / "bin/agent-memory-mcp"), "serve"],
                              input="".join(json.dumps(x) + "\n" for x in rpc),
                              capture_output=True, text=True, timeout=15)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertNotIn("secretsentinel", proc.stdout + proc.stderr)
        tools, output = [json.loads(x)["result"] for x in proc.stdout.splitlines()]
        schema = next(t for t in tools["tools"] if t["name"] == "memory.context_pack")
        self.assertIn("intent_terms", schema["inputSchema"]["properties"])
        meta = json.loads(output["content"][-1]["text"])
        self.assertEqual(["doc"], meta["source_ids"])
        self.assertFalse(meta["receipt_available"])
