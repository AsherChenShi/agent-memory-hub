"""Use real pack, policy, registry, event and monitor code with deterministic client I/O."""
import datetime as dt
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import memory_workspace
import memory_effects as effects
from memory_events import EVENTS
import memory_task as task


class TaskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name).resolve() / "audit"

        env = patch.dict(os.environ, AMH_V11="all")
        env.start()
        self.addCleanup(env.stop)
        self.vault = self.out/"vault"
        self.proofs = self.out/"proofs"
        self.mcp = task.load_mcp(self.vault)
        root = Path(__file__).resolve().parents[1]
        shutil.copytree(root / "policies", self.vault / "policies")
        policy = self.vault / "policies/agent-permissions.yaml"
        prefix, suffix = policy.read_text().split("  antigravity:", 1)
        policy.write_text(prefix + "  antigravity:" + suffix.replace(
            "cloud_processing: false", "cloud_processing: true", 1))
        cwd = self.out / "snapshot"
        cwd.mkdir()
        memory_workspace.register(self.vault, cwd, "snapshot", "fixture")
        note = self.vault / "projects/snapshot/rule.md"
        note.parent.mkdir(parents=True)
        meta = dict(id="backup-rule", title="Backup rule", type="project_rule", project="snapshot",
                    sensitivity="project-public", status="active", scope="project")
        note.write_text(self.mcp.markdown_with_frontmatter(meta, "Use backup flag --include-drafts."))
        self.spec = dict(project="snapshot", cwd=str(cwd), query="backup rule",
                         task="Give the backup_flag and the guide name.", memory=meta["id"],
                         source_revision=task.digest(note.read_bytes()),
                         adopt={"backup_flag": "--include-drafts"}, expect={"guide": "overview"})
        self.result = {**self.spec["adopt"], **self.spec["expect"]}
        self.challenges = []

    def run_case(self, *, agent="codex", artifact=None, applied=True, override=None, probe=True):
        def invoke(name, prompt):
            self.assertEqual(name, agent)
            self.assertNotIn(str(self.out), prompt)
            self.assertNotIn(self.spec["source_revision"], prompt)
            payload = json.loads(prompt.split("\n", 1)[1])
            self.assertEqual({"task", "memory", "receipt"}, set(payload))
            self.challenges.append(payload["receipt"])
            return json.dumps(dict(ack=override or payload["receipt"], applied=applied,
                                   artifact=artifact if artifact is not None else self.result)), {}
        return task.execute(self.mcp, self.proofs, agent, self.spec, probe=probe, invoke=invoke)

    def report(self):
        now = dt.datetime.now(effects.ZONE)
        return effects.measure(self.vault, now-dt.timedelta(hours=1), now+dt.timedelta(seconds=1),
                               proofs=self.proofs)

    def test_same_client_receipts_real_check_and_probe_isolation(self):
        for agent in ("codex", "antigravity"):
            r = self.run_case(agent=agent)
            self.assertTrue(r["adopted"] and r["passed"])
        with self.assertRaises(ValueError):
            self.run_case(probe=False)
        report = self.report()
        self.assertEqual((2, 2, 0, 0), (report["probes"]["server_output"], report["probes"]["passed"],
                         report["funnel"]["client_received"], report["funnel"]["task_passed"]))
        self.assertEqual(2, len(report["client_tasks"]))
        self.assertEqual(2, len(set(self.challenges)))
        self.assertFalse(report["faults"])
        for group in report["client_tasks"]:
            self.assertEqual(1, group["behavior_verified"])
            self.assertEqual(1, group["adopted_and_passed"])
        raw = b" ".join(p.read_bytes() for p in self.proofs.rglob("*") if p.is_file())
        for private in (self.spec["task"], *self.spec["adopt"].values(), *self.challenges, str(self.out)):
            self.assertNotIn(private.encode(), raw)
        self.assertEqual(["received", "adopted", "outcome"] * 2,
                         [json.loads(line)["stage"] for line in (self.proofs/EVENTS).read_bytes().splitlines()])

    def test_answer_alone_replay_and_claim_alone_do_not_count(self):
        self.run_case(applied=False)
        self.run_case(override=self.challenges[0])
        self.run_case(artifact=dict(self.result, backup_flag="wrong"))
        g, = self.report()["client_tasks"]
        self.assertEqual((3, 2, 2, 0, 3), tuple(g[k] for k in
                         ("tasks", "received", "claimed", "behavior_verified", "passed")))
        self.assertEqual(0, self.report()["probes"]["used"])

    def test_failed_task_is_not_failed_adoption(self):
        self.run_case(artifact=dict(self.result, guide="wrong"))
        self.run_case(artifact={"unrequested": "extra"})
        data = effects.run(self.vault, self.out/"monitor", now=dt.datetime.now(effects.ZONE),
                           proofs=self.proofs)
        g, = data["window"]["client_tasks"]
        self.assertEqual((1, 2, 0), (g["behavior_verified"], g["failed"], g["adopted_and_passed"]))
        self.assertEqual(1, data["window"]["probes"]["failed"])
        self.assertIn("task_failed", data["alerts"])

    def test_invalid_response_timeout_and_no_false_natural_pack(self):
        def timeout(*_):
            raise subprocess.TimeoutExpired("client", 1)
        for fake, status in ((timeout, "timeout"),
                             (lambda *_: ('{"ack":"a","ack":"b","applied":true,"artifact":{}}', {}), "malformed"),
                             (lambda *_: ("plain text", {}), "malformed")):
            r = task.execute(self.mcp, self.proofs, "codex", self.spec, invoke=fake)
            self.assertEqual(status, r["status"])
        data = self.report()
        self.assertFalse((self.proofs/EVENTS).exists())
        self.assertEqual(0, data["funnel"]["server_output"])
        self.assertEqual(3, data["probes"]["server_output"])
        self.assertEqual(3, data["client_tasks"][0]["outcome_unknown"])

    def test_revision_change_before_and_during_inference(self):
        note = self.vault/"projects/snapshot/rule.md"
        def stale(_, prompt):
            note.write_text(note.read_text() + "changed")
            return "{}", {}
        r = task.execute(self.mcp, self.proofs, "codex", self.spec, invoke=stale)
        self.assertEqual("stale", r["status"])
        self.assertEqual("blocked", self.run_case()["status"])
        self.assertFalse(self.challenges)
        self.assertFalse((self.proofs/EVENTS).exists())

    def test_policy_scope_and_sensitive_input_fail_before_invoke(self):
        policy = self.vault/"policies/agent-permissions.yaml"
        policy.write_text(policy.read_text().replace("cloud_processing: true", "cloud_processing: false"))
        with self.assertRaises(ValueError):
            self.run_case(agent="antigravity")
        for changes in (dict(task="https://example.org"), dict(task=self.result["backup_flag"]),
                        dict(adopt={"guide": "backup"}), dict(expect={}), dict(command="tool")):
            with self.assertRaises(ValueError):
                task.contract(dict(self.spec, **changes))
        with self.assertRaises(ValueError):
            task.root_for(self.vault/"proofs", self.vault)
        with self.assertRaises(ValueError):
            task.parse(b'{"x":2,"x":3}')
        self.assertFalse(self.challenges)

    def test_workspace_conflict_and_reference_are_never_forwarded(self):
        with self.assertRaises(ValueError):
            task.execute(self.mcp, self.proofs, "codex", dict(self.spec, cwd=str(self.out/"receipt")),
                         invoke=lambda *_: self.fail("unauthorized call"))
        note = self.vault/"projects/snapshot/rule.md"
        note.write_text(note.read_text().replace("project-public", "local-private"))
        self.spec.update(source_revision=task.digest(note.read_bytes()))
        self.assertEqual("blocked", self.run_case()["status"])
        self.assertFalse(self.challenges)

    def test_tamper_is_quarantined(self):
        r = self.run_case()
        path = task.result_path(self.proofs, r["task_id"])
        record = json.loads(path.read_bytes())
        record["artifact"] = "f" * 64
        path.write_text(json.dumps(record))
        report = self.report()
        self.assertEqual(1, report["faults"]["invalid_receipts"])
        self.assertEqual(1, report["quarantined_packs"])
        self.assertEqual(0, report["probes"]["passed"])
        self.assertEqual(0, report["funnel"]["server_output"])
        self.assertNotIn("client_tasks", report)

    def test_relative_proof_directory_in_standalone_monitor(self):
        self.run_case()
        report = effects.measure(self.vault, dt.datetime.now(effects.ZONE)-dt.timedelta(days=1),
                                 dt.datetime.now(effects.ZONE)+dt.timedelta(seconds=1),
                                 proofs=Path(os.path.relpath(self.proofs)))
        self.assertEqual(1, report["client_tasks"][0]["behavior_verified"])
        self.assertFalse(report["faults"])

    def test_missing_object_and_digest_rejection(self):
        r = self.run_case()
        path = task.result_path(self.proofs, r["task_id"])
        path.unlink()
        self.assertEqual(1, self.report()["quarantined_packs"])
        with self.assertRaises(ValueError):
            task.result_path(self.proofs, "../unexpected")

    def test_late_failure_without_adoption_alerts_only_once(self):
        directory = self.out/"race"
        def turn(_, prompt):
            first = effects.run(self.vault, directory, now=dt.datetime.now(effects.ZONE), proofs=self.proofs)
            self.assertNotIn("task_missing_receipt", first["alerts"])
            self.assertEqual(1, first["window"]["client_tasks"][0]["unknown"])
            return json.dumps(dict(ack="wrong", applied=False, artifact={})), {}
        task.execute(self.mcp, self.proofs, "codex", self.spec, invoke=turn)
        now = dt.datetime.now(effects.ZONE) + dt.timedelta(seconds=1)
        second = effects.run(self.vault, directory, now=now, proofs=self.proofs)
        self.assertIn("task_missing_receipt", second["alerts"])
        self.assertIn("task_failed", second["alerts"])
        third = effects.run(self.vault, directory, now=now+dt.timedelta(seconds=1), proofs=self.proofs)
        self.assertNotIn("task_failed", third["alerts"])
        self.assertNotIn("task_missing_receipt", third["alerts"])
        self.assertEqual(1, third["window"]["client_tasks"][0]["failed"])
        (self.proofs/"logs/completed.ndjson").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "task evidence prefix changed"):
            effects.run(self.vault, directory, now=now+dt.timedelta(seconds=2), proofs=self.proofs)

    def test_tamper_unadopted_and_malformed_unicode(self):
        r = self.run_case(applied=False, artifact={"leak": "unexpected"})
        self.assertIsNone(r["artifact"])
        path = task.result_path(self.proofs, r["task_id"])
        record = json.loads(path.read_bytes())
        record.update(observed_result=record["expected_result"], fields_match=True, passed=True)
        path.write_text(json.dumps(record))
        self.assertEqual(1, self.report()["quarantined_packs"])
        r = task.execute(self.mcp, self.proofs, "codex", self.spec, invoke=lambda *_:
                         (r'{"ack":"\ud800","applied":true,"artifact":{}}', {}))
        self.assertEqual("malformed", r["status"])

    def test_warning_stops_before_client(self):
        original = self.mcp.context_pack
        def conflict(args):
            p = original(args)
            p["content"] += "\n  [CONFLICT: peer]"
            return p
        with patch.object(self.mcp, "context_pack", conflict):
            self.assertEqual("blocked", self.run_case()["status"])
        self.assertFalse(self.challenges)

    def test_unsealed_grace_replay_and_alert(self):
        self.run_case()
        (self.proofs/"logs/completed.ndjson").write_bytes(b"")
        now = dt.datetime.now(effects.ZONE) + dt.timedelta(seconds=1)
        def monitor(seconds):
            return effects.run(self.vault, self.out/"unsealed", now=now+dt.timedelta(seconds=seconds),
                               proofs=self.proofs)
        first = monitor(0)
        self.assertNotIn("task_unsealed", first["alerts"])
        self.assertEqual(0, first["window"]["probes"]["passed"])
        self.assertIn("task_unsealed", monitor(301)["alerts"])
        self.assertNotIn("task_unsealed", monitor(302)["alerts"])
        path = self.proofs/EVENTS
        row = json.loads(path.read_bytes().splitlines()[0])
        row["receipt_hash"] = "0"*64
        path.write_text(json.dumps(row)+"\n")
        self.assertEqual(1, self.report()["faults"]["invalid_receipts"])

    def test_model_override_only_applies_to_canary(self):
        with patch.dict(os.environ, AMH_CODEX_MODEL="fixture"), patch.object(
                task.native, "invoke_native", return_value=("invalid", {})) as invoke:
            for override in (None, "cli-choice"):
                task.execute(self.mcp, self.proofs, "codex", self.spec, model=override)
                self.assertEqual(override or "fixture", invoke.call_args.kwargs["model"])
