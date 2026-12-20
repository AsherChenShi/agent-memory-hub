import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import unittest
from contextlib import closing
from unittest import mock

import test_memory_foundation as foundation

sys.path.insert(0, str(foundation.ROOT / "scripts"))
import memory_coauthor as coauthor
from memory_episodes import digest


class CoauthorTests(unittest.TestCase):
    def setUp(self):
        foundation.FoundationTests.setUp(self)
        self.m.SOURCE_INDEX_PATH = self.root / "indexes/source-index.json"
        for name in (".gitignore", "policies/agent-permissions.yaml", "policies/inference.yaml"):
            self.write(name, (foundation.ROOT / name).read_text(encoding="utf-8"))
        self.m.load_policy = lambda: self.m.yaml_like_load(
            (self.root / "policies/agent-permissions.yaml").read_text(encoding="utf-8")
        )
        for directory in ("bin", "scripts"):
            shutil.copytree(foundation.ROOT / directory, self.root / directory,
                            ignore=shutil.ignore_patterns("__pycache__"))

    def write(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def run_cli(self, *args, payload=None, code=0, env=None):
        proc = subprocess.run(
            [sys.executable, "-B", str(self.root / "bin/agent-memory-cli"), *args],
            input=json.dumps(payload, ensure_ascii=False) if payload is not None else "",
            cwd=self.root, text=True, capture_output=True, env=env,
        )
        self.assertEqual(code, proc.returncode, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def proposal(self, **fields):
        return self.m.propose_write({
            "title": "Studio draft", "body": "Initial wording.", "sensitivity": "local-private", **fields,
        })

    def inspect(self, key):
        return self.run_cli("obsidian", "review-item", str(key), "--json")

    def fixture(self, **draft):
        return self.write("response.json", json.dumps({"assistant_reply": "已改写。", "draft": draft}))

    def mutate(self, command, key, review, payload, code=0):
        return self.run_cli("proposals", command, str(key), "--if-revision", review["revision"],
                            "--input", "-", "--json", payload=payload, code=code)

    def approve(self, ident, revision, code=0):
        return self.run_cli("proposals", "approve", ident, "--exact", "--if-revision", revision, code=code)

    def test_review_item_loads_proposals_captures_and_canonical_with_permissions(self):
        proposal = self.proposal(body="First paragraph.\n\n- second line")
        pending = self.inspect(proposal["proposal_id"])
        self.assertEqual(("proposal", True, "create", "L2"),
                         (pending["kind"], pending["editable"], pending["operation"], pending["tier"]))
        self.assertEqual("First paragraph.\n\n- second line", pending["draft"]["body"])
        self.assertEqual(proposal["path"], pending["path"])

        capture = self.m.write_capture_source("text", {
            "text": "Studio notes\n\nFirst observation.\n\nSecond observation.",
            "knowledge_text": True, "project": "studio",
        })
        captured = self.inspect(capture["node_paths"][0])
        self.assertTrue(captured["editable"])
        self.assertEqual("capture", captured["kind"])
        self.assertEqual("knowledge_node", captured["draft"]["type"])
        self.assertIn("First observation", captured["draft"]["body"])
        self.assertNotIn("## Evidence", captured["draft"]["body"])
        self.assertEqual(capture["source_path"], captured["provenance"]["source_path"])

        old = foundation.FoundationTests.memory(self, "old", title="Canonical heading")
        canonical = self.inspect(old)
        self.assertEqual(("canonical", "supersede", True),
                         (canonical["kind"], canonical["operation"], canonical["editable"]))
        self.assertEqual(canonical["revision"], self.inspect("old")["revision"])
        foundation.FoundationTests.memory(self, "rule", authority_level="hard_rule")
        self.assertEqual(coauthor.RULE_READONLY, self.inspect("rule")["readonly_reason"])
        foundation.FoundationTests.memory(self, "past", status="superseded")
        self.assertFalse(self.inspect("past")["editable"])
        foundation.FoundationTests.memory(self, "hidden", sensitivity="secret")
        denied = self.inspect("hidden")
        self.assertFalse(denied["found"])
        self.assertNotIn("draft", denied)
        self.assertFalse(self.inspect("../outside.md")["found"])

    def test_offline_refinement_diff_and_chat_are_private_and_resettable(self):
        proposal = self.proposal()
        key = proposal["proposal_id"]
        path = self.root / proposal["path"]
        original = path.read_bytes()
        review = self.inspect(key)
        response = self.fixture(title="Edited", body="Second line.", topic_key="studio:rewrite")
        with mock.patch.object(coauthor.subprocess, "run", side_effect=AssertionError("offline")), \
                mock.patch.object(coauthor, "_request_json", side_effect=AssertionError("offline")):
            result = coauthor.refine_draft(self.root, self.m, key, {
                "draft": dict(review["draft"], body="Unsaved line."), "instruction": "继续修改",
            }, backend="codex-cli", response_file=response)
        self.assertEqual("response-file", result["backend_used"])
        self.assertEqual(["title", "body", "topic_key"], result["changed_fields"])
        self.assertIn("-Unsaved line.\n+Second line.", result["diff"])
        self.assertEqual(review["revision"], result["revision"])
        self.assertEqual(original, path.read_bytes())
        cli_result = self.run_cli("proposals", "refine", key, "--response", str(response), "--json",
                                  payload={"instruction": "再改一次"})
        chat_path = self.root / "logs/coauthor-sessions" / f"{key}.json"
        self.assertEqual(0o600, stat.S_IMODE(chat_path.stat().st_mode))
        self.assertEqual(["user", "assistant"] * 2, [turn["role"] for turn in cli_result["chat_history"]])
        self.assertEqual(cli_result["chat_history"], self.inspect(key)["chat_history"])
        self.run_cli("proposals", "refine", key, "--reset-history", "--json")
        self.assertFalse(chat_path.exists())
        self.assertEqual([], self.inspect(key)["chat_history"])

    def test_codex_cli_contract_and_history_limit(self):
        key = self.proposal()["proposal_id"]
        executable = self.write("fake-codex", """#!/usr/bin/env python3
import json
import sys
from pathlib import Path
assert sys.argv[1:9] == ["exec", "--skip-git-repo-check", "--color", "never", "-s",
                        "read-only", "--ephemeral", "-o"]
assert sys.argv[-1] == "-"
data = json.loads(sys.stdin.read().split("\\n\\n", 1)[1])
assert len(data["history"]) == 12 and data["history"][0]["content"] == "turn 3"
assert data["instruction"] == "Refine this draft"
Path(sys.argv[9]).write_text(json.dumps({
    "assistant_reply": "Updated by fixture.",
    "draft": dict(data["draft"], body="Codex draft."),
}))
""")
        executable.chmod(0o700)
        env = dict(os.environ, AGENT_MEMORY_COAUTHOR_CODEX_BIN=str(executable))
        result = self.run_cli("proposals", "refine", key, "--json", env=env, payload={
            "instruction": "Refine this draft",
            "history": [{"role": "user", "content": f"turn {i}"} for i in range(15)],
        })
        self.assertEqual("codex-cli", result["backend_used"])
        self.assertEqual("Codex draft.", result["draft"]["body"])

    def test_rule_assist_updates_fields_and_retains_twenty_turns(self):
        key = self.proposal(body="Background only. Confirm the rollout date. Review the schedule.")["proposal_id"]
        with mock.patch.object(coauthor, "_codex_bin", return_value=None):
            result = coauthor.refine_draft(self.root, self.m, key, {
                "instruction": "提取行动项，scope=project，project=studio，topic_key=studio:rollout",
            })
        self.assertEqual("rule-assist", result["backend_used"])
        self.assertEqual("studio", result["draft"]["project"])
        self.assertEqual("studio:rollout", result["draft"]["topic_key"])
        self.assertEqual("- Confirm the rollout date.\n- Review the schedule.", result["draft"]["body"])
        self.assertIn("本地规则辅助", result["assistant_reply"])
        for i in range(11):
            result = coauthor.refine_draft(self.root, self.m, key, {"instruction": f"列要点 {i}"},
                                          backend="rule-assist")
        self.assertEqual(20, len(result["chat_history"]))
        self.assertEqual("列要点 1", result["chat_history"][0]["content"])

    def test_secret_content_or_labels_block_before_inference_and_invalid_output_is_not_logged(self):
        key = self.proposal(sensitivity="confidential")["proposal_id"]
        secret = "sk-" + "Q" * 30
        with mock.patch.object(coauthor, "_infer", side_effect=AssertionError("inference")):
            for fragment in ({"instruction": secret}, {"draft": {"body": secret}},
                             {"history": [{"role": "user", "content": 'password = "' + "aB3dE5gH7jK9mN2pR4tV" + '"'}]},
                             {"draft": {"sensitivity": "secret"}}, {"draft": {"body": "x" * 32001}}):
                with self.subTest(fragment=list(fragment)):
                    with self.assertRaises(ValueError):
                        coauthor.refine_draft(self.root, self.m, key, {"instruction": "Edit", **fragment})
            hidden = foundation.FoundationTests.memory(self, "hidden", sensitivity="secret")
            with self.assertRaisesRegex(ValueError, "Secret notes"):
                coauthor.refine_draft(self.root, self.m, str(hidden), {"instruction": "Edit"})
        for edit in ({"sensitivity": "public"}, {"type": "source"}, {"valid_from": "2026-02-30"},
                     {"body": secret}):
            with self.subTest(edit=list(edit)), self.assertRaises(ValueError):
                coauthor.refine_draft(self.root, self.m, key, {"instruction": "Edit"},
                                      response_file=self.fixture(**edit))
        self.assertEqual([], coauthor.chat_history(self.root, key))

    def test_auto_prefers_policy_local_and_cloud_policy_blocks_private_api(self):
        key = self.proposal()["proposal_id"]
        self.write("policies/inference.yaml", """
backend: local
local:
  endpoint: "http://127.0.0.1:1234/v1/chat/completions"
  model: "fixture-model"
remote_allowed_sensitivities: [public, project-public]
""".lstrip())
        with mock.patch.object(coauthor, "_request_json") as request:
            request.return_value = {"choices": [{"message": {"content": json.dumps({
                "assistant_reply": "Local edit.", "draft": {"body": "Local replacement."},
            })}}]}
            result = coauthor.refine_draft(self.root, self.m, key, {"instruction": "Edit locally"})
            self.assertEqual("local", result["backend_used"])
            self.assertEqual("fixture-model", request.call_args.args[1]["model"])
            request.reset_mock()
            with self.assertRaises(PermissionError):
                coauthor.refine_draft(self.root, self.m, key, {
                    "instruction": "Use API", "draft": {"sensitivity": "public"},
                }, backend="responses-api")
            with self.assertRaisesRegex(ValueError, "local could not"):
                coauthor.refine_draft(self.root, self.m, key, {"instruction": "Edit"},
                                     backend="local", endpoint="http://example.org/v1/chat/completions")
            request.assert_not_called()

    def test_responses_api_uses_allowed_origin_and_does_not_store_request(self):
        key = self.proposal(sensitivity="public")["proposal_id"]
        with mock.patch.object(coauthor.secret_backend, "resolve", return_value=("service", "account", {})), \
                mock.patch.object(coauthor.secret_backend, "resolve_provider", return_value="macos-keychain"), \
                mock.patch.object(coauthor.secret_backend, "keychain_get", return_value="fixture-credential"), \
                mock.patch.object(coauthor, "_request_json") as request:
            request.return_value = {"status": "completed", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": json.dumps({
                    "assistant_reply": "Applied edit.", "draft": {"body": "Public revision."},
                })},
            ]}]}
            result = coauthor.refine_draft(self.root, self.m, key, {"instruction": "Rewrite"},
                                          backend="responses-api", model="fixture-model")
            self.assertEqual("responses-api", result["backend_used"])
            destination, request_body = request.call_args.args
            self.assertEqual("https://api.openai.com/v1/responses", destination)
            self.assertFalse(request_body["store"])
            with self.assertRaisesRegex(ValueError, "responses-api could not"):
                coauthor.refine_draft(self.root, self.m, key, {"instruction": "Rewrite"},
                                      backend="responses-api", model="fixture-model",
                                      endpoint="https://example.org/v1/responses")
            request.assert_called_once()

    def test_update_roundtrip_preserves_review_sections_and_approval_checks_revision(self):
        proposal = self.proposal()
        ident = proposal["proposal_id"]
        path = self.root / proposal["path"]
        _, initial_body = self.m.split_frontmatter(path.read_text(encoding="utf-8"))
        suffix = initial_body.split("## Provenance\n", 1)[1].rstrip()
        opening = self.inspect(ident)
        new_body = "Rewritten by the user.\n\n- Exact bullet.\n\n    Indented text."
        draft = dict(opening["draft"], title="Final title", body=new_body, topic_key="studio:approval",
                     valid_from="2026-10-01", applies_when="During review", type="procedural")
        current = opening
        for i in range(5):
            current = self.mutate("update", ident, current, {"draft": draft})
            self.assertEqual(draft, current["draft"])
            self.assertEqual(f"wiki/runbooks/{ident}.md", current["target_path"])
            if i == 0:
                saved_revision = current["revision"]
            self.assertEqual(saved_revision, current["revision"])
            raw = path.read_text(encoding="utf-8")
            for heading in ("Summary", "Detail", "Provenance", "Review"):
                self.assertEqual(1, raw.count(f"\n## {heading}\n"))
            self.assertTrue(raw.rstrip().endswith(suffix))
        stale = self.mutate("update", ident, opening, {"draft": draft}, code=1)
        self.assertEqual(coauthor.REVISION_CONFLICT, stale["error"])
        self.assertEqual(coauthor.REVISION_CONFLICT, self.approve(ident, opening["revision"], code=1)["error"])
        approved = self.approve(ident, current["revision"])
        self.assertFalse(path.exists())
        canonical = (self.root / approved["to"]).read_text(encoding="utf-8")
        self.assertEqual(new_body, coauthor.proposal_parts(self.m.split_frontmatter(canonical)[1])[0])
        with closing(self.m.connect_db()) as conn:
            row = conn.execute("SELECT title, status FROM memories WHERE id = ?", (ident,)).fetchone()
            self.assertEqual(("Final title", "active"), tuple(row))

    def test_freeform_with_template_headings_roundtrips_and_conflict_fields_stay_pinned(self):
        note = self.write("inbox/proposals/merge.md", self.m.markdown_with_frontmatter({
            "id": "merge", "title": "Merge title", "status": "proposed", "type": "decision",
            "scope": "global", "sensitivity": "public", "topic_key": "merge:topic",
            "conflict_resolution": True, "change_plan": json.dumps({"operation": "merge", "targets": {}}),
        }, "# Merge title\n\nFreeform detail."))
        opened = self.inspect("merge")
        self.assertEqual("Freeform detail.", opened["draft"]["body"])
        bad = self.mutate("update", "merge", opened, {"topic_key": "other"}, code=1)
        self.assertIn("pins", bad["error"])
        authored = "## Detail\nSpecifics\n\n## Provenance\nAuthor's own section\n\n## Review\nAuthored review."
        result = self.mutate("update", "merge", opened, {"body": authored, "title": "Merge rewrite"})
        result = self.mutate("update", "merge", result, {"body": authored})
        self.assertEqual(authored, result["draft"]["body"])
        self.assertEqual(2, len(list((self.root / "inbox/transactions").glob("coauthor-update-*.json"))))
        meta, body = self.m.split_frontmatter(note.read_text(encoding="utf-8"))
        meta["retained_memory"] = json.dumps({"id": "previous", "path": "wiki/nodes/previous.md"})
        meta["change_plan"] = json.dumps({"operation": "supersede", "targets": {}})
        note.write_text(self.m.markdown_with_frontmatter(meta, body), encoding="utf-8")
        retained = self.inspect("merge")
        self.assertEqual(("keep", coauthor.KEEP_READONLY), (retained["operation"], retained["readonly_reason"]))
        self.assertFalse(retained["editable"])

    def test_capture_promotion_preserves_evidence_and_content_hash(self):
        result = self.m.write_capture_source("text", {
            "text": "Studio evidence\n\nA useful project note.", "knowledge_text": True,
            "project": "studio", "sensitivity": "local-private",
        })
        capture_path = self.root / result["node_paths"][0]
        source_path = self.root / result["source_path"]
        original_source = source_path.read_bytes()
        original_meta, original_body = self.m.split_frontmatter(capture_path.read_text(encoding="utf-8"))
        opened = self.inspect(capture_path)
        key = opened["id"]
        rejected = self.mutate("promote-capture", key, opened, {"sensitivity": "public"}, code=1)
        self.assertIn("below its source", rejected["error"])
        created = self.mutate("promote-capture", key, opened, {
            "body": "Reviewed durable wording.", "topic_key": "studio:subject",
        })
        current, current_body = self.m.split_frontmatter(capture_path.read_text(encoding="utf-8"))
        self.assertEqual(original_body, current_body)
        self.assertEqual(original_meta["content_hash"], current["content_hash"])
        self.assertEqual(created["proposal_id"], current["promoted_proposal_id"])
        self.assertEqual(original_source, source_path.read_bytes())
        self.assertEqual(coauthor.REVISION_CONFLICT,
                         self.mutate("promote-capture", key, opened, opened["draft"], code=1)["error"])
        proposal = self.inspect(created["proposal_id"])
        self.assertEqual(created["revision"], proposal["revision"])
        self.assertEqual([result["source_path"]], proposal["provenance"]["evidence_refs"])
        self.assertEqual(current["source_id"], proposal["provenance"]["source_id"])
        self.assertFalse(self.inspect(key)["editable"])
        with closing(self.m.connect_db()) as conn:
            rows = conn.execute("SELECT id FROM memories WHERE id IN (?, ?)", (key, created["id"]))
            self.assertEqual({key, created["id"]}, {row["id"] for row in rows})

    def test_capture_retry_reuses_proposal_if_interrupted_before_linking(self):
        capture = self.m.write_capture_source("text", {"text": "Recorded evidence.", "project": "studio"})
        path = self.root / capture["node_paths"][0]
        opened = self.inspect(path)
        draft = {"body": "Reviewed wording."}
        with mock.patch.object(coauthor.memory_changes, "_apply_transaction",
                               side_effect=OSError("simulated interruption")):
            with self.assertRaisesRegex(OSError, "simulated interruption"):
                coauthor.promote_capture(self.root, self.m, opened["id"], draft,
                                         if_revision=opened["revision"])
        pending = list((self.root / "inbox/proposals").glob("*.md"))
        self.assertEqual(1, len(pending))
        resumed = self.mutate("promote-capture", opened["id"], opened, draft)
        self.assertEqual(pending[0].stem, resumed["proposal_id"])

    def test_supersede_pins_normalized_text_and_approves_through_existing_workflow(self):
        path = foundation.FoundationTests.memory(self, "existing", project="studio", scope="project",
                                                 topic_key="studio:authority")
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        opening = self.inspect("existing")
        self.assertEqual(digest(path.read_bytes()), opening["revision"])
        rejected = self.mutate("supersede", path, opening, {"project": "elsewhere"}, code=1)
        self.assertIn("pins project", rejected["error"])
        created = self.mutate("supersede", path, opening, {"title": "Replacement", "body": "New guidance."})
        proposal, _ = self.m.split_frontmatter((self.root / created["path"]).read_text(encoding="utf-8"))
        target = json.loads(proposal["change_plan"])["targets"]["existing"]
        self.assertEqual(digest(path.read_text(encoding="utf-8")), target["hash"])
        self.assertNotEqual(target["hash"], opening["revision"])
        result = self.approve(created["id"], created["revision"])
        old, _ = self.m.split_frontmatter(path.read_text(encoding="utf-8"))
        replacement, body = self.m.split_frontmatter((self.root / result["to"]).read_text(encoding="utf-8"))
        self.assertEqual(("superseded", created["id"]), (old["status"], old["superseded_by"]))
        self.assertEqual(["existing"], replacement["supersedes"])
        self.assertEqual("New guidance.", coauthor.proposal_parts(body)[0])
        self.assertEqual(coauthor.REVISION_CONFLICT,
                         self.mutate("supersede", path, opening, {"body": "Stale edit."}, code=1)["error"])

    def test_legacy_global_canonical_without_project_survives_rewrite_and_supersede(self):
        path = self.write("wiki/nodes/legacy.md", self.m.markdown_with_frontmatter({
            "id": "legacy", "title": "Legacy note", "type": "decision", "status": "active",
            "scope": "global", "sensitivity": "public",
        }, "Legacy content."))
        opened = self.inspect(path)
        created = self.mutate("supersede", "legacy", opened, {"body": "First replacement."})
        saved = self.mutate("update", created["id"], created, {"body": "Final replacement."})
        approved = self.approve(saved["id"], saved["revision"])
        self.assertEqual("active", approved["status"])
        self.assertEqual("superseded", self.m.split_frontmatter(path.read_text())[0]["status"])


if __name__ == "__main__":
    unittest.main()
