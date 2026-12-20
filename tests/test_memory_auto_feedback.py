from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
import unittest
from unittest.mock import patch

import test_memory_obsidian as obsidian
import memory_changes
import memory_delegation
import memory_evolve
import memory_feedback as feedback
from memory_episodes import digest, import_episode, vault_lock
from memory_metrics import recall_health
from memory_trace import append_pack


class AutoFeedbackTests(unittest.TestCase):
    setUp = obsidian.ObsidianTests.setUp
    memory = obsidian.ObsidianTests.memory
    write = obsidian.ObsidianTests.write
    install_cli = obsidian.ObsidianTests.install_cli
    run_git = obsidian.ObsidianTests.run_git
    command = obsidian.ObsidianTests.command

    def vote(self, ident, verdict="helpful", **kwargs):
        request = dict(id=ident, verdict=verdict, agent="codex",
                       evidence="Local regression test verified the recorded command.")
        request.update(kwargs)
        reply = self.m.call_tool("memory.feedback", request)
        return json.loads(reply["content"][0]["text"])

    def read(self, ident, **kwargs):
        return self.m.get_memory(dict(id=ident, **kwargs))["item"]["feedback"]

    def search(self, **kwargs):
        return self.m.search_memories(dict(query="sharedneedle", explain=True, **kwargs))["items"]

    def test_legacy_replay_dedup_caps_and_human_override(self):
        self.install_cli()
        self.memory("prop_feedback")
        self.write("logs/feedback.jsonl", json.dumps(dict(
            memory_id="prop_feedback", signal="helpful", updated_at="2020-01-01",
        )) + "\n")
        for index in range(10):
            self.assertEqual(index > 0, self.vote("prop_feedback", session_key="shared-session")["duplicate"])
        self.assertEqual(1, self.read("prop_feedback")["agent_helpful"])
        for index in range(10):
            self.vote("prop_feedback", session_key=f"session-{index}")
        self.assertFalse(self.vote("prop_feedback")["duplicate"])
        self.assertTrue(self.vote("prop_feedback", agent="claude_code")["duplicate"])
        counts = self.read("prop_feedback")
        self.assertEqual((1, 12, 3.0), (counts["human_helpful"], counts["agent_helpful"], counts["effective_score"]))

        for index in range(6):
            options = dict(session_key=f"deep-read-{index}")
            self.search(**options)
            self.read("prop_feedback", **options)
        self.assertEqual(3.6, self.read("prop_feedback")["effective_score"])
        self.memory("prop_override")
        for index in range(6):
            self.vote("prop_override", session_key=f"override-{index}")
        self.search(session_key="deep-read-override")
        self.read("prop_override", session_key="deep-read-override")
        result = self.command("hygiene", "feedback", "prop_override", "--misleading", "--json")
        self.assertTrue(result["demoted"])
        counts = self.read("prop_override")
        self.assertEqual((6, 1, -1.0), (counts["agent_helpful"], counts["followup_gets"], counts["effective_score"]))

    def test_get_after_pack_search_navigation_and_read_only_simulation(self):
        self.memory("prop_read", "alpha", "project")
        preview = self.m.context_pack(dict(task="sharedneedle", project="alpha", record_log=False))
        self.assertIn("prop_read", preview["source_ids"])
        self.assertFalse((self.root / "logs").exists())
        self.assertFalse((self.root / "indexes").exists())
        self.assertEqual(0, self.read("prop_read")["followup_gets"])
        self.assertFalse((self.root / feedback.FEEDBACK_LOG).exists())

        self.m.context_pack(dict(task="sharedneedle", project="alpha", session_key="pack-session"))
        for mode in ("off", "all"):
            with patch.dict(os.environ, AMH_V11=mode):
                denied = self.m.get_memory(dict(id="prop_read", project="beta", session_key="pack-session"))
                self.assertEqual("deny", denied["access"])
        self.assertFalse((self.root / feedback.FEEDBACK_LOG).exists())
        self.assertEqual(0, self.read("prop_read", project="alpha", session_key="other-session")["followup_gets"])
        for _ in range(3):
            counts = self.read("prop_read", project="alpha", session_key="pack-session")
            self.assertEqual((1, 1), (counts["followup_gets"], counts["pack_exposures"]))
        self.search(project="alpha", session_key="search-session")
        self.assertEqual(2, self.read("prop_read", project="alpha", session_key="search-session")["followup_gets"])
        self.write("policies/export-rules.yaml",
                   (obsidian.foundation.ROOT / "policies/export-rules.yaml").read_text())
        self.m.call_tool("memory.navigation", dict(project="alpha", session_key="navigation-session"))
        self.assertEqual(3, self.read("prop_read", project="alpha", session_key="navigation-session")["followup_gets"])
        self.assertEqual(3, self.read("prop_read", agent="claude_code", project="alpha")["followup_gets"])

    def test_low_utility_exposures_skip_rules_preferences_and_engaged_memories(self):
        for ident, kind, authority in [
            ("ignored", "knowledge_node", "inferred"), ("used", "knowledge_node", "inferred"),
            ("rule", "project_rule", "inferred"), ("pref", "preference", "inferred"),
            ("hard", "knowledge_node", "hard_rule"),
        ]:
            self.memory(ident, type=kind, authority_level=authority)
        for index in range(10):
            self.search(session_key=f"sample-{index}")
        self.read("used", session_key="sample-9")
        report = recall_health(self.root, self.m)
        self.assertEqual([("ignored", 10)], [(item["id"], item["recalls"]) for item in report["low_utility_recalls"]])
        self.assertEqual(1, report["followup_gets"])

    @patch.dict(os.environ, AMH_V11="off")  # Legacy exposure suppression contract
    def test_pack_suppression_and_on_demand_restoration(self):
        self.install_cli()
        fixtures = {
            "ignored": self.memory("ignored", title="decision sharedneedle", type="knowledge_node"),
            "direct": self.memory("direct", title="decision sharedneedle", type="knowledge_node"),
            "pinned": self.memory("pinned", title="decision sharedneedle", type="knowledge_node"),
            "rule": self.memory("rule", title="secret memory rule", type="project_rule"),
            "pref": self.memory("pref", title="communication preference", type="preference"),
            "hard": self.memory("hard", title="pitfalls risks", authority_level="hard_rule"),
        }
        old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        self.write(feedback.RECALL_LOG, "".join(json.dumps({
            "recall_id": f"pack-{index}", "agent": "codex", "tool": "context_pack",
            "source_ids": list(fixtures), "created_at": old,
        }) + "\n" for index in range(10)))
        pack = lambda **args: self.m.context_pack(dict(task="sharedneedle", budget_tokens=12000, explain=True, **args))

        initial = pack()
        suppressed = ["direct", "ignored", "pinned"]
        self.assertEqual(suppressed, initial["suppressed_low_utility_ids"])
        self.assertTrue({"rule", "pref", "hard"} <= set(initial["source_ids"]))
        self.assertTrue(set(suppressed).isdisjoint(initial["source_ids"]))
        self.assertEqual(10, self.m.pack_activity().exposures["ignored"])
        self.assertTrue(set(suppressed) <= set(pack(include_demoted=True, record_log=False)["source_ids"]))
        via_mcp = self.m.call_tool("memory.context_pack", dict(task="sharedneedle", explain=True, record_log=False))
        self.assertEqual(suppressed, json.loads(via_mcp["content"][-1]["text"])["suppressed_low_utility_ids"])
        self.assertEqual(suppressed, [row["id"] for row in recall_health(self.root, self.m)["auto_suppressed_from_pack"]])
        self.assertIn("ignored", {item["id"] for item in self.m.search_memories(
            {"query": "sharedneedle", "record_log": False})["items"]})
        self.write("policies/export-rules.yaml",
                   (obsidian.foundation.ROOT / "policies/export-rules.yaml").read_text())
        navigation = self.m.call_tool("memory.navigation", {"project": "alpha", "record_log": False})
        self.assertIn("ignored", navigation["content"][0]["text"])

        before = {key: path.read_bytes() for key, path in fixtures.items()}
        self.assertEqual(0, self.read("direct", record_log=False)["followup_gets"])
        self.assertEqual(1, self.read("direct", session_key="new-session")["followup_gets"])
        self.assertEqual(1, self.read("direct", session_key="new-session")["followup_gets"])
        self.command("hygiene", "feedback", "ignored", "--helpful", "--json")
        self.assertEqual(before, {key: path.read_bytes() for key, path in fixtures.items()})
        self.memory("pinned", title="decision sharedneedle", type="knowledge_node", pack_pin=True)
        restored = pack(record_log=False)
        self.assertEqual([], restored["suppressed_low_utility_ids"])
        self.assertTrue(set(suppressed) <= set(restored["source_ids"]))

    def test_clean_core_redaction_probe_preserves_blind_reference_suppression(self):
        self.memory("profile_user", type="profile", title="User Profile", sensitivity="local-private")
        options = dict(task="User Profile", agent="codex", retrieval="lexical", record_log=False)
        self.assertIn("profile_user", self.m.context_pack(options)["source_ids"])
        for n in range(self.m.pack_activity().threshold):
            append_pack(self.root, dict(pack_id=f"probe-{n}", agent="codex",
                                        pack_reference_ids=["profile_user"]))
        self.assertNotIn("profile_user", self.m.context_pack(options)["source_ids"])
        probe = self.m.context_pack(dict(options, include_demoted=True))
        profile = next(item for item in probe["items"] if item["id"] == "profile_user")
        self.assertEqual(("reference", "reference"), (profile["access"], profile["render_kind"]))
        self.assertNotIn("sharedneedle", json.dumps(probe))
        self.assertNotIn("profile_user", self.m.context_pack(options)["source_ids"])

    @patch.dict(os.environ, AMH_V11="off")
    def test_demoted_profile_does_not_expose_runtime_yaml_in_default_packs(self):
        self.memory("profile_user", type="profile", title="user profile", sensitivity="local-private")
        self.memory("project_rule", type="project_rule", project="example-project", scope="project",
                    title="Project Rules")
        self.write("policies/extra.yml", "# memory context overview rules\nprobe: hidden-marker\n")
        opts = dict(task="Update Example Project architecture docs", project="example-project",
                    agent="codex", retrieval="lexical", budget_tokens=12000, record_log=False, explain=True)
        cold = self.m.context_pack(opts)
        self.assertIn("profile_user", cold["source_ids"])
        for n in range(self.m.pack_activity().threshold):
            append_pack(self.root, dict(pack_id=f"probe-{n}", agent="codex",
                                        pack_reference_ids=["profile_user"]))
        warm = self.m.context_pack(opts)
        self.assertIn("profile_user", warm["suppressed_low_utility_ids"])
        self.assertNotIn("profile_user", warm["source_ids"])
        policy = self.m.load_policy()
        policy["agents"]["codex"].update(max_sensitivity="confidential", sensitive_access="allow")
        with patch.object(self.m, "load_policy", return_value=policy):
            authorized = self.m.context_pack(dict(opts, task="Review extra.yml context"))
        for pack in (cold, warm, authorized, self.m.context_pack(dict(opts, include_demoted=True))):
            self.assertIn("project_rule", pack["source_ids"])
            self.assertFalse(any(i.endswith((".yaml", ".yml")) for i in pack["source_ids"]))
            self.assertNotIn("hidden-marker", pack["content"])
        named = self.m.context_pack(dict(opts, task="Review extra.yml context"))
        self.assertIn("policies/extra.yml", named["source_ids"])
        self.assertNotIn("hidden-marker", named["content"])
        self.assertEqual("reference", self.m.get_memory(
            dict(id_or_path="policies/agent-permissions.yaml", record_log=False))["item"]["access"])

    @patch.dict(os.environ, AMH_V11="off")  # Legacy exposure suppression contract
    def test_blind_stubs_replay_old_audits_and_respect_agent_access(self):
        self.install_cli()
        policy = self.root / "policies/staleness-thresholds.yaml"
        policy.write_text(policy.read_text().replace("low_utility_pack_exposures: 10", "low_utility_pack_exposures: 3"))
        self.memory("profile_user", type="profile", title="user profile", sensitivity="local-private")
        self.memory("reference_pref", type="preference", title="communication preference", sensitivity="local-private")
        policy_id = "policies/fixture.yaml"
        self.write(policy_id, "# context overview rules\nfixture: true\n")
        old = ["profile_user", "reference_pref", policy_id]
        for index in range(2):
            append_pack(self.root, {"pack_id": f"legacy-{index}", "agent": "codex", "source_ids": old,
                                    "telemetry_source_ids": [],
                                    "explanations": [{"id": ident, "warnings": ["reference_only"]} for ident in old]})
        options = dict(task="fixture context", budget_tokens=12000, explain=True)
        third = self.m.context_pack(options)
        self.assertTrue(set(old) <= set(third["source_ids"]))
        self.assertEqual(set(old), set(list(feedback.records(self.root, feedback.RECALL_LOG))[-1]["pack_reference_ids"]) & set(old))
        self.assertEqual(sorted(old), self.m.context_pack(options)["suppressed_low_utility_ids"])
        self.assertEqual(3, self.m.pack_activity().references["codex"]["profile_user"])
        other = self.m.context_pack(dict(options, agent="workbuddy", record_log=False))
        self.assertTrue(set(old) <= set(other["source_ids"]))
        self.assertNotIn("profile_user", self.m.context_pack(dict(options, agent="chatgpt", include_demoted=True,
                                                               record_log=False))["source_ids"])
        self.assertEqual("reference", self.m.get_memory({"id": "profile_user"})["item"]["access"])
        self.assertEqual([], list(feedback.feedback_events(self.root)))

        # A read under newly authorized access clears that agent's stub history gate.
        original = self.m.load_policy
        with patch.object(self.m, "load_policy", lambda: {
            "agents": {**original()["agents"], "codex": {"max_sensitivity": "local-private", "sensitive_access": "allow"}},
        }):
            self.assertEqual(1, self.read("profile_user")["followup_gets"])
        self.command("hygiene", "feedback", policy_id, "--helpful", "--json")
        self.memory("reference_pref", type="preference", title="communication preference",
                    sensitivity="local-private", pack_pin=True)
        self.assertTrue(set(old) <= set(self.m.context_pack(dict(options, record_log=False))["source_ids"]))
        self.assertEqual([], recall_health(self.root, self.m)["auto_suppressed_from_pack"])

    def test_verified_entry_enforces_policy_evidence_binding_and_canonical_id(self):
        self.memory("prop_allowed")
        blocked = self.memory("prop_restricted", agent_visibility={"codex": False})
        self.memory("prop_proposed", status="proposed")
        self.write("inbox/proposals/prop_noncanonical.md",
                   self.m.markdown_with_frontmatter({"id": "prop_noncanonical", "sensitivity": "public"}, "Fixture"))
        for options in (
            dict(agent="unknown"), dict(agent="openclaw"), dict(agent="chatgpt"), dict(agent="gemini"),
            dict(id="prop_restricted"), dict(id="prop_missing"), dict(id=blocked.relative_to(self.root).as_posix()),
            dict(id="prop_noncanonical"), dict(id="prop_proposed"),
            dict(evidence="too short"), dict(evidence="Checked locally\nresult was OK"),
            dict(evidence="Run passed with the password=" + "SyntheticCredential123"),
        ):
            with self.subTest(options=options), self.assertRaises((ValueError, PermissionError)):
                self.vote(options.get("id", "prop_allowed"), **options)
        token, _ = memory_delegation.issue(self.root, "codex", self.m.agent_policy("codex"), "feedback-worker")
        with self.assertRaises(memory_delegation.DelegationError):
            self.vote("prop_allowed", delegation_token=token)
        with patch.dict("os.environ", {"AGENT_MEMORY_BOUND_AGENT": "workbuddy"}):
            with self.assertRaises(PermissionError):
                self.vote("prop_allowed", agent="codex")
        self.assertFalse((self.root / feedback.FEEDBACK_LOG).exists())
        self.assertTrue(self.vote("prop_allowed", agent="workbuddy")["ok"])

    def test_recent_recall_and_supersede_attribute_corrections_and_lineage(self):
        self.install_cli()
        old = self.memory("prop_old", "alpha", "project")
        self.memory("prop_recall", "alpha", "project")
        self.memory("prop_source", "alpha", "project")
        self.memory("prop_never", "alpha", "project")
        self.search(project="alpha", session_key="changes")
        self.command("memory", "recall", "prop_recall", "--reason", "Test invalidated this reference", "--json")
        plan = dict(operation="supersede", targets={"prop_old": {
            "path": old.relative_to(self.root).as_posix(), "hash": digest(old.read_text()),
        }})
        proposal = dict(id="prop_new", type="knowledge_node", title="Corrected command",
                        project="alpha", scope="project", status="proposed", sensitivity="public",
                        evidence_refs=["memory:prop_source"], change_plan=json.dumps(plan))
        self.write("inbox/proposals/prop_new.md",
                   self.m.markdown_with_frontmatter(proposal, "This revised reference uses the supported workflow."))
        self.command("proposals", "approve", "prop_new", "--exact")
        rows = list(feedback.feedback_events(self.root))
        self.assertEqual({("prop_recall", "lifecycle_correction", "misleading"),
                          ("prop_old", "lifecycle_correction", "misleading"),
                          ("prop_source", "lineage_reuse", "helpful")},
                         {(e["memory_id"], e["signal_source"], e["verdict"]) for e in rows})
        with vault_lock(self.root):
            self.assertEqual([], feedback.record(self.root, rows))
            with patch.object(feedback, "record", side_effect=OSError("synthetic append failure")):
                with self.assertRaises(OSError):
                    memory_changes.recall(self.root, self.m, "prop_never", "Bad reference")
            memory_changes.recover(self.root)
            memory_changes.recover(self.root)
        records = [e for e in feedback.feedback_events(self.root) if e["memory_id"] == "prop_never"]
        self.assertEqual(1, len(records))
        self.assertIn("recall by recall-prop_never", records[0]["evidence"])

    def test_merge_reuses_reviewed_sources_and_old_exposures_do_not_trigger_correction(self):
        self.install_cli()
        targets = {}
        for ident in ("prop_left", "prop_right"):
            path = self.memory(ident, "alpha", "project")
            targets[ident] = {"path": path.relative_to(self.root).as_posix(), "hash": digest(path.read_text())}
        self.memory("prop_older", "alpha", "project")
        self.write(feedback.RECALL_LOG, json.dumps({
            "recall_id": "old-pack", "agent": "codex", "project": "alpha",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=15)).isoformat(),
            "source_ids": ["prop_older"],
        }) + "\n")
        self.command("memory", "recall", "prop_older", "--reason", "This reference was replaced", "--json")
        record = dict(id="prop_merged", type="knowledge_node", title="Merged references",
                      project="alpha", scope="project", status="proposed", sensitivity="public",
                      change_plan=json.dumps(dict(operation="merge", targets=targets)))
        self.write("inbox/proposals/prop_merged.md",
                   self.m.markdown_with_frontmatter(record, "This consolidated reference uses both sources."))
        self.command("proposals", "approve", "prop_merged", "--exact")
        rows = list(feedback.feedback_events(self.root))
        self.assertEqual({("prop_left", "lineage_reuse"), ("prop_right", "lineage_reuse")},
                         {(e["memory_id"], e["signal_source"]) for e in rows})

    def test_episode_preview_apply_requires_explicit_id_and_real_tool_result(self):
        self.install_cli()
        for ident in ("prop_verified", "prop_failed", "prop_unproven"):
            self.memory(ident, "alpha", "project")
        self.search(project="alpha", session_key="episode-1")
        now = datetime.now(timezone.utc) + timedelta(seconds=1)
        events = []
        for i, (ident, status) in enumerate((("prop_verified", 0), ("prop_failed", 2),
                                            ("prop_unproven", None), ("prop_verified_alias", 1))):
            shared = dict(session_id="episode-1", timestamp=now.isoformat(), agent="codex", tool_name="exec_command",
                          tool_call_id=f"call-{i}")
            events.append(dict(shared, event_id=f"request-{i}", kind="tool_call", content=f"Check memory:{ident}"))
            event = dict(shared, event_id=f"result-{i}", kind="tool_result", content="Local check finished.")
            if status is not None:
                event["exit_code"] = status
            events.append(event)
        source = self.write("fixture.jsonl", "\n".join(map(json.dumps, events)) + "\n")
        import_episode(self.root, source, "alpha")
        argv = ("hygiene", "auto-feedback", "--project", "alpha", "--json")
        preview = self.command(*argv)
        self.assertEqual({"prop_verified": "helpful", "prop_failed": "misleading"},
                         {item["memory_id"]: item["verdict"] for item in preview["candidates"]})
        self.assertFalse((self.root / feedback.FEEDBACK_LOG).exists())
        applied = self.command(*argv, "--apply", "--if-preview", preview["preview_revision"])
        self.assertEqual(2, len(applied["candidates"]))
        self.assertEqual([], self.command(*argv, "--apply")["candidates"])
        self.assertEqual(1, self.read("prop_verified", record_log=False)["agent_helpful"])
        self.assertEqual(1, self.read("prop_failed", record_log=False)["agent_misleading"])

    def test_staleness_demotion_protection_and_renewal_require_verified_signal(self):
        self.install_cli()
        self.memory("prop_aged")
        self.memory("prop_fresh", updated_at=datetime.now(timezone.utc).date().isoformat())
        self.assertEqual("prop_fresh", self.search()[0]["id"])
        for session in ("renew-1", "renew-2"):
            self.m.context_pack(dict(task="sharedneedle", session_key=session))
            self.read("prop_aged", session_key=session)
        self.assertEqual([], memory_evolve.renew(self.root, self.m, min_helpful=0)["eligible"])
        self.vote("prop_aged", session_key="helped")
        self.assertEqual("prop_aged", self.search()[0]["id"])
        self.assertEqual(["prop_aged"], [candidate["id"] for candidate in memory_evolve.renew(self.root, self.m)["eligible"]])
        for index in range(2):
            self.vote("prop_fresh", "misleading", session_key=f"failed-{index}")
        indexed = {item["id"]: item for item in self.search()}
        self.assertIn("feedback_demoted", indexed["prop_fresh"]["explanation"]["warnings"])
        self.command("hygiene", "feedback", "prop_aged", "--misleading", "--json")
        indexed = {item["id"]: item for item in self.search()}
        self.assertIn("staleness_demoted", indexed["prop_aged"]["explanation"]["warnings"])
        self.assertIn("feedback_demoted", indexed["prop_aged"]["explanation"]["warnings"])
        self.assertEqual([], memory_evolve.renew(self.root, self.m)["eligible"])
        with closing(self.m.connect_db()) as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(memory_feedback_buckets)")}
        self.assertTrue(set(feedback.BUCKETS).issubset(columns))
