from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import evaluate_memory_review_holdout as holdout


class MemoryReviewHoldoutTests(unittest.TestCase):
    def test_report_matches_fixed_holdout_and_recovers_known_misses(self):
        rows = holdout.evaluate()
        positive = [row for row in rows if row["condition"] == "positive"]
        self.assertEqual(len(positive), 24)
        self.assertEqual(len(rows) - len(positive), 10)
        self.assertEqual(holdout._checks(rows)["foreign"], 0)
        self.assertEqual(holdout._checks(rows)["version_unknown"], 4)
        known = [row for row in rows if row["condition"] == "regression"]
        self.assertEqual({row["id"] for row in known}, holdout.REGRESSION_IDS)
        self.assertTrue(all(holdout._position(row, "baseline") is None for row in known))
        self.assertTrue(all(holdout._position(row, "expanded") for row in known))
        self.assertGreater(sum(bool(holdout._position(row, "refined")) for row in positive),
                           sum(bool(holdout._position(row, "expanded")) for row in positive))
        self.assertEqual(
            holdout.render(rows) + "\n",
            (ROOT / "docs/memory-review-followup-acceptance.md").read_text(),
        )
