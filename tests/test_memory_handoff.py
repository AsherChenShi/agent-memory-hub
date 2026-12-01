import datetime as dt
import json
import os
import subprocess
import sys
from unittest import TestCase
from unittest.mock import patch

import test_memory_workboard as workboard_tests


class MemoryHandoffTests(TestCase):
    def setUp(self):
        workboard_tests.MemoryWorkboardTests.setUp(self)
        self.handoff = self.mcp.memory_handoff
        self.project = "fixture-project"
        self.task = "release-gate"
        self.ref = "fixture-session:observations"
        self.output = "Beta batch passed 47 of 50 checks."
        self.today = dt.date.today().isoformat()
        self.decision = self.root / "wiki/decisions/fixture-rule.md"
        self.decision.parent.mkdir(parents=True)
        self.metadata = dict(id="fixture-rule", title="Release rule", status="active", type="decision",
                             scope="project", project=self.project, sensitivity="public", valid_from=self.today,
                             evidence_refs=[self.ref])
        self.write_decision("Requires 95% of checks to pass.")
        self.posted = self.post_note(self.task)
        from memory_episodes import import_episode
        event = dict(session_id="fixture-session", event_id="observations", kind="user_message",
                     timestamp="2026-01-01T09:00:00Z", content=self.output)
        source = self.root / "release-evidence.jsonl"
        source.write_text(json.dumps(event) + "\n")
        self.episode = self.root / import_episode(self.root, source, self.project, "public")["path"]

    def write_decision(self, body):
        self.decision.write_text(self.mcp.markdown_with_frontmatter(self.metadata, body))

    def post_note(self, task, sensitivity="public"):
        return self.mcp.task_post(dict(agent="codex", task_id=task, note="Determine batch eligibility.",
                                       project=self.project, sensitivity=sensitivity))

    def publish(self, posted=None, recipient="gemini"):
        posted = posted or self.posted
        return self.handoff.publish(self.root, self.mcp, posted["task_id"], entry_id=posted["entry_id"],
                                    decision_id="fixture-rule", recipient=recipient, sender="codex", ttl_minutes=15)

    def call(self, name, **args):
        return self.mcp.call_tool(name, args)["content"]

    def result(self, name, **args):
        return json.loads(self.call(name, **args)[0]["text"])

    def receiver(self, published, **extra):
        return dict(
            dict(task_id=published["task_id"], recipient=published["recipient"], grant=published["grant"]), **extra)

    def test_scoped_delivery_from_mcp_and_idempotent_receipt(self):
        published = self.publish()
        args = self.receiver(published)
        before = self.handoff.status(self.root, self.mcp, self.task)
        self.assertNotIn("grant", before)
        self.assertNotIn("grant_sha256", before)
        self.assertNotIn("delivered_at", before)
        self.assertNotIn("receipt", before)
        with self.assertRaisesRegex(ValueError, "before acknowledging"):
            self.result("memory.handoff_ack", **args, delivery_version=published["delivery_version"],
                        evidence_hashes=published["evidence_hashes"])

        with patch.dict(os.environ, {"AGENT_MEMORY_BOUND_AGENT": "workbuddy"}):
            with self.assertRaisesRegex(PermissionError, "bound to agent"):
                self.result("memory.handoff_read", **args)
        with patch.dict(os.environ, {"AGENT_MEMORY_BOUND_AGENT": "gemini"}):
            delivery = self.result("memory.handoff_read", **args)
        self.assertEqual(delivery["payload"]["evidence"][self.ref]["content"], self.output)
        self.assertEqual(delivery["delivery_version"], self.handoff.digest(self.handoff._json(delivery["payload"])))
        self.assertEqual(delivery["evidence_hashes"], {self.ref: self.handoff.digest(self.output)})
        after_read = self.handoff.status(self.root, self.mcp, self.task)
        self.assertIn("delivered_at", after_read)
        self.assertNotIn("receipt", after_read)
        receipt_args = dict(args, delivery_version=delivery["delivery_version"], evidence_hashes=delivery["evidence_hashes"])
        first = self.result("memory.handoff_ack", **receipt_args)
        self.assertEqual(first, self.result("memory.handoff_ack", **receipt_args))
        self.assertEqual(first, self.handoff.status(self.root, self.mcp, self.task)["receipt"])
        self.assertEqual(first["recipient"], "gemini")
        self.write_decision("Requires a new evaluation.")
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.result("memory.handoff_ack", **receipt_args)
        self.assertEqual(first, self.handoff.status(self.root, self.mcp, self.task)["receipt"])
        self.assertEqual(len(self.mcp.task_read(dict(agent="codex", task_id=self.task))["entries"]), 1)
        self.assertEqual(self.mcp.task_read(dict(agent="gemini", task_id=self.task))["entries"], [])
        with self.assertRaises(PermissionError):
            self.mcp.task_post(dict(agent="gemini", task_id=self.task, note="try ordinary write"))

    def test_rejects_wrong_recipient_task_grant_and_metadata(self):
        published = self.publish()
        self.publish(self.post_note("other-task"))
        for extra in (dict(recipient="gemini_cli"), dict(task_id="other-task"), dict(grant="x"*43)):
            with self.subTest(extra=extra), self.assertRaisesRegex(PermissionError, "invalid or expired"):
                self.result("memory.handoff_read", **self.receiver(published, **extra))
        args = self.receiver(published)
        delivery = self.result("memory.handoff_read", **args)
        correct = dict(delivery_version=delivery["delivery_version"], evidence_hashes=delivery["evidence_hashes"])
        for extra in (dict(delivery_version="0"*64), dict(evidence_hashes={}),
                      dict(evidence_hashes={self.ref:"0"*64}), dict(evidence_hashes={**delivery["evidence_hashes"], "unexpected":"0"*64})):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "does not match"):
                self.result("memory.handoff_ack", **args, **dict(correct, **extra))
        self.assertNotIn("receipt", self.handoff.status(self.root, self.mcp, self.task))

    def test_same_git_revision_cannot_confirm_after_source_or_evidence_changes(self):
        original = self.publish()
        args = self.receiver(original)
        delivery = self.result("memory.handoff_read", **args)
        self.write_decision("Requires 96% of checks to pass.")
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.result("memory.handoff_ack", **args, delivery_version=delivery["delivery_version"],
                        evidence_hashes=delivery["evidence_hashes"])
        changed = self.publish()
        self.assertNotEqual(original["delivery_version"], changed["delivery_version"])
        with self.assertRaisesRegex(PermissionError, "invalid or expired"):
            self.result("memory.handoff_read", **args)
        event = json.loads(self.episode.read_text())
        event["content"] = "Changed observations."
        event["content_hash"] = self.handoff.digest(event["content"])
        self.episode.write_text(json.dumps(event) + "\n")
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.result("memory.handoff_read", **self.receiver(changed))

    def test_policy_caps_visibility_emergency_and_expiry(self):
        private = self.post_note("project-only", "project-public")
        with self.assertRaisesRegex(PermissionError, "sensitivity"):
            self.publish(private)
        allowed = self.publish(private, "gemini_cli")
        self.assertEqual(allowed["recipient"], "gemini_cli")
        self.metadata["agent_visibility"] = {"gemini": False}
        self.write_decision("Explicitly hidden.")
        with self.assertRaisesRegex(PermissionError, "explicitly hidden"):
            self.publish()
        self.metadata.pop("agent_visibility")
        self.write_decision("Public decision.")
        published = self.publish()
        with patch.object(self.handoff, "_now", return_value=dt.datetime.fromisoformat(published["expires_at"])):
            with self.assertRaisesRegex(PermissionError, "invalid or expired"):
                self.result("memory.handoff_read", **self.receiver(published))
        delivery = self.result("memory.handoff_read", **self.receiver(published))
        unread = self.publish(self.post_note("undelivered-task"))
        self.mcp.memory_emergency.set_state(self.root, self.mcp.yaml_like_load, "restricted", "test")
        with self.assertRaisesRegex(PermissionError, "EMERGENCY_RESTRICTED"):
            self.result("memory.handoff_read", **self.receiver(unread))
        self.assertNotIn("delivered_at", self.handoff.status(self.root, self.mcp, unread["task_id"]))
        self.assertEqual(delivery, self.result("memory.handoff_read", **self.receiver(published)))
        with self.assertRaises(PermissionError):
            self.result("memory.handoff_ack", **self.receiver(published), delivery_version=delivery["delivery_version"],
                        evidence_hashes=delivery["evidence_hashes"])

    def test_cli_publish_and_stdio_metadata_preserve_legacy_text(self):
        workboard_tests.MemoryWorkboardTests.install_cli(self)
        cli = [sys.executable, "-B", str(self.root / "bin/agent-memory-cli"), "workboard"]

        def handoff(action, *args, request=None):
            proc = subprocess.run([*cli, f"handoff-{action}", *args],
                                  input=json.dumps(request) if request else None,
                                  text=True, capture_output=True, check=True)
            return json.loads(proc.stdout)

        published = handoff("publish", self.task, "--entry", self.posted["entry_id"],
                            "--decision", "fixture-rule", "--recipient", "gemini")
        options = {"agent":"codex", "task_id":self.task, "project":self.project, "task":"release rule", "record_log":False}
        content = self.call("memory.context_pack", **options)
        self.assertTrue(content[0]["text"].startswith("# Agent Memory Context Pack"))
        self.assertEqual(json.loads(content[1]["text"])["content_sha256"], self.handoff.digest(content[0]["text"]))
        episode = self.call("memory.episodes_get", agent="codex", project=self.project, ref=self.ref)
        self.assertEqual(episode[0]["text"], self.output)
        self.assertEqual(json.loads(episode[1]["text"])["content_hash"], self.handoff.digest(self.output))
        wire = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "memory.handoff_read", "arguments": self.receiver(published),
        }}) + "\n"
        serve = [sys.executable, "-B", str(self.root / "bin/agent-memory-mcp"), "serve"]
        proc = subprocess.run(serve, input=wire, text=True, capture_output=True, check=True)
        delivery = json.loads(json.loads(proc.stdout)["result"]["content"][0]["text"])
        self.assertEqual(handoff("read", request=self.receiver(published)), delivery)
        receipt = handoff("ack", request=self.receiver(published, delivery_version=delivery["delivery_version"],
                                                       evidence_hashes=delivery["evidence_hashes"]))
        self.assertEqual(receipt["recipient"], "gemini")
        status = handoff("status", self.task)
        self.assertEqual(status["receipt"], receipt)
        self.assertNotIn("grant", status)
