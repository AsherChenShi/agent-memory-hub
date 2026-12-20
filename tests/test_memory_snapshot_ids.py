"""Timestamped references must not mask other secrets in the same proposal."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_upgrade_v1 as fixtures
sys.path.insert(0, str(fixtures.ROOT / "scripts"))
import secret_scan


class SnapshotIds(unittest.TestCase):
    setUp = fixtures.Upgrade.setUp
    rule = fixtures.Upgrade.rule

    def test_only_complete_identifiers_are_exempt(self):
        for prefix in ("prop", "src", "pack", "rc"):
            for size in (8, 16, 32):
                value = prefix + "_20261218T000649_" + ("ae4b2ba2e7af137a" * 2)[:size]
                self.assertEqual([], secret_scan.scan_text(f'token = "{value}"'))
        for invalid in ("X" + value, value + "a", value[:-1] + "g", value.replace("T", "t"),
                        "rc_" + "abcdef12" * 3 + "_" + "abcd1234567890ef" * 2):
            self.assertTrue(secret_scan.scan_text(f'token = "{invalid}"', include_entropy=False))

    def test_snapshot_with_review_and_den_scans_each_assignment(self):
        lines = [f'token = "prop_20261218T000649_ae4b2ba2e7af13{i:02x}"' for i in range(12)]
        body = "\n".join(lines)
        self.assertEqual([], secret_scan.scan_text(body, include_entropy=False))
        proposal = self.rule(body, "pending", "inbox/proposals", status="proposed")
        clean = proposal.read_text()
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder).resolve() / "snapshot"
            args = [sys.executable, str(fixtures.ROOT / "scripts/memory_snapshot.py"), "create",
                    str(self.root), str(target), "--with-review-and-den"]
            subprocess.run(args, check=True, capture_output=True)
            manifest = json.loads((target / "manifest.json").read_text())
            self.assertIn("inbox/proposals/pending.md", manifest["files"])
            args[-2] += "-blocked"
            for key in ("api_key", "password", "token"):
                mixed = lines[0] + f' {key}="' + "aB7xQ2" + "9Z3cY8LmNp4R" + '"'
                hits = secret_scan.scan_text(mixed, include_entropy=False)
                self.assertEqual(["assignment"], [h["rule"] for h in hits])
                proposal.write_text(clean + "\n" + mixed)
                result = subprocess.run(args, text=True, capture_output=True)
                self.assertNotEqual(0, result.returncode)
                self.assertIn("potential credential", result.stderr)
                self.assertFalse(Path(args[-2]).exists())
