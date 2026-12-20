"""Regression cases for the nightly formal-memory digest."""
import datetime as dt
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from memory_changes import _apply_transaction
from memory_review_digest import local_report, local_time, window

HUB = runpy.run_path(str(ROOT / "bin" / "agent-memory-mcp"))


class MemoryReviewDigestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.wiki = self.root / "wiki" / "nodes"
        self.wiki.mkdir(parents=True)
        self.journals = self.root / "inbox" / "transactions"
        self.journals.mkdir(parents=True)

    def approval(self, sequence, when, *, approved_at="2026-12-11", explicit=True,
                 journal_state="committed", operation="create", sensitivity="public"):
        ident = f"prop_20261211T000001_{sequence:08x}"
        meta = {"id": ident, "title": f"Example title {sequence}", "status": "active",
                "approved_at": approved_at, "created_at": "2026-12-11T00:00:01+08:00",
                "sensitivity": sensitivity}
        if operation == "retract":
            meta["status"] = "recalled"
            meta["change_plan"] = json.dumps({"operation": "retract"})
        markdown = HUB["markdown_with_frontmatter"](meta, "An example memory.")
        path = self.wiki / f"{ident}.md"
        path.write_text(markdown, encoding="utf-8")
        if journal_state:
            journal = {"state": journal_state, "operation": operation, "files": {
                path.relative_to(self.root).as_posix(): {"before": None, "after": markdown}}}
            if explicit:
                journal["committed_at"] = when
            audit = self.journals / f"{ident}.json"
            audit.write_text(json.dumps(journal), encoding="utf-8")
            instant = local_time(when).timestamp()
            os.utime(audit, (instant, instant))
        return ident

    def digest(self, start, end):
        return window(self.root, HUB, local_time(start), local_time(end))

    def test_cutoff_and_multi_day_catchup_without_duplicates(self):
        before = self.approval(1, "2026-12-11T13:34:14+08:00", explicit=False)
        at = self.approval(2, "2026-12-11T13:30:00Z")
        late = self.approval(3, "2026-12-11T22:55:55+08:00", explicit=False)
        catchup = self.approval(4, "2026-12-12T21:30:00.100000+08:00", approved_at="2026-12-12")
        first = self.digest("2026-12-10T21:30", "2026-12-11T21:30")
        second = self.digest("2026-12-11T21:30", "2026-12-12T21:30")
        missed = self.digest("2026-12-11T21:30", "2026-12-13T21:30")
        self.assertEqual([r["id"] for r in first["public"]], [before, at])
        self.assertEqual([r["id"] for r in second["public"]], [late])
        self.assertEqual([r["id"] for r in missed["public"]], [late, catchup])

    def test_timestamp_survives_journal_copy_and_closes_after_midnight(self):
        ident = self.approval(1, "2026-12-12T00:01:00+08:00")
        copied = local_time("2026-12-13T16:00:00+08:00").timestamp()
        os.utime(self.journals / f"{ident}.json", (copied, copied))
        self.assertEqual(self.digest("2026-12-11T21:30", "2026-12-12T21:30")["public"][0]["id"], ident)

    def test_date_only_is_in_next_report_and_annotated(self):
        ident = self.approval(1, "2026-12-11T09:00:00+08:00", journal_state=None)
        self.assertEqual(self.digest("2026-12-10T21:30", "2026-12-11T21:30")["count"], 0)
        review = self.digest("2026-12-11T21:30", "2026-12-12T21:30")
        self.assertEqual(review["date_only"], 1)
        self.assertEqual(review["public"][0]["id"], ident)
        self.assertEqual(review["public"][0]["approved"], "2026-12-11")

    def test_prepared_changes_and_retractions_do_not_count(self):
        self.approval(1, "2026-12-11T22:55:00+08:00", journal_state="prepared")
        self.approval(2, "2026-12-11T22:56:00+08:00", operation="retract")
        review = self.digest("2026-12-11T21:30", "2026-12-12T21:30")
        self.assertEqual(review["count"], 0)
        self.assertEqual(review["coverage"], {"正式入库审批尚在进行": 1})

    def test_private_titles_stay_in_escaped_owner_only_report(self):
        self.approval(1, "2026-12-11T23:00:00+08:00", sensitivity="local-private")
        self.approval(2, "2026-12-12T01:00:00+08:00", sensitivity="confidential")
        review = self.digest("2026-12-11T21:30", "2026-12-12T21:30")
        private = review.pop("local")
        self.assertEqual(review["count"], 2)
        self.assertEqual(review["restricted"], 1)
        self.assertEqual(review["public"], [])
        self.assertNotIn("Example title", json.dumps(review))
        private[0]["title"] = "<script>alert(1)</script>"
        path, temporary = local_report(private, local_time("2026-12-12T21:30"), self.root)
        self.assertFalse(temporary)
        self.assertEqual(Path(path).stat().st_mode & 0o777, 0o600)
        page = Path(path).read_text(encoding="utf-8")
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)

    def test_commit_records_utc_timestamp(self):
        class FakeMCP:
            def _refresh_index(self):
                return {"total": 0}

        _apply_transaction(self.root, FakeMCP(), "digest-test", "create", {})
        record = json.loads((self.journals / "digest-test.json").read_text(encoding="utf-8"))
        self.assertEqual(record["state"], "committed")
        self.assertEqual(dt.datetime.fromisoformat(record["committed_at"]).utcoffset(), dt.timedelta(0))


if __name__ == "__main__":
    unittest.main()
