import argparse
from contextlib import closing, redirect_stderr
from datetime import date, timedelta
from hashlib import sha256
import io
import os
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_memory_foundation as foundation
import test_memory_obsidian as obsidian


class MemoryConflictsTemporalTests(unittest.TestCase):
    setUp = obsidian.ObsidianTests.setUp
    write = obsidian.ObsidianTests.write
    run_git = obsidian.ObsidianTests.run_git
    install_cli = obsidian.ObsidianTests.install_cli
    memory = obsidian.ObsidianTests.memory

    def cli(self, *args, status=0):
        output_format = [] if args[:2] in (("proposals", "list"), ("proposals", "approve")) else ["--json"]
        result = subprocess.run(
            [sys.executable, "-B", "bin/agent-memory-cli", *args, *output_format],
            cwd=self.root, capture_output=True, text=True,
        )
        self.assertEqual(status, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stdout) if status == 0 or result.stdout else result.stderr

    def search(self, **args):
        return self.m.search_memories({"query": "sharedneedle", "explain": True, **args})

    def pack(self, **args):
        return self.m.context_pack({
            "task": "sharedneedle", "explain": True, "record_log": False,
            "budget_tokens": 12000, **args,
        })

    def item_ids(self, result):
        return {item["id"] for item in result["items"]}

    def reasons(self, result):
        return {(item["id"], item["reason"]) for item in result["filtered_items"]}

    def plan(self, proposal):
        path = self.root / proposal["path"]
        self.assertEqual(self.root / "inbox/proposals", path.parent)
        meta, _ = self.m.split_frontmatter(path.read_text())
        self.assertEqual("proposed", meta["status"])
        return meta, json.loads(meta["change_plan"])

    def pinned(self, path):
        return {"path": path.relative_to(self.root).as_posix(), "hash": sha256(path.read_bytes()).hexdigest()}

    def test_project_scope_overrides_global_across_context_sections(self):
        self.memory("global-rule", type="project_rule", topic_key="runtime.mode", authority_level="hard_rule")
        self.memory("project-decision", "ours", "project", topic_key="runtime.mode")
        self.memory("other-project", "other", "project", topic_key="runtime.mode")
        result = self.search(limit=2)
        self.assertEqual({"project-decision", "other-project"}, self.item_ids(result))
        self.assertIn(("global-rule", "overridden_by_scope"), self.reasons(result))
        pack = self.pack(project="ours")
        self.assertIn("project-decision", pack["source_ids"])
        self.assertTrue({"global-rule", "other-project"}.isdisjoint(pack["source_ids"]))
        self.assertIn(("global-rule", "overridden_by_scope"), self.reasons(pack))
        self.assertNotIn("[CONFLICT:", pack["content"])

    def test_higher_authority_wins_before_search_limit(self):
        self.memory("low", topic_key="runtime", authority_level="external_source", updated_at="2025-01-02")
        self.memory("high", topic_key="runtime", authority_level="accepted_decision")
        result = self.search(limit=1)
        self.assertEqual({"high"}, self.item_ids(result))
        self.assertEqual({("low", "overridden_by_authority")}, self.reasons(result))
        self.assertEqual({"high"}, {"high", "low"}.intersection(self.pack()["source_ids"]))

    def test_peers_are_flagged_and_denied_peers_do_not_leak(self):
        for ident in ("first", "second"):
            self.memory(ident, topic_key="cache")
        self.memory("middle")
        self.memory("denied-peer", sensitivity="local-private", topic_key="cache")
        self.memory("denied-rule", agent_visibility={"chatgpt": False}, topic_key="cache", authority_level="hard_rule")
        result = self.search(agent="chatgpt", limit=2)
        self.assertEqual({"first", "second"}, self.item_ids(result))
        for item in result["items"]:
            self.assertEqual("cache", item["topic_key"])
            self.assertEqual(list(self.item_ids(result) - {item["id"]}), item["conflict_with"])
        with patch.dict(os.environ, AMH_V11="all"):
            blocked = self.pack(agent="chatgpt")
            self.assertEqual(["rule_unavailable"], blocked["rules_incomplete_reasons"])
            self.assertNotIn("denied-", json.dumps(blocked))
        with patch.dict(os.environ, AMH_V11="off"):
            pack = self.pack(agent="chatgpt")
            self.pack(agent="chatgpt", record_log=True)
        self.assertTrue({"first", "second"} <= set(pack["source_ids"]))
        warning = "  [CONFLICT: first vs second on topic 'cache' — 同级记忆冲突，请人工裁决]"
        self.assertIn(warning, pack["content"].splitlines())
        self.assertNotIn("denied-", json.dumps([result, pack]))
        last = json.loads((self.root/"logs/packs.ndjson").read_text().splitlines()[-1])
        self.assertEqual(1, last["conflict_warnings"])

    def test_proposal_conflicts_block_batch_and_governing_rules_force_l3(self):
        self.install_cli()
        self.memory("active-preference", type="preference", topic_key="editor:wrap")
        result = self.m.propose_write({
            "title": "Display settings", "body": "Wrap at the viewport edge.", "type": "preference",
            "topic_key": " editor:wrap ", "valid_from": "2024-02-29", "applies_when": "Narrow displays",
        })
        self.assertEqual(["active-preference"], result["topic_conflicts"])
        meta, _ = self.m.split_frontmatter((self.root / result["path"]).read_text())
        self.assertEqual(("editor:wrap", "2024-02-29", "Narrow displays"),
                         (meta["topic_key"], meta["valid_from"], meta["applies_when"]))
        listing, = self.cli("proposals", "list")["proposals"]
        self.assertEqual(("L2", ["active-preference"]), (listing["tier"], listing["topic_conflicts"]))
        self.assertEqual([], self.cli("proposals", "approve-batch", "--tier", "L1", "--confirmed")["approved"])

        self.memory("project-governance", "ours", "project", topic_key="editor:wrap",
                    authority_level="project_rule", agent_visibility={"codex": False})
        second = self.m.propose_write({
            "title": "Second preference", "body": "Wrap narrow screens.", "type": "preference",
            "topic_key": "editor:wrap",
        })
        self.assertEqual(["active-preference"], second["topic_conflicts"])
        listings = self.cli("proposals", "list", "--no-similar")["proposals"]
        listing = next(row for row in listings if row["id"] == second["proposal_id"])
        self.assertEqual(("L3", ["active-preference", "project-governance"]),
                         (listing["tier"], listing["topic_conflicts"]))

    def test_index_backfills_topic_and_lifecycle_without_reindexing_fts(self):
        self.memory("existing", topic_key="  topic/path-1.0 ", valid_from="2023-01-02",
                    valid_until="2023-06-08", applies_when=" Release candidates ",
                    approved_at="2023-01-01", anchors=["src/example.py"])
        self.m.refresh_index()
        with closing(self.m.connect_db()) as conn, conn:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(memories)")]
            original, = conn.execute("SELECT evidence_meta FROM memories WHERE id = 'existing'").fetchone()
            fts_rowid, = conn.execute("SELECT rowid FROM memory_fts WHERE memory_id = 'existing'").fetchone()
            conn.execute("UPDATE memories SET evidence_meta = '{}' WHERE id = 'existing'")
            conn.execute("PRAGMA user_version = 1")
        self.assertEqual(0, self.m.refresh_index()["indexed"])
        with closing(self.m.connect_db()) as conn:
            self.assertEqual(columns, [row[1] for row in conn.execute("PRAGMA table_info(memories)")])
            self.assertEqual(fts_rowid, conn.execute("SELECT rowid FROM memory_fts WHERE memory_id = 'existing'").fetchone()[0])
            actual, = conn.execute("SELECT evidence_meta FROM memories WHERE id = 'existing'").fetchone()
            self.assertEqual(json.loads(original), json.loads(actual))
        self.assertEqual({
            "topic_key": "topic/path-1.0", "valid_from": "2023-01-02", "valid_until": "2023-06-08",
            "applies_when": "Release candidates", "approved_at": "2023-01-01", "anchors": ["src/example.py"],
        }, json.loads(original))

    def test_invalid_fields_are_rejected_and_invalid_edit_clears_index(self):
        for invalid in ({"topic_key": "bad key"}, {"topic_key": "x" * 129},
                        {"valid_from": "2024-2-9"}, {"valid_until": "2024-02-30"},
                        {"valid_from": "2024-02-29", "valid_until": "2024-02-28"},
                        {"applies_when": ["invalid"]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.m.propose_write({"title": "Fixture", "body": "Plain content", **invalid})
        self.assertFalse((self.root / "inbox/proposals").exists())
        self.memory("existing", topic_key="working")
        self.assertEqual({"existing"}, self.item_ids(self.search()))
        self.memory("existing", topic_key="bad key")
        log = io.StringIO()
        with redirect_stderr(log):
            self.assertEqual(set(), self.item_ids(self.search()))
        self.assertIn("invalid topic_key", log.getvalue())

    def test_current_validity_window_is_inclusive(self):
        today = date.today()
        self.memory("today", topic_key="runtime", valid_from=str(today), valid_until=str(today),
                    applies_when="During rollout")
        self.memory("expired", topic_key="runtime", valid_until=str(today - timedelta(days=1)),
                    authority_level="hard_rule")
        self.memory("future", topic_key="runtime", valid_from=str(today + timedelta(days=1)),
                    authority_level="hard_rule")
        result = self.search()
        self.assertEqual({"today"}, self.item_ids(result))
        self.assertEqual({("expired", "outside_validity_window"), ("future", "outside_validity_window")},
                         self.reasons(result))
        self.assertIn("applies_when: During rollout", self.pack()["content"])

    def test_keep_supersedes_only_losers_after_explicit_approval(self):
        self.install_cli()
        winner = self.memory("winner", topic_key="runtime/config", approved_at="2023-01-01")
        loser = self.memory("loser", topic_key="runtime/config", approved_at="2023-01-01")
        loser.write_bytes(loser.read_bytes().replace(b"\n", b"\r\n"))
        self.memory("lower", topic_key="runtime/config", authority_level="external_source")
        before = (winner.read_bytes(), loser.read_bytes())
        conflict, = self.cli("conflicts", "list")["conflicts"]
        self.assertEqual(("runtime/config", "global", ""), (conflict["topic_key"], conflict["scope"], conflict["project"]))
        self.assertEqual(["loser", "winner"], [item["id"] for item in conflict["items"]])
        self.assertEqual({"id", "path", "title", "type", "project", "scope", "authority_level", "updated_at",
                          "summary", "body"}, set(conflict["items"][0]))
        result = self.cli("conflicts", "resolve", "runtime/config", "--keep", "winner", "--reason", "Verified.")
        self.assertEqual(before, (winner.read_bytes(), loser.read_bytes()))
        meta, plan = self.plan(result)
        self.assertEqual("runtime/config", meta["topic_key"])
        self.assertEqual("Verified.", meta["resolution_reason"])
        self.assertEqual({"operation": "supersede", "targets": {"loser": self.pinned(loser)}, "evidence_hashes": {}}, plan)
        self.assertEqual("winner", result["retained_id"])
        approval = self.cli("proposals", "approve", result["proposal_id"])
        self.assertEqual("wiki/nodes/winner.md", approval["to"])
        self.assertEqual(before[0], winner.read_bytes())
        old, _ = self.m.split_frontmatter(loser.read_text())
        self.assertEqual(("superseded", "winner"), (old["status"], old["superseded_by"]))
        self.assertFalse((self.root / result["path"]).exists())
        self.assertEqual(0, self.cli("conflicts", "list")["count"])
        self.assertEqual({"winner"}, self.item_ids(self.search()))
        self.assertEqual({"winner", "loser"}, self.item_ids(self.cli("memory", "as-of", "2024-01-01")))

    def test_keep_guards_against_drift_and_can_supersede_multiple_peers(self):
        self.install_cli()
        winner = self.memory("winner", topic_key="cache")
        others = [self.memory(ident, topic_key="cache") for ident in ("a", "b")]
        result = self.cli("conflicts", "resolve", "cache", "--keep", "winner")
        winner.write_text(winner.read_text() + "Updated after review.\n")
        failure = self.cli("proposals", "approve", result["proposal_id"], status=1)
        self.assertIn("changed since review", failure)
        for path in others:
            self.assertEqual("active", self.m.split_frontmatter(path.read_text())[0]["status"])
        result = self.cli("conflicts", "resolve", "cache", "--keep", "winner")
        self.assertEqual({"a", "b"}, set(self.plan(result)[1]["targets"]))
        self.cli("proposals", "approve", result["proposal_id"])
        self.assertEqual(0, self.cli("conflicts", "list")["count"])

    def test_interrupted_keep_can_recover_without_resolution_rewriting_wiki(self):
        self.install_cli()
        self.memory("winner", topic_key="cache")
        loser = self.memory("loser", topic_key="cache")
        original = loser.read_bytes().replace(b"\n", b"\r\n")
        loser.write_bytes(original)
        result = self.cli("conflicts", "resolve", "cache", "--keep", "winner")
        proposal = self.root / result["path"]
        pending_text = proposal.read_bytes()
        cli = foundation.load("conflict_recovery_cli", self.root / "bin/agent-memory-cli")
        cli._mcp = lambda: self.m
        with patch.object(self.m, "_refresh_index", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                cli.proposals_approve(argparse.Namespace(id=result["proposal_id"], target=None, by="test"))
        self.assertFalse(proposal.exists())
        interrupted = loser.read_bytes()
        self.assertNotEqual(original, interrupted)
        response = self.cli("conflicts", "resolve", "cache", "--keep", "winner", status=1)
        self.assertIn("recover the interrupted memory transaction", response["error"])
        self.assertEqual(interrupted, loser.read_bytes())
        self.m.refresh_index()
        self.assertEqual(original, loser.read_bytes())
        self.assertEqual(pending_text, proposal.read_bytes())
        self.assertEqual(1, self.cli("conflicts", "list")["count"])

    def test_merge_proposal_pins_both_targets_and_preserves_visibility(self):
        self.install_cli()
        first = self.memory("first", "ours", "project", topic_key="cache", authority_level="accepted_decision")
        second = self.memory("second", "ours", "project", topic_key="cache", authority_level="accepted_decision",
                             agent_visibility={"chatgpt": False})
        self.memory("one", "other", "project", topic_key="cache")
        self.memory("two", "other", "project", topic_key="cache")
        self.assertEqual(2, self.cli("conflicts", "list")["count"])
        self.assertEqual(1, self.cli("conflicts", "list", "--project", "ours")["count"])
        self.assertIn("--project", self.cli("conflicts", "resolve", "cache", "--keep", "first", status=1)["error"])
        old_bytes = (first.read_bytes(), second.read_bytes())
        result = self.cli("conflicts", "resolve", "cache", "--merge-title", "Cache behavior",
                          "--merge-body", "Use this unified sharedneedle cache policy.", "--project", "ours")
        self.assertEqual(old_bytes, (first.read_bytes(), second.read_bytes()))
        meta, plan = self.plan(result)
        self.assertEqual("cache", meta["topic_key"])
        self.assertEqual({"operation": "merge", "targets": {"first": self.pinned(first), "second": self.pinned(second)},
                          "evidence_hashes": {}}, plan)
        approved = self.cli("proposals", "approve", result["proposal_id"])
        merged, body = self.m.split_frontmatter((self.root / approved["to"]).read_text())
        self.assertIn("Use this unified sharedneedle cache policy.", body)
        self.assertEqual(("active", "cache", "accepted_decision", {"chatgpt": False}),
                         (merged["status"], merged["topic_key"], merged["authority_level"], merged["agent_visibility"]))
        self.assertEqual(0, self.cli("conflicts", "list", "--project", "ours")["count"])
        self.assertEqual(1, self.cli("conflicts", "list", "--project", "other")["count"])
        self.assertEqual({result["proposal_id"]}, self.item_ids(self.search(project="ours")))

    def test_governing_rules_and_nonwiki_losers_require_manual_review(self):
        self.install_cli()
        for ident in ("a", "b"):
            self.memory(ident, topic_key="rules", type="project_rule")
        error = self.cli("conflicts", "resolve", "rules", "--keep", "a", status=1)["error"]
        self.assertIn("manual review", error)
        wiki_note = self.memory("wiki", topic_key="layout")
        outside = self.memory("outside", topic_key="layout")
        profile = self.write("profile/outside.md", outside.read_text())
        outside.unlink()
        self.assertIn("outside wiki/", self.cli("conflicts", "resolve", "layout", "--keep", "wiki", status=1)["error"])
        unchanged = profile.read_bytes()
        result = self.cli("conflicts", "resolve", "layout", "--keep", "outside")
        self.cli("proposals", "approve", result["proposal_id"])
        self.assertEqual(unchanged, profile.read_bytes())
        self.assertEqual("superseded", self.m.split_frontmatter(wiki_note.read_text())[0]["status"])

    def test_historical_slice_uses_successor_approval_and_recall_dates(self):
        self.install_cli()
        v1 = self.memory("v1", topic_key="runtime", status="superseded", created_at="2020-01-01T08:00:00Z",
                         superseded_by="v2", updated_at="2025-01-01")
        v1.write_text(v1.read_text() + "First version OR legacy.\n")
        self.memory("v2", topic_key="runtime", created_at="2020-01-01", approved_at="2023-06-01")
        self.memory("withdrawn", status="recalled", valid_from="2023-01-01", valid_until="2023-05-31",
                    recalled_at="2023-05-31")
        self.memory("fallback", status="superseded", created_at="2020-01-01", superseded_by="missing",
                    updated_at="2023-05-31")
        undated = self.memory("undated")
        old = self.cli("memory", "as-of", "2023-05-30", "--query", "sharedneedle")
        self.assertEqual({"v1", "withdrawn", "fallback"}, self.item_ids(old))
        self.assertIn("First version OR legacy.", next(item for item in old["items"] if item["id"] == "v1")["body"])
        self.assertEqual({"v1"}, self.item_ids(self.cli("memory", "as-of", "2023-05-30", "--query", "OR")))
        self.assertEqual({"v1"}, self.item_ids(self.cli("memory", "as-of", "2023-05-31")))
        self.assertEqual({"v2"}, self.item_ids(self.cli("memory", "as-of", "2023-06-01")))
        undated.unlink()
        self.assertEqual({"v2"}, {"v1", "v2", "withdrawn", "fallback"}.intersection(self.pack()["source_ids"]))
        for invalid in ("20230601", "2023-6-01", "2023-02-29", "2023-06-01T00:00:00Z"):
            self.assertIn("YYYY-MM-DD", self.cli("memory", "as-of", invalid, status=1)["error"])

    def test_historical_authorization_keeps_scope_sensitivity_and_visibility_denials(self):
        self.install_cli()
        common = dict(status="recalled", approved_at="2020-01-01", recalled_at="2023-01-01", topic_key="history")
        self.memory("public", **common)
        self.memory("private", sensitivity="local-private", **common)
        self.memory("confidential", sensitivity="confidential", **common)
        self.memory("hidden", agent_visibility={"chatgpt": False}, **common)
        self.memory("restricted-project", "ours", "project", **common)
        self.memory("malformed-visibility", agent_visibility="invalid", **common)
        self.memory("invalid-scope", scope="unexpected", **common)
        result = self.cli("memory", "as-of", "2022-01-01", "--query", "sharedneedle", "--agent", "chatgpt")
        public, = result["items"]
        self.assertEqual(("public", "allow"), (public["id"], public["access"]))
        self.assertNotIn("conflict_with", public)
        self.assertEqual(6, result["denied_count"])

    def test_fts_prioritizes_content_with_a_24_term_cap(self):
        self.assertEqual(["live", "now", "Where", "do", "I"], self.m.fts_terms("Where do I live now?"))
        self.assertEqual('"OR"', self.m.safe_fts_query("OR or"))
        nouns = [f"topic{i}" for i in range(16)]
        query = "a an The am is are was were be been being do " + " ".join(nouns) + " THE"
        self.assertEqual(nouns + "a an The am is are was were".split(), self.m.fts_terms(query))
        self.assertEqual(["咖啡", "Word"], self.m.fts_terms("咖啡 Word word"))

    def test_episode_shadowing_keeps_rules_and_bypasses_historical_queries(self):
        rank = self.m.memory_conflicts.rank_and_shadow_episodic
        old = dict(id="old", session_id="one", valid_from="2024-01-01", authority_level="trusted_source",
                   _body_text="The studio lighting budget is $100.", _bm25_score=-2)
        new = {**old, "id": "new", "session_id": "two", "valid_from": "2024-01-02",
               "_body_text": "The studio lighting budget is $200."}
        rule = {**old, "id": "rule", "type": "project_rule"}
        canonical = {"id": "canonical"}
        candidates = [old, canonical, rule, new]
        ranked, overrides = rank(candidates, "studio lighting budget")
        self.assertEqual([canonical, rule, new, old], ranked)
        self.assertEqual({"old": "superseded_by_newer_evidence"}, overrides)
        for query in ("When did the lighting change?", "Which event happened first?", "What was the previous budget?"):
            self.assertEqual((candidates, {}), rank(candidates, query))
        self.assertEqual((candidates, {}), rank(candidates, "studio lighting budget", explicit_as_of=True))
        self.assertEqual({}, rank([old, {**new, "session_id": "one"}], "studio lighting")[1])
        self.assertEqual({}, rank([old, {**new, "authority_level": "inferred"}], "studio lighting")[1])

    def test_current_intent_and_relative_calendar_offsets(self):
        conflicts = self.m.memory_conflicts
        for query in ("What books do I read?", "Which events happened?", "Where do I live now after moving?",
                      "What is my current role after getting promoted?", "How many books have I read so far?"):
            with self.subTest(query=query):
                self.assertFalse(conflicts.is_historical_or_multi_query(query))
        for query in ("How much more do I pay now?", "What did I pay two weeks ago?",
                      "What is my current role compared with the old one?", "What happened last month?",
                      "How often did I practice between January and June?"):
            with self.subTest(query=query):
                self.assertTrue(conflicts.is_historical_or_multi_query(query))
        self.assertTrue(conflicts.is_historical_or_multi_query("Where did I live?", explicit_as_of=True))
        for query, expected in (
            ("yesterday", ("2024-03-05", "2024-03-05")),
            ("last weekend", ("2024-03-02", "2024-03-03")),
            ("last Saturday", ("2024-03-02", "2024-03-02")),
            ("two weeks ago", ("2024-02-21", "2024-02-21")),
            ("last week", ("2024-02-26", "2024-03-03")),
            ("last month", ("2024-02-01", "2024-02-29")),
            ("one year ago", ("2023-03-06", "2023-03-06")),
            ("last year", ("2023-01-01", "2023-12-31")),
        ):
            with self.subTest(query=query):
                window = conflicts.calendar_window(query, "2024-03-06")
                self.assertEqual(tuple(date.isoformat() for date in window), expected)
        self.assertIsNone(conflicts.calendar_window("99999999999 years ago", "2024-03-06"))

    def test_temporal_proximity_reranks_without_shadowing_and_setup_loses_to_assertion(self):
        rank = self.m.memory_conflicts.rank_and_shadow_episodic
        first = dict(id="first", session_id="early", valid_from="2024-01-03",
                     authority_level="trusted_source", _body_text="The kiln setting was 300.", _bm25_score=-1.8)
        later = dict(id="later", session_id="late", valid_from="2024-01-15",
                     authority_level="trusted_source", _body_text="The kiln setting was 325.", _bm25_score=-2)
        ranked, shadowed = rank([later, first], "What was the kiln setting yesterday?",
                                reference_date="2024-01-04", explicit_as_of=True)
        self.assertEqual(([first, later], {}), (ranked, shadowed))
        setup = {**later, "id": "turn-00", "_body_text": "What about the kiln setting?", "_bm25_score": -3}
        update = {**later, "id": "turn-01", "_body_text": "I bumped it up to 325.", "summary": "kiln setting"}
        ranked, _ = rank([setup, update, first], "What is my current kiln setting?")
        self.assertLess(ranked.index(update), ranked.index(setup))
        self.assertEqual({}, rank([first, {**setup, "_bm25_score": -30}], "kiln setting")[1])

    def test_stem_recall_and_migration_keep_surface_terms_and_secret_bodies_private(self):
        nouns = ["painting", "borrowed", "glockenspiels", "cafes"]
        self.assertEqual(nouns + ["paint", "borrow", "glockenspiel", "cafe"],
                         self.m.fts_terms(" ".join(nouns)))
        self.assertEqual(nouns, self.m.fts_terms(" ".join(nouns), expand_stems=False))
        self.assertLessEqual(len(self.m.fts_terms(" ".join(["topic%d" % i for i in range(40)]))), 32)
        for ident, text, sensitivity in (
            ("surface", "I borrowed a kiln.", "project-public"),
            ("secret", "I painted something.", "secret"),
        ):
            note = self.memory(ident, sensitivity=sensitivity)
            note.write_text(note.read_text() + text + "\n")
        self.m.refresh_index()
        with closing(self.m.connect_db()) as conn, conn:
            conn.execute("DELETE FROM memory_stems_fts")
            conn.execute("PRAGMA user_version = 3")
        self.assertEqual({"surface"}, self.item_ids(self.search(query="borrow")))
        with closing(self.m.connect_db()) as conn:
            summary, body = conn.execute(
                "SELECT summary, body FROM memory_fts WHERE memory_id = 'secret'"
            ).fetchone()
            self.assertEqual((summary, body), ("", ""))
            self.assertIsNone(conn.execute(
                "SELECT stems FROM memory_stems_fts WHERE memory_id = 'secret'"
            ).fetchone())

    def test_version_two_index_backfills_session_and_supplied_summary(self):
        self.memory("episode", session_id="vintage-session", summary="migrationneedle", pack_pin=True)
        self.m.refresh_index()
        with closing(self.m.connect_db()) as conn, conn:
            conn.execute("PRAGMA user_version = 2")
            conn.execute("UPDATE memories SET summary = '', evidence_meta = '{}' WHERE id = 'episode'")
            conn.execute("UPDATE memory_fts SET summary = '' WHERE memory_id = 'episode'")

        item, = self.search(query="migrationneedle")["items"]
        self.assertEqual(("vintage-session", "migrationneedle"), (item["session_id"], item["summary"]))
        with closing(self.m.connect_db()) as conn:
            self.assertEqual(max(self.m.EVIDENCE_INDEX_VERSION, self.m.STEM_INDEX_VERSION),
                             conn.execute("PRAGMA user_version").fetchone()[0])
            evidence = conn.execute("SELECT evidence_meta FROM memories WHERE id = 'episode'").fetchone()[0]
            self.assertIs(json.loads(evidence)["pack_pin"], True)

    def test_search_indexes_session_ids_and_emits_no_private_ranking_fields(self):
        for ident, session, start, budget in (
            ("old", "one", "2024-01-01", 100), ("new", "two", "2024-01-02", 200),
        ):
            path = self.memory(ident, session_id=session, valid_from=start, authority_level="trusted_source")
            path.write_text(path.read_text() + f"The studio lighting budget is ${budget}.\n")
        result = self.search(query="studio lighting budget")
        item, = result["items"]
        self.assertEqual(("new", "two"), (item["id"], item["session_id"]))
        self.assertFalse(any(key.startswith("_") for key in item))
        self.assertIn(("old", "superseded_by_newer_evidence"), self.reasons(result))
        self.assertEqual({"new", "old"}, self.item_ids(
            self.search(query="What was the previous lighting budget?", type="pitfall"),
        ))
        self.assertEqual({"old"}, self.item_ids(self.m.search_memories({"query": "studio"}, as_of="2024-01-01")))
        self.memory("private", session_id="private-session", sensitivity="local-private")
        policy = {"max_sensitivity": "project-public", "sensitive_access": "reference_only"}
        with patch.object(self.m, "agent_policy", return_value=policy):
            private, = self.m.search_memories({"query": "private", "type": "pitfall"})["items"]
        self.assertEqual("reference", private["access"])
        self.assertNotIn("session_id", private)
        for invalid in ("", "bad\nsession", "x" * 129, [], "\x00"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "session_id"):
                self.m.memory_conflicts.episodic_metadata({"session_id": invalid})


if __name__ == "__main__":
    unittest.main()
