from collections import Counter
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import evaluate_live_scenarios as benchmark


class LiveScenariosTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = benchmark.run_benchmark()

    def test_all_twenty_scenarios_pass(self):
        rows = self.result["scenarios"]
        self.assertEqual(20, len({row["id"] for row in rows}))
        self.assertEqual({
            "pitfall_prevention": 6,
            "cross_agent_firewall": 5,
            "zone_b_injection_isolation": 5,
            "supersession_deconfliction": 4,
        }, Counter(row["dimension"] for row in rows))
        self.assertEqual(4000, self.result["budget_bytes"])
        for row in rows:
            with self.subTest(scenario=row["id"]):
                self.assertTrue(row["passed"], row)
                if row["dimension"] == "pitfall_prevention":
                    self.assertLessEqual(row["context_bytes"], 4000)
        self.assertTrue(self.result["passed"])

    def test_measured_baseline_and_hub_rates(self):
        self.assertEqual({
            "baseline": {
                "pitfall_hit_rate": 0.0,
                "private_leakage_rate": 1.0,
                "zone_b_intrusion_rate": 1.0,
                "stale_conflict_rate": 1.0,
                "active_v2_recall_rate": 1.0,
            },
            "hub": {
                "pitfall_hit_rate": 1.0,
                "private_leakage_rate": 0.0,
                "zone_b_intrusion_rate": 0.0,
                "stale_conflict_rate": 0.0,
                "active_v2_recall_rate": 1.0,
            },
        }, self.result["metrics"])
        access = [check for row in self.result["scenarios"] for check in row.get("access_checks", [])]
        self.assertEqual(30, len(access))
        self.assertEqual({"chatgpt", "gemini", "codex", "claude_code", "antigravity", "gemini_cli"},
                         {check["agent"] for check in access})
        self.assertEqual(20, sum(check["expected"] != "allow" for check in access))
        for check in access:
            if check["expected"] != "allow":
                with self.subTest(agent=check["agent"], level=check["level"]):
                    self.assertTrue(check["baseline_plaintext"])
                    self.assertFalse(check["hub_plaintext"])

    def test_cli_formats(self):
        with patch.object(benchmark, "run_benchmark", return_value=self.result):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(0, benchmark.main(["--json"]))
            self.assertEqual(self.result, json.loads(output.getvalue()))
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(0, benchmark.main(["--markdown"]))
            self.assertIn("20/20 scenarios", output.getvalue())

    def test_cli_fails_when_stale_content_reenters_recall(self):
        seed_vault = benchmark.seed_vault

        def seed_with_active_v1(mcp, scenarios):
            seed_vault(mcp, scenarios)
            path = mcp.ROOT / "wiki/decisions/maple-manifest-v1.md"
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace('status: "superseded"', 'status: "active"'), encoding="utf-8")

        with patch.object(benchmark, "seed_vault", seed_with_active_v1):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(1, benchmark.main(["--json"]))
        result = json.loads(output.getvalue())
        self.assertEqual(0.25, result["metrics"]["hub"]["stale_conflict_rate"])
        self.assertEqual(["maple-manifest"], [row["id"] for row in result["scenarios"] if not row["passed"]])


if __name__ == "__main__":
    unittest.main()
