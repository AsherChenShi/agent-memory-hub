from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import subprocess
import sys
import unittest

import test_memory_obsidian as obsidian
from memory_coauthor import extract_editable_draft, render_proposal_markdown
from memory_tombstones import content_hash


class AkagiTests(unittest.TestCase):
    setUp = obsidian.ObsidianTests.setUp
    write = obsidian.ObsidianTests.write
    run_git = obsidian.ObsidianTests.run_git
    install_cli = obsidian.ObsidianTests.install_cli

    def command(self, binary, *args, status=0):
        proc = subprocess.run(
            [sys.executable, "-B", f"bin/agent-memory-{binary}", *args],
            cwd=self.root, capture_output=True, text=True,
        )
        self.assertEqual(status, proc.returncode, proc.stdout + proc.stderr)
        return proc

    def rpc(self, name, **args):
        reply = self.m.handle_mcp({
            "id": 1, "method": "tools/call",
            "params": {"name": f"memory.{name}", "arguments": args},
        })
        self.assertNotIn("error", reply, reply)
        return json.loads(reply["result"]["content"][0]["text"])

    def checkpoint(self, *flags):
        return json.loads(self.command("cli", "session", "checkpoint", *flags).stdout)

    def resume(self, *flags):
        return json.loads(self.command("cli", "session", "resume", "--json", *flags).stdout)

    def test_boundary_warnings_are_advisory_and_specific_to_type(self):
        for kind in ("decision", "project_rule", "pitfall", "preference"):
            with self.subTest(kind=kind):
                proposal = self.rpc("propose_write", title="A candidate", body="Fixture content", type=kind)
                self.assertEqual("proposed", proposal["status"])
                meta, body = self.m.split_frontmatter((self.root / proposal["path"]).read_text())
                self.assertTrue({"tradeoffs", "invalidated_when"}.isdisjoint(meta))
                self.assertNotIn("## Context & Boundaries", body)
                warnings = proposal.get("warnings", [])
                self.assertEqual({"decision": 2, "project_rule": 1, "pitfall": 1, "preference": 0}[kind],
                                 len(warnings))
                if warnings:
                    self.assertIn("tradeoffs or applies_when", warnings[0])
                if kind == "decision":
                    self.assertIn("invalidated_when", warnings[1])
        for kind in ("decision", "project_rule", "pitfall", "preference"):
            proposal = self.rpc("propose_write", title="Conditional candidate", body="Fixture detail",
                                type=kind, applies_when="During review")
            warnings = proposal.get("warnings", [])
            self.assertEqual(int(kind == "decision"), len(warnings))
            if warnings:
                self.assertIn("invalidated_when", warnings[0])

    def test_boundary_flags_survive_coauthoring_approval_search_and_get(self):
        self.install_cli()
        schema = next(tool for tool in self.m.tool_schemas() if tool["name"] == "memory.propose_write")["inputSchema"]
        for field in ("tradeoffs", "invalidated_when"):
            self.assertEqual(500, schema["properties"][field]["maxLength"])
            self.assertNotIn(field, schema["required"])
        authored = "Use the reviewed plan.\n\n## Context & Boundaries\nAn authored heading stays editable."
        tradeoffs = 'Accept costbeacon for "fast review".'
        invalidated = "Re-verify if the limit changes."
        proc = self.command("mcp", "propose-write", "--type", "decision", "--title", "Fixture decision",
                            "--body", authored, "--tradeoffs", tradeoffs, "--invalidated-when", invalidated,
                            "--sensitivity", "public")
        proposal = json.loads(proc.stdout)
        self.assertFalse(proposal.get("warnings"))
        path = self.root / proposal["path"]
        meta, body = self.m.split_frontmatter(path.read_text())
        section = f"## Context & Boundaries\n- Tradeoffs: {tradeoffs}\n- Invalidated when: {invalidated}"
        self.assertEqual((tradeoffs, invalidated), (meta["tradeoffs"], meta["invalidated_when"]))
        self.assertIn(section + "\n\n## Provenance", body)
        self.assertEqual(authored, extract_editable_draft("proposal", meta, body)["draft"]["body"])
        self.assertEqual(1, render_proposal_markdown(meta, authored, body).count(section))
        self.assertEqual(content_hash(meta, authored), content_hash(meta, body))
        ident = proposal["proposal_id"]
        approved = json.loads(self.command("cli", "proposals", "approve", ident).stdout)
        final_meta, final_body = self.m.split_frontmatter((self.root / approved["to"]).read_text())
        self.assertEqual((tradeoffs, invalidated), (final_meta["tradeoffs"], final_meta["invalidated_when"]))
        self.assertIn(section, final_body)
        self.assertEqual(content_hash(meta, body), content_hash(final_meta, final_body))
        item = self.rpc("get", id_or_path=ident)["item"]
        self.assertEqual((tradeoffs, invalidated), (item["tradeoffs"], item["invalidated_when"]))
        self.assertIn(section, item["body"])
        found = self.rpc("search", query="costbeacon")["items"]
        self.assertEqual([ident], [item["id"] for item in found if item["status"] == "active"])

    def test_boundaries_reject_invalid_input_and_secret_values(self):
        base = {"type": "decision", "title": "Fixture", "body": "Proposal detail"}
        for field in ("tradeoffs", "invalidated_when"):
            for value in (123, [], "x" * 501, "a\n", "\ta", "a\x00b", "a\u2028b"):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, field):
                    self.m.propose_write({**base, field: value})
            with self.assertRaisesRegex(ValueError, "likely secret value"):
                self.m.propose_write({**base, field: "ghp_" + "A1b2C3d4" * 5})
        self.assertEqual([], list(self.root.glob("inbox/proposals/*.md")))
        self.assertEqual("proposed", self.m.propose_write({**base, "tradeoffs": "字" * 500})["status"])
        blank = self.m.propose_write({**base, "tradeoffs": "  ", "invalidated_when": "  "})
        self.assertEqual(2, len(blank["warnings"]))

    def test_boundary_changes_do_not_clear_tombstone_for_same_claim(self):
        self.install_cli()
        first = self.m.propose_write({"title": "Original claim", "body": "Same claim",
                                      "tradeoffs": "First constraint"})
        self.command("cli", "proposals", "reject", first["proposal_id"], "--reason", "Synthetic rejection")
        with self.assertRaisesRegex(ValueError, "TOMBSTONE_BLOCKED"):
            self.m.propose_write({"title": "Renamed claim", "body": "Same claim",
                                  "tradeoffs": "Another constraint", "invalidated_when": "Different signal"})

    def test_secret_sensitivity_keeps_boundary_text_out_of_index(self):
        proposal = self.m.propose_write({"title": "Sensitive reference", "sensitivity": "secret",
                                         "body": "Synthetic reference", "tradeoffs": "boundaryindexbeacon"})
        self.m.refresh_index()
        with closing(self.m.connect_db()) as conn:
            row = conn.execute("SELECT body, evidence_meta FROM memories WHERE id = ?",
                               (proposal["proposal_id"],)).fetchone()
        self.assertEqual("", row["body"])
        self.assertNotIn("tradeoffs", json.loads(row["evidence_meta"]))
        self.assertEqual([], self.rpc("search", query="boundaryindexbeacon")["items"])

    def test_classic_checkpoint_and_legacy_snapshot_resume(self):
        self.install_cli()
        old = self.write("reports/sessions/session_20000101T000000.md", self.m.markdown_with_frontmatter({
            "id": "session_20000101T000000", "scope": "legacy scope", "created_at": "2000-01-01T00:00:00+00:00",
        }, "# Legacy heading\n\n## Open threads\n- legacy content"))
        previous = old.read_bytes()
        self.assertEqual(old.relative_to(self.root).as_posix(), self.resume()["path"])
        ck = self.checkpoint("--scope", "classic scope", "--thread", "open one", "--thread", "open two",
                             "--next", "read the spec", "--note", "classic context")
        self.assertEqual((2, 1), (ck["open_threads"], ck["next_steps"]))
        resumed = self.resume()
        self.assertEqual((ck["id"], "classic scope"), (resumed["id"], resumed["scope"]))
        self.assertIn("## Open threads\n- open one\n- open two", resumed["body"])
        self.assertIn("## Next steps\n- read the spec", resumed["body"])
        self.assertIn("## Notes\n\nclassic context", resumed["body"])
        human = self.command("cli", "session", "resume").stdout
        self.assertTrue(human.startswith(f"# Resuming from {ck['path']}\n\n"))
        self.assertIn("classic context", human)
        self.assertEqual("session_20000101T000000", self.resume("--scope", "legacy scope")["id"])
        self.assertEqual(previous, old.read_bytes())

    def test_rolling_append_routes_and_filters_individual_entries(self):
        self.install_cli()
        self.write("projects/alpha/overview.md", "# Alpha")
        self.write("projects/beta/overview.md", "# Beta")
        alpha_cwd = str(self.root / "repos/alpha/subdir")
        first = self.checkpoint("--project", "alpha", "--scope", "one", "--agent", "codex",
                                "--decided", "alpha choice", "--rejected", "alpha fallback", "--next-files", "alpha.py")
        rolling = self.root / first["path"]
        prior_bytes = rolling.read_bytes()
        second = self.checkpoint("--cwd", alpha_cwd, "--scope", "two", "--agent", "claude",
                                 "--decided", "alpha follow-up", "--next", "verify combined format")
        self.assertEqual(first["path"], second["path"])
        self.assertTrue(rolling.read_bytes().startswith(prior_bytes))
        beta = self.checkpoint("--project", "beta", "--cwd", alpha_cwd, "--agent", "codex",
                               "--decided", "beta choice")
        self.assertNotEqual(first["path"], beta["path"])
        self.assertEqual(beta["id"], self.resume()["id"])
        for flags in (("--project", "alpha"), ("--cwd", alpha_cwd)):
            resume = self.resume(*flags)
            self.assertEqual((second["id"], "alpha", "claude"), (resume["id"], resume["project"], resume["agent"]))
            self.assertIn("- Decided: alpha choice\n- Rejected: alpha fallback\n- Next files: alpha.py", resume["body"])
            self.assertIn("verify combined format", resume["body"])
            self.assertNotIn("beta choice", resume["body"])
        for flags in (("--scope", "one"), ("--agent", "codex")):
            resume = self.resume("--project", "alpha", *flags)
            self.assertEqual(first["id"], resume["id"])
            self.assertNotIn("alpha follow-up", resume["body"])
        self.assertIsNone(self.resume("--project", "alpha", "--scope", "one", "--agent", "claude")["id"])
        self.assertIsNone(self.resume("--cwd", str(self.root / "repos/unknown"))["id"])

    def test_unknown_cwd_and_slug_collisions_remain_isolated(self):
        self.install_cli()
        a, b = str(self.root / "unknown-a"), str(self.root / "unknown-b")
        first = self.checkpoint("--cwd", a, "--scope", "same scope", "--decided", "only unknown A")
        second = self.checkpoint("--cwd", b, "--scope", "same scope", "--decided", "only unknown B")
        self.assertEqual("", first["project"])
        self.assertEqual(first["path"], second["path"])
        only_a = self.resume("--cwd", a)
        self.assertEqual(first["id"], only_a["id"])
        self.assertNotIn("only unknown B", only_a["body"])
        a_scope = self.checkpoint("--scope", "a/b", "--decided", "slash scope")
        b_scope = self.checkpoint("--scope", "a-b", "--decided", "hyphen scope")
        project = self.checkpoint("--project", "a-b", "--decided", "hyphen project")
        self.assertEqual(3, len({a_scope["path"], b_scope["path"], project["path"]}))

    def test_default_utf8_budget_rotates_and_keeps_newest_contiguous_entries(self):
        self.install_cli()
        rolling = None
        for i in range(3):
            previous = rolling.read_bytes() if rolling else None
            ck = self.checkpoint("--project", "alpha", "--decided", f"choice-{i} " + "界" * 255)
            rolling = self.root / ck["path"]
            self.assertLessEqual(ck["entries_bytes"], 2400)
            self.assertEqual(len(rolling.read_bytes().split(b"\n\n", 1)[1]), ck["entries_bytes"])
            if i < 2:
                self.assertFalse(ck["rotated"])
        self.assertTrue(ck["rotated"])
        self.assertIn("2,400-byte", ck["hint"])
        archive = self.root / ck["archive_path"]
        self.assertTrue(archive.name.startswith("archive_alpha-"))
        self.assertEqual(previous, archive.read_bytes())
        active = self.resume("--project", "alpha")["body"]
        self.assertNotIn("choice-0", active)
        self.assertIn("choice-1", active)
        self.assertIn("choice-2", active)

    def test_custom_budget_and_full_replace_keep_the_archive(self):
        self.install_cli()
        first = self.checkpoint("--project", "alpha", "--decided", "old choice")
        rolling = self.root / first["path"]
        previous = rolling.read_bytes()
        rotated = self.checkpoint("--project", "alpha", "--max-bytes", "400", "--decided", "new choice")
        self.assertTrue(rotated["rotated"])
        self.assertIn("400-byte", rotated["hint"])
        self.assertLessEqual(rotated["entries_bytes"], 400)
        self.assertEqual(previous, (self.root / rotated["archive_path"]).read_bytes())
        previous = rolling.read_bytes()
        replacement = self.checkpoint("--project", "alpha", "--replace", "--next-files", "replacement.py")
        self.assertTrue(replacement["rotated"])
        self.assertEqual(previous, (self.root / replacement["archive_path"]).read_bytes())
        active = self.resume("--project", "alpha")["body"]
        self.assertIn("replacement.py", active)
        self.assertNotIn("old choice", active)
        self.assertNotIn("new choice", active)
        over = self.checkpoint("--project", "alpha", "--max-bytes", "1", "--decided", "keep whole")
        self.assertTrue(over["rotated"])
        self.assertGreater(over["entries_bytes"], 1)
        self.assertIn("kept in full", over["hint"])
        self.assertIn("keep whole", self.resume("--project", "alpha")["body"])

    def test_empty_calls_fail_and_concurrent_appends_preserve_entries(self):
        self.install_cli()
        empty = self.command("cli", "session", "checkpoint", "--project", "alpha", status=1)
        self.assertIn("add checkpoint content", empty.stderr)
        invalid = self.command("cli", "session", "checkpoint", "--max-bytes", "0", "--decided", "x", status=2)
        self.assertIn("positive number", invalid.stderr)
        self.assertIsNone(self.resume()["id"])
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(
                lambda i: self.checkpoint("--project", "alpha", "--decided", f"concurrent-{i}"), range(4),
            ))
        self.assertEqual(4, len({result["id"] for result in results}))
        self.assertEqual(1, len({result["path"] for result in results}))
        body = self.resume("--project", "alpha")["body"]
        for i in range(4):
            self.assertIn(f"concurrent-{i}", body)


if __name__ == "__main__":
    unittest.main()
