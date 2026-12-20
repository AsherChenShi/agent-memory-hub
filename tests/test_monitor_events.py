"""Synthetic client and monitor regressions. All state lives in fresh temporary directories."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import memory_effects as effects
import memory_receipt as receipts

HOUR = dt.timedelta(hours=1)
DAY = dt.timedelta(days=1)
REV = {"example": "1" * 64}
TASK = "synthetic-private-task"


class MonitorEvents(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.out, self.proofs = (self.root / p for p in ("vault", "out", "proofs"))
        self.logs = self.vault / "logs"
        self.logs.mkdir(parents=True)
        self.now = dt.datetime(2026, 12, 13, 10, tzinfo=effects.ZONE)

    def pack(self, key, age=HOUR, agent="codex", **kwargs):
        row = dict(pack_id=key, agent=agent, source_ids=["example"], project="demo",
                   pack_allowed_ids=["example"], estimated_tokens=345, session_key="shared",
                   created_at=(self.now-age).isoformat(),
                   delivery_items=[dict(id="example", revision=REV["example"])],
                   feedback_handle_hash=hashlib.sha256(key.encode()).hexdigest())
        with (self.logs / "packs.ndjson").open("a") as out:
            out.write(json.dumps(dict(row, **kwargs)) + "\n")

    def send(self, key, code=None, **kwargs):
        msg = dict(pack_id=key, recipient="codex", received=REV)
        if code is not None:
            msg.update(check="build", used=REV, exit_code=code)
        return receipts.save(self.vault, self.proofs, dict(msg, **kwargs))

    def report(self, delay=dt.timedelta()):
        return effects.run(self.vault, self.out, now=self.now+delay, proofs=self.proofs)

    def feedback(self, key, verdict, age):
        event = dict(actor_kind="agent", agent="codex", session_key="shared",
                     signal_source="agent_verified", memory_id="example", recall_handle=key,
                     verdict=verdict, evidence="Observed in a controlled check",
                     created_at=(self.now-age).isoformat())
        with (self.logs / "feedback.jsonl").open("a") as out:
            out.write(json.dumps(event) + "\n")

    def test_m1_stages_replay_and_conflicts(self):
        self.pack("x")
        self.assertEqual(self.send("x"), "recorded")
        self.assertEqual(self.send("x", used=REV), "recorded")
        self.assertEqual(self.send("x", 1), "recorded")
        for fields in ({}, {"used": REV}, {"code": 1}):
            self.assertEqual(self.send("x", **fields), "unchanged")
        for fields in (dict(code=0), dict(recipient="other"), dict(used={"example": "2"*64}),
                       dict(received={"example": "2"*64}), dict(probe=True), dict(task_id="other")):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.send("x", **fields)
        events = [json.loads(s) for s in (self.proofs / "events.v2.jsonl").read_text().splitlines()]
        self.assertEqual(["received", "adopted", "outcome"], [e["stage"] for e in events])
        self.assertEqual(events[0]["event_id"], events[1]["previous_hash"])
        self.assertEqual(events[1]["event_id"], events[2]["previous_hash"])
        data = self.report()["window"]
        self.assertEqual([1, 1, 1], [data[k] for k in ("delivery_confirmed", "used_with_proof", "failed")])

    def test_m1_legacy_prefix_read_only_and_terminal_before_delivery(self):
        for key in ("x", "y"):
            self.pack(key)
        self.proofs.mkdir(mode=0o700)
        legacy = self.proofs / "receipts.jsonl"
        row = dict(pack_id="x", recipient="codex", received=REV)
        body = json.dumps(row).encode()
        row["receipt_hash"] = hashlib.sha256(body).hexdigest()
        (self.proofs / row["receipt_hash"]).write_bytes(body)
        legacy.write_text(json.dumps(row)+"\n")
        original = legacy.read_bytes()
        self.send("x", 1)
        self.send("y", 0)
        self.assertEqual("unchanged", self.send("y"))
        self.assertEqual("unchanged", self.send("y", used=REV))
        self.assertEqual(original, legacy.read_bytes())
        data = self.report()["window"]
        self.assertEqual((1, 1, 2), (data["passed"], data["failed"], data["delivery_confirmed"]))

    def test_m2_same_session_without_task_ids_keeps_task_results_unknown(self):
        for key in ("x", "y"):
            self.pack(key)
            self.send(key, 0)
        data = self.report()
        f = data["window"]["funnel"]
        self.assertEqual((2, 0, 2), (f["client_received"], f["task_passed"], f["task_outcome_unknown"]))
        self.assertIsNone(f["task_success_rate"])
        self.assertEqual(data["status"], "no_judged_outcomes")
        self.assertEqual(f["memory_net_benefit"], "unknown")

    def test_m2_one_task_many_packs_failure_retry_and_late_first_attempt(self):
        for key in ("x", "y", "z"):
            self.pack(key)
        self.send("x", 1, task_id=TASK, attempt_id=1)
        self.assertEqual(1, self.report()["window"]["funnel"]["task_failed"])
        self.send("x", 0, task_id=TASK, attempt_id=2)
        self.send("y", 0, task_id=TASK, attempt_id=2)
        self.send("z", 1, task_id=TASK, attempt_id=1)
        data = self.report(HOUR)
        f = data["window"]["funnel"]
        self.assertEqual((3, 1, 0, 0), tuple(f[k] for k in (
            "client_received", "task_passed", "task_failed", "task_outcome_unknown")))
        self.assertEqual((2, 1, 1), (f["attempts"], f["retried_tasks"], f["recovered_tasks"]))
        self.assertEqual(1.0, f["task_success_rate"])
        self.assertEqual("unknown", f["memory_net_benefit"])
        self.assertNotIn(TASK, json.dumps(data))
        for fields in (dict(attempt_id=2), dict(task_id=TASK, attempt_id=True),
                       dict(task_id=TASK, attempt_id=0), dict(task_id=" ")):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.send("z", 0, **fields)

    def test_m2_conflicting_evidence_same_attempt_does_not_claim_success(self):
        for key, code in (("x", 0), ("y", 1)):
            self.pack(key)
            self.send(key, code, task_id=TASK)
        data = self.report()["window"]
        f = data["funnel"]
        self.assertEqual((0, 0, 1), (f["task_passed"], f["task_failed"], f["task_outcome_unknown"]))
        self.assertEqual(1, data["faults"]["conflicting_attempts"])

    def test_m3_late_failure_replaces_expired_failure_and_survives_publish_retry(self):
        self.pack("x")
        self.pack("old", 7*DAY-HOUR)
        self.pack("ancient", 10*DAY)
        self.send("old", 1)
        self.assertEqual(1, self.report()["window"]["failed"])
        self.send("x", 1)
        write = effects.private_write

        def interrupted(path, *args, **kwargs):
            if path.name == "latest.json":
                raise OSError("interrupted before commit")
            return write(path, *args, **kwargs)

        with patch.object(effects, "private_write", interrupted), self.assertRaises(OSError):
            self.report(DAY)
        second = self.report(DAY)
        self.assertEqual(1, second["window"]["failed"])
        self.assertEqual(1, second["since_last_check"]["failed"])
        self.assertIn("failed", second["alerts"])
        self.assertEqual(second, self.report(DAY))
        self.assertNotIn("failed", self.report(DAY+HOUR)["alerts"])
        self.send("ancient", 1)
        self.assertIn("failed", self.report(2*DAY)["alerts"])
        self.assertEqual("unchanged", self.send("ancient", 1))
        self.assertNotIn("failed", self.report(2*DAY+HOUR)["alerts"])

    def test_m4_probe_feedback_and_alerts_are_isolated_even_across_windows(self):
        self.pack("probe", conflict_warnings=8, rules_incomplete=True,
                  filtered_summary={"budget_omitted_count": 3})
        self.send("probe", 1, probe=True, task_id=TASK)
        self.feedback("probe", "misleading", HOUR/2)
        self.feedback("probe", "followup_get", HOUR/2)
        first = self.report()
        data = first["window"]
        self.assertEqual(["probe_failed"], first["alerts"])
        self.assertEqual((0, 0, 0), (data["misleading_events"], data["followup_gets"], data["bytes_samples"]))
        self.assertEqual(0, data["funnel"]["server_output"])
        self.assertEqual(1, data["probes"]["misleading_events"])
        self.feedback("probe", "misleading", -HOUR/2)
        self.assertEqual([], self.report(HOUR)["alerts"])
        self.feedback("probe", "misleading", -8*DAY)
        self.assertEqual([], self.report(8*DAY+HOUR)["alerts"])

    def test_m4_invalid_group_is_quarantined_without_hiding_real_feedback(self):
        self.pack("probe")
        self.pack("natural")
        self.send("probe", 0, probe=True)
        path = self.proofs / "events.v2.jsonl"
        row = json.loads(path.read_text())
        row["probe"] = False
        path.write_text(json.dumps(row)+"\n")
        self.feedback("probe", "misleading", HOUR/2)
        self.feedback("natural", "misleading", HOUR/2)
        report = self.report()
        data = report["window"]
        self.assertEqual(1, data["faults"]["invalid_receipts"])
        self.assertEqual(1, data["funnel"]["server_output"])
        self.assertEqual(1, data["misleading_events"])
        self.assertIn("misleading_events", report["alerts"])

    def test_m3_partial_evidence_stays_pending_and_replays_once_after_recovery(self):
        self.pack("x")
        self.report()
        self.send("x", 1)
        journal = self.proofs / "events.v2.jsonl"
        row = json.loads(journal.read_text())
        artifact = self.proofs / row["result_hash"]
        raw = artifact.read_bytes()
        artifact.unlink()
        invalid = self.report(HOUR)
        self.assertEqual(1, invalid["window"]["quarantined_packs"])
        self.assertNotIn("failed", invalid["alerts"])
        artifact.write_bytes(raw)
        self.assertIn("failed", self.report(2*HOUR)["alerts"])
        with journal.open("a") as out:
            out.write(json.dumps(row)+"\n")
        self.assertNotIn("failed", self.report(3*HOUR)["alerts"])
        committed = (self.out / "latest.json").read_bytes()
        journal.write_text("")
        with self.assertRaises(ValueError):
            self.report(4*HOUR)
        self.assertEqual(committed, (self.out / "latest.json").read_bytes())

    def test_m3_retried_failure_is_an_arrival_even_if_latest_attempt_passes(self):
        self.pack("x")
        self.report()
        self.send("x", 1, task_id=TASK, attempt_id=1)
        self.send("x", 0, task_id=TASK, attempt_id=2)
        report = self.report(HOUR)
        self.assertEqual(1, report["window"]["funnel"]["task_passed"])
        self.assertEqual(0, report["window"]["failed"])
        self.assertEqual(1, report["since_last_check"]["failed"])
        self.assertIn("failed", report["alerts"])
        self.assertNotIn("failed", self.report(2*HOUR)["alerts"])

    def test_m4_ticketless_telemetry_cannot_be_attributed_to_natural_pack(self):
        self.pack("probe")
        self.send("probe", probe=True)
        self.pack("ordinary")
        event = dict(actor_kind="telemetry", agent="codex", session_key="shared",
                     signal_source="followup_get", memory_id="example",
                     verdict="followup_get", created_at=(self.now-HOUR/2).isoformat())
        (self.logs / "feedback.jsonl").write_text(json.dumps(event)+"\n")
        data = self.report()["window"]
        self.assertEqual(0, data["followup_gets"])
        self.assertEqual(0, data["probes"]["followup_gets"])
        self.assertEqual(1, data["unattributed_feedback"])

    def test_m4_legacy_unverified_result_cannot_reclassify_delivery_as_probe(self):
        self.pack("x")
        self.proofs.mkdir(mode=0o700)
        row = dict(pack_id="x", recipient="codex", received=REV)
        body = json.dumps(row).encode()
        row["receipt_hash"] = hashlib.sha256(body).hexdigest()
        (self.proofs / row["receipt_hash"]).write_bytes(body)
        row.update(probe=True, result_hash="2"*64)
        (self.proofs / "receipts.jsonl").write_text(json.dumps(row)+"\n")
        data = self.report()["window"]
        self.assertEqual(1, data["quarantined_packs"])
        self.assertEqual(0, data["probes"]["delivered"])

    def test_m4_earlier_probe_does_not_hide_unrelated_future_feedback(self):
        self.pack("old-probe", 9*DAY)
        self.send("old-probe", probe=True)
        self.pack("normal", session_key="new")
        row = dict(actor_kind="agent", agent="codex", session_key="new",
                   signal_source="agent_verified", memory_id="example", verdict="misleading",
                   created_at=(self.now-HOUR/2).isoformat())
        (self.logs / "feedback.jsonl").write_text(json.dumps(row)+"\n")
        report = self.report()
        self.assertIn("misleading_events", report["alerts"])
        self.assertEqual(0, report["window"]["linked_misleading_packs"])

    def test_synthetic_client_cli_for_two_recipients(self):
        now = dt.datetime.now(effects.ZONE)
        self.now = now
        for client in ("codex", "antigravity"):
            for suffix, code in (("pass", 0), ("fail", 7), ("unused", None)):
                key = client + suffix
                self.pack(key, agent=client)
                msg = dict(pack_id=key, recipient=client, received=REV, task_id=key, probe=True)
                if code is not None:
                    msg.update(used=REV, check="build", exit_code=code)
                proc = subprocess.run([sys.executable, "-B", str(SCRIPTS/"memory_receipt.py"),
                                       "--vault", self.vault, "--proofs", self.proofs],
                                      input=json.dumps(msg), text=True, capture_output=True)
                self.assertEqual(0, proc.returncode, proc.stderr)
        output = subprocess.check_output([sys.executable, "-B", str(SCRIPTS/"memory_effects.py"),
                                          "--vault", self.vault, "--proofs", self.proofs, "--out", self.out])
        data = json.loads(output)["window"]
        self.assertEqual((6, 4, 2, 2), tuple(data["probes"][k] for k in (
            "delivered", "used", "passed", "failed")))
        self.assertEqual(0, data["funnel"]["server_output"])
