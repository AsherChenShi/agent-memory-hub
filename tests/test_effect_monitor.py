"""Local, synthetic usage probe. Never open a personal vault."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import test_upgrade_v1 as fixtures
from test_memory_foundation import ROOT
from unittest.mock import patch
import sys
sys.path.insert(0, str(ROOT/"scripts"))
import memory_effects as effects


class MonitorTests(unittest.TestCase):
    setUp = fixtures.Upgrade.setUp
    rule = fixtures.Upgrade.rule

    def make(self):
        self.rule()
        args=dict(self.args,record_log=True,agent="codex",session_key="test-session")
        result=self.m.context_pack(args)
        self.assertEqual(["tool"],result["source_ids"])
        return result

    def measure(self,proofs=None):
        end=dt.datetime.now(effects.ZONE)+dt.timedelta(seconds=1)
        return effects.measure(self.root,end-dt.timedelta(days=7),end,proofs=proofs)

    def test_verified_ticket_and_usage_are_different(self):
        p=self.make()
        a=self.measure()
        self.assertEqual((1,1,0,1),tuple(a[k] for k in ("packs","matched_service_logs","delivery_confirmed","outcome_unknown")))
        self.m.submit_feedback(dict(agent="codex",session_key="test-session",project="demo",id="tool",
                                    verdict="helpful",recall_id=p["recall_id"],
                                    evidence="The project rule was verified against the local test."))
        b=self.measure()
        self.assertEqual((1,1,0),tuple(b[k] for k in ("delivery_confirmed","linked_helpful_packs","used_with_proof")))
        self.assertIsNone(b["success_rate"])
        self.assertEqual(0, b["conflict_status_unknown"])
        self.assertEqual(0, b["packs_with_conflict_warning"])
        self.assertNotIn(p["recall_id"], (self.root/"logs/packs.ndjson").read_text())

    def test_explicit_result_proof_and_tamper(self):
        p=self.make()
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp).resolve()
            def save(obj):
                raw=json.dumps(obj).encode()
                key=hashlib.sha256(raw).hexdigest()
                (folder/key).write_bytes(raw)
                return key
            received={"tool":p["items"][0]["revision"]}
            row=dict(pack_id=p["pack_id"],recipient="codex",received=received)
            row["receipt_hash"]=save(row)
            proof=dict(receipt_hash=row["receipt_hash"],used=received,success=False,check="isolated test failure")
            row.update(proof,result_hash=save(proof))
            path=folder/"receipts.jsonl"
            path.write_text((json.dumps(row)+"\n")*2)
            report=self.measure(folder)
            self.assertEqual((0.0,1,1,0),tuple(report[k] for k in ("success_rate","failed","used_with_proof","outcome_unknown")))
            (folder/row["result_hash"]).write_text("{}")
            report=self.measure(folder)
            self.assertIsNone(report["success_rate"])
            self.assertEqual(1,report["faults"]["invalid_receipts"])
            path.write_text(json.dumps(dict(row,recipient="unexpected")))
            self.assertEqual(1,self.measure(folder)["faults"]["invalid_receipts"])

    def test_denied_data_stays_local_and_repeat_is_idempotent(self):
        p=self.make()
        log=self.root/"logs/packs.ndjson"
        row=json.loads(log.read_text())
        for field in ("delivery_items","session_key","rules_incomplete","feedback_handle_hash","conflict_warnings"):
            row.pop(field,None)
        row.update(task="NEVER_COPY_TASK",agent="PRIVATE_AGENT",project="PRIVATE_PROJECT")
        log.write_text((json.dumps(row)+"\n")*2+json.dumps(dict(row,pack_id="worker",delegation_jti="worker"))+"\n")
        snapshots={path:path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"safe"
            now=dt.datetime.now(effects.ZONE)+dt.timedelta(seconds=1)
            with self.assertRaises(ValueError):
                effects.run(self.root,self.root/"logs",now=now)
            first=effects.run(self.root,out,now=now)
            self.assertEqual(first,effects.run(self.root,out,now=now))
            self.assertEqual(0,effects.run(self.root,out,now=now+dt.timedelta(minutes=1))["since_last_check"]["packs"])
            self.assertEqual(1,first["window"]["packs"])
            self.assertEqual(1,first["window"]["delivery_unknown"])
            self.assertEqual(1,first["window"]["rules_unknown"])
            self.assertEqual(1,first["window"]["conflict_status_unknown"])
            for file in out.glob("*.json"):
                self.assertEqual(0,file.stat().st_mode&0o077)
                for secret in ("PRIVATE_AGENT","PRIVATE_PROJECT","NEVER_COPY_TASK",p["pack_id"]):
                    self.assertNotIn(secret,file.read_text())
            self.assertEqual(snapshots,{path:path.read_bytes() for path in self.root.rglob("*") if path.is_file()})

    def test_malformed_duplicates_and_symlink(self):
        self.make()
        path=self.root/"logs/packs.ndjson"
        row=json.loads(path.read_text())
        path.write_text(path.read_text()+json.dumps(dict(row,agent="other"))+"\n{")
        data=self.measure()
        self.assertEqual(0,data["packs"])
        self.assertEqual({"invalid_rows":1,"conflicting_pack_ids":1},data["faults"])
        path.unlink()
        path.symlink_to(self.root/"logs/recalls.jsonl")
        with self.assertRaises(ValueError):
            self.measure()

    def test_handoff_receipt_checks_and_expiry(self):
        self.make()
        path=self.root/effects.DIRECTORY/"handoffs/demo.json"
        path.parent.mkdir(parents=True,exist_ok=True)
        now=dt.datetime.now(effects.ZONE)
        def ago(n):
            return (now-dt.timedelta(minutes=n)).isoformat()
        receipt=dict(task_id="task",recipient="workbuddy",delivery_version="1"*64,
                     evidence_hashes={"e":"0"*64})
        record=dict(receipt,published_at=ago(6),expires_at=ago(1),delivered_at=ago(5))
        path.write_text(json.dumps(record))
        self.assertEqual(1,self.measure()["handoffs"]["expired_without_ack"])
        record["receipt"]=dict(receipt,acknowledged_at=ago(3))
        path.write_text(json.dumps(record))
        self.assertEqual(1,self.measure()["handoffs"]["acknowledged"])
        record["receipt"]["recipient"]="wrong"
        path.write_text(json.dumps(record))
        self.assertEqual(1,self.measure()["faults"]["invalid_handoffs"])

    def test_legacy_client_probe_and_live_results_stay_separate(self):
        import memory_receipt
        p = self.make()
        path = self.root/"logs/packs.ndjson"
        entry = json.loads(path.read_text())
        entry.pop("delivery_items")
        entry.pop("feedback_handle_hash")
        path.write_text(json.dumps(entry) + "\n")
        got = {"tool": entry["source_hashes"]["tool"]["hash"]}
        msg = dict(pack_id=p["pack_id"], recipient="codex", received=got,
                   used=got, exit_code=0, check="nli.health", probe=True)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/"proofs"
            with self.assertRaises(ValueError):
                memory_receipt.save(self.root, folder, dict(msg, received={"tool": "0"*64}))
            with self.assertRaises(ValueError):
                memory_receipt.save(self.root, folder, dict(msg, exit_code=False))
            with self.assertRaises(ValueError):
                memory_receipt.save(self.root, folder, dict(msg, check="free form text"))
            self.assertEqual("recorded", memory_receipt.save(self.root, folder, msg))
            self.assertEqual("unchanged", memory_receipt.save(self.root, folder, msg))
            with self.assertRaises(ValueError):
                memory_receipt.save(self.root, folder, dict(msg, probe=False))
            a = self.measure(folder)
            self.assertEqual((1, 1, 0, 0), tuple(a[k] for k in (
                "with_legacy_hashes", "delivery_confirmed", "passed", "outcome_unknown")))
            self.assertEqual(1, a["probes"]["passed"])
            self.assertIsNone(a["success_rate"])
            entry["pack_reference_ids"] = ["tool"]
            path.write_text(json.dumps(entry) + "\n")
            self.assertEqual(1, self.measure(folder)["faults"]["invalid_receipts"])

    def test_delayed_failure_and_new_alert(self):
        import memory_receipt
        p = self.make()
        got = {"tool": p["items"][0]["revision"]}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"out"
            proofs = out/"proofs"
            now = dt.datetime.now(effects.ZONE) + dt.timedelta(seconds=1)
            effects.run(self.root, out, now=now, proofs=proofs)
            msg = dict(pack_id=p["pack_id"], recipient="codex", received=got,
                       used=got, exit_code=7, check="build")
            memory_receipt.save(self.root, proofs, msg)
            report = effects.run(self.root, out, now=now+dt.timedelta(hours=2), proofs=proofs)
            self.assertEqual(0, report["since_last_check"]["packs"])
            self.assertEqual(0.0, report["window"]["success_rate"])
            self.assertIn("failed", report["alerts"])
            self.assertIn("first_judged_outcome", report["alerts"])
            self.assertEqual([],effects.run(
                self.root, out, now=now+dt.timedelta(hours=3), proofs=proofs)["alerts"])

    def test_five_stage_funnel_excludes_probes_and_tracks_budget_starvation(self):
        import memory_receipt
        p = self.make()
        path = self.root / "logs/packs.ndjson"
        first = json.loads(path.read_text().strip())
        starved = dict(
            first,
            pack_id="ctx_starved_0001",
            source_ids=[],
            delivery_items=[],
            filtered_summary={"budget_omitted_count": 3},
        )
        path.write_text(json.dumps(first) + "\n" + json.dumps(starved) + "\n")
        got = {"tool": p["items"][0]["revision"]}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            out.mkdir(mode=0o700)
            proofs = out / "proofs"
            memory_receipt.save(
                self.root, proofs,
                dict(pack_id=p["pack_id"], recipient="codex", received=got,
                     used=got, exit_code=0, check="probe.ok", probe=True),
            )
            now = dt.datetime.now(effects.ZONE) + dt.timedelta(seconds=1)
            report = effects.run(self.root, out, now=now, proofs=proofs)
            win = report["window"]
            self.assertEqual(1, win["packs_empty_after_budget_omission"])
            self.assertEqual(3, win["budget_omitted_total"])
            self.assertIn("budget_starved", report["alerts"])
            funnel = win["funnel"]
            # Probe pack is excluded from natural funnel counts.
            self.assertEqual(1, funnel["server_output"])
            self.assertEqual(0, funnel["server_output_with_sources"])
            self.assertEqual(0, funnel["client_received"])
            self.assertEqual(1, funnel["client_received_unknown"])
            self.assertEqual(0, funnel["agent_adopted"])
            self.assertEqual(1, funnel["agent_adoption_unknown"])
            self.assertEqual(0, funnel["task_passed"])
            self.assertEqual(0, funnel["task_failed"])
            self.assertEqual(1, funnel["task_outcome_unknown"])
            self.assertEqual("unknown", funnel["memory_net_benefit"])

    def test_tight_budget_uses_compact_reference_before_dropping_non_rule_memory(self):
        long_note = self.root / "wiki/nodes/long-decision.md"
        long_note.parent.mkdir(parents=True, exist_ok=True)
        long_body = "# Long Decision\n\n" + ("Detailed architecture rationale sentence. " * 60)
        long_note.write_text(self.m.markdown_with_frontmatter(
            dict(
                id="long_dec",
                title="Long Decision",
                type="decision",
                project="demo",
                scope="project",
                sensitivity="project-public",
                authority_level="accepted_decision",
                status="active",
                summary="Architecture rationale " * 40,
            ),
            long_body,
        ))
        self.m.refresh_index()
        pack = self.m.context_pack(dict(
            self.args,
            task="architecture rationale long decision",
            budget_tokens=1100,
            record_log=False,
            agent="codex",
        ))
        self.assertIn("long_dec", pack["source_ids"])
        self.assertIn("compact reference: full summary omitted for budget", pack["content"])
        self.assertLessEqual(pack["estimated_tokens"], 1100)
