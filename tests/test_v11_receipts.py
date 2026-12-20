"""Synthetic V1.1 client audit, with all files under a disposable root."""
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_monitor_events as fixture
import test_upgrade_v1 as runtime
from test_monitor_events import HOUR, REV, TASK
import memory_effects as effects

SOURCE = "2" * 64


class ClientEvidence(unittest.TestCase):
    send = fixture.MonitorEvents.send
    feedback = fixture.MonitorEvents.feedback

    def setUp(self):
        fixture.MonitorEvents.setUp(self)
        flags = patch.dict(os.environ, AMH_V11="all", AMH_RECEIPT_CAPABLE="")
        flags.start()
        self.addCleanup(flags.stop)

    def pack(self, key, kind="summary", source=SOURCE, **overrides):
        item = dict(id="example", revision=REV["example"], source_revision=source,
                    render_kind=kind)
        fields = dict(entry_point="mcp", engine_version="1.1.0", content_bytes=345,
                      metadata_bytes=876, delivery_items=[item], rules_incomplete=False)
        fixture.MonitorEvents.pack(self, key, **dict(fields, **overrides))

    def report(self):
        return effects.measure(self.vault, self.now-2*HOUR, self.now, proofs=self.proofs)

    def test_real_pack_to_private_client_cli_with_trusted_capability(self):
        hub = runtime.Upgrade()
        hub.setUp()
        self.addCleanup(hub.doCleanups)
        hub.rule()
        args = dict(hub.args, agent="codex", mode=None, record_log=True, receipt_capable=True)
        raw = hub.m.call_tool("memory.context_pack", args)["content"]
        self.assertIsNot(json.loads(raw[-1]["text"]).get("receipt_capable"), True)
        with patch.dict(os.environ, AMH_RECEIPT_CAPABLE="codex:mcp"):
            content, metadata = hub.m.call_tool("memory.context_pack", args)["content"]
        response = json.loads(metadata["text"])
        self.assertTrue(response["receipt_capable"])
        self.assertEqual(len(metadata["text"].encode()), response["metadata_bytes"])
        self.assertEqual(len(content["text"].encode()), response["content_bytes"])
        self.assertIsNone(response["injected_bytes"])
        self.assertFalse(self.proofs.exists())
        # Model a client consuming just the Markdown, then acknowledging its exact item.
        item = next(i for i in response["items"] if i["id"] == "tool")
        self.assertIn("pnpm", content["text"])
        observed = dict(pack_id=response["pack_id"], recipient="codex",
                        received={"tool": item["revision"]}, injected_bytes=len(content["text"].encode()))
        out = subprocess.check_output([sys.executable, "-B", str(fixture.SCRIPTS/"memory_receipt.py"),
                                       "--vault", hub.root, "--proofs", self.proofs],
                                      input=json.dumps(observed), text=True)
        self.assertEqual("recorded", out.strip())
        now = fixture.dt.datetime.now(effects.ZONE)
        data = effects.measure(hub.root, now-HOUR, now+HOUR, proofs=self.proofs)
        entry, = data["entry_points"]
        self.assertEqual((2, 1, 1, 1.0, 0), tuple(entry[k] for k in
            ("server_output", "receipt_eligible", "client_received", "receipt_rate", "agent_adopted")))
        self.assertEqual(response["content_bytes"], entry["injected_bytes"]["median"])
        self.assertNotIn("pnpm", json.dumps(data))

    def test_server_output_feedback_and_hook_are_not_acknowledgements(self):
        self.pack("pack1", injected_bytes=997)
        self.feedback("pack1", "helpful", HOUR/2)
        self.pack("pack2", agent="antigravity", entry_point="auto_recall", receipt_capable=False,
                  metadata_bytes=None)
        data = self.report()
        self.assertEqual(1, data["linked_helpful_packs"])
        self.assertEqual(1, data["delivery_confirmed"])  # Compatible legacy all-traffic measure.
        self.assertEqual(0, data["funnel"]["client_received"])
        self.assertEqual(2, data["funnel"]["client_received_unknown"])
        self.assertFalse(self.proofs.exists())
        hook, mcp = data["entry_points"]
        self.assertEqual(("antigravity", "auto_recall", 1), (hook["client"], hook["entry_point"],
                                                            hook["unsupported"]))
        self.assertEqual(1, mcp["capability_unknown"])
        self.assertIsNone(hook["metadata_bytes"]["median"])
        self.assertEqual(876, mcp["metadata_bytes"]["median"])
        for row in (hook, mcp):
            self.assertIsNone(row["receipt_rate"])
            self.assertIsNone(row["injected_bytes"]["median"])
            self.assertEqual(1, row["client_received_unknown"])

    def test_confirmed_rendered_revision_then_adoption_then_check(self):
        self.pack("ok", kind="brief", receipt_capable=True)
        self.pack("unknown", receipt_capable=True)
        self.pack("probe", receipt_capable=True)
        self.send("probe", probe=True, injected_bytes=2000)
        self.assertEqual("recorded", self.send("ok", task_id=TASK, injected_bytes=321))
        self.assertEqual("unchanged", self.send("ok", task_id=TASK, injected_bytes=321))
        before = self.report()["entry_points"][0]
        self.assertEqual((2, 1, 0, .5), tuple(before[k] for k in
            ("receipt_eligible", "client_received", "agent_adopted", "receipt_rate")))
        self.send("ok", task_id=TASK, used=REV)
        self.assertIsNone(self.report()["funnel"]["task_success_rate"])
        self.send("ok", 0, task_id=TASK)
        data = self.report()
        row = data["entry_points"][0]
        self.assertEqual(1, data["funnel"]["task_passed"])
        self.assertEqual(1, row["agent_adopted"])
        self.assertEqual(dict(median=321, samples=1, unknown=1), row["injected_bytes"])
        self.assertEqual((1, 1), (data["independent_task_revisions_received"],
                                  data["independent_task_revisions_adopted"]))
        self.assertNotIn(TASK, json.dumps(data))

    def test_reject_cross_scope_wrong_revision_conflicting_measurement_and_payload(self):
        self.pack("one")
        for fields in (dict(recipient="other"), dict(received={"example": SOURCE}),
                       dict(received={"extra": SOURCE}), dict(content="untrusted"),
                       dict(receipt_capable=True), dict(injected_bytes=1.0), dict(injected_bytes=True),
                       dict(injected_bytes=-1), dict(injected_bytes=2**63)):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.send("one", **fields)
        self.send("one", injected_bytes=0)
        with self.assertRaises(ValueError):
            self.send("one", used=REV, injected_bytes=27)
        self.assertEqual(0, self.report()["entry_points"][0]["injected_bytes"]["median"])
        events = self.proofs/"events.v2.jsonl"
        row = json.loads(events.read_text())
        events.write_text(json.dumps(dict(row, injected_bytes=27))+"\n")
        data = self.report()
        self.assertEqual(1, data["quarantined_packs"])
        self.assertEqual([], data["entry_points"])

    def test_noncontent_items_cannot_be_claimed_as_adopted(self):
        for n, fields in enumerate((dict(kind="reference"), dict(kind="external_stub"),
                                    dict(kind="metadata"), dict(source=""),
                                    dict(pack_reference_ids=["example"]), dict(rules_incomplete=True),
                                    dict(entry_point="strict_read"), dict(delegation_jti="untrusted"))):
            key = str(n)
            self.pack(key, **fields)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.send(key, used=REV)
        self.pack("pointer", kind="compact")
        self.send("pointer")
        with self.assertRaises(ValueError):
            self.send("pointer", used=REV)
        fixture.MonitorEvents.pack(self, "legacy-pointer", delivery_items=[
            dict(id="example", revision=REV["example"], source_revision=SOURCE, render_kind="compact")])
        with self.assertRaises(ValueError):
            self.send("legacy-pointer", used=REV)
        self.assertEqual(1, self.report()["delivery_confirmed"])
        self.assertEqual(0, self.report()["used_with_proof"])
        self.assertIsNone(self.report()["entry_points"][0]["receipt_rate"])

    def test_independent_task_counts_do_not_cross_project_agent_or_source_version(self):
        for n, fields in enumerate(({}, {}, {"project": "demo2"}, {"agent": "antigravity"},
                                    {"source": "3"*64})):
            key = str(n)
            self.pack(key, **fields)
            self.send(key, task_id=TASK, recipient=fields.get("agent", "codex"), used=REV)
        self.pack("missing-task")
        self.send("missing-task", used=REV)
        self.send("0", task_id=TASK, attempt_id=2, used=REV)
        data = self.report()
        self.assertEqual(6, data["used_with_proof"])
        self.assertEqual(4, data["independent_task_revisions_received"])
        self.assertEqual(4, data["independent_task_revisions_adopted"])

    def test_old_records_unknown_and_diagnostics_do_not_copy_untrusted_strings(self):
        fixture.MonitorEvents.pack(self, "old", agent="PRIVATE_CLIENT")
        self.pack("blocked", rules_incomplete=True, entry_point="PRIVATE_ENTRY",
                  rules_incomplete_reasons=["PRIVATE_REASON", "header_budget"])
        data = self.report()
        self.assertNotIn("PRIVATE_", json.dumps(data))
        self.assertEqual(["unknown", "unknown"], [r["entry_point"] for r in data["entry_points"]])
        self.assertEqual(1, data["entry_points"][1]["content_bytes"]["unknown"])
        self.assertEqual({"header_budget": 1}, data["entry_points"][0]["rules_incomplete_reasons"])
        with patch.dict(os.environ, AMH_V11="off"):
            self.assertNotIn("entry_points", self.report())
            with self.assertRaises(ValueError):
                self.send("old", recipient="PRIVATE_CLIENT", injected_bytes=45)

    def test_server_pointer_expansion_is_distinct_from_adoption(self):
        hub = runtime.Upgrade()
        hub.setUp()
        self.addCleanup(hub.doCleanups)
        for ident in ("first", "second"):
            hub.rule("telescope " + "x"*800, ident, type="decision")
        args = dict(agent="codex", project="demo", session_key="same")
        pack = hub.m.context_pack(dict(args, task="telescope"))
        self.assertEqual(["compact", "compact"], [item["render_kind"] for item in pack["items"]])
        for _ in range(2):
            hub.m.call_tool("memory.get", dict(args, id_or_path="first"))
        now = fixture.dt.datetime.now(effects.ZONE)
        data = effects.measure(hub.root, now-HOUR, now+HOUR)
        self.assertEqual((2, 1, .5), tuple(data[key] for key in (
            "compact_pointers", "expanded_pointers", "pointer_expansion_rate")))
        self.assertEqual(0, data["funnel"]["agent_adopted"])
