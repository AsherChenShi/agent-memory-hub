import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
GATE = ".github/workflows/team-memory-gate.yml"


class TeamPRTests(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.base = Path(fixture.name).resolve()
        self.personal = self.base / "personal"
        self.team = self.base / "team"
        self.home = self.base / "git-home"
        self.home.mkdir()
        self.env = {**os.environ, "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home),
                    "PYTHONDONTWRITEBYTECODE": "1"}
        gitconfig = self.home / ".gitconfig"
        gitconfig.write_text("[user]\n  name = Fixture Author\n  email = fixture@example.com\n")
        shutil.copytree(ROOT / "bin", self.personal / "bin")
        shutil.copytree(ROOT / "scripts", self.personal / "scripts",
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.cli = self.personal / "bin/agent-memory-cli"

    def run_cli(self, *args, expected=0, env=None):
        proc = subprocess.run([sys.executable, str(self.cli), "team", *map(str, args), "--json"],
                              cwd=self.personal, env=env or self.env, capture_output=True, text=True)
        self.assertEqual(expected, proc.returncode, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.team), *args], env=self.env, text=True).strip()

    def note(self, vault, path, ident, sensitivity="public", *, body="Review release notes before packaging.",
             extra="", status="active"):
        text = f"id: {ident}\ntitle: Release review\ntype: decision\nstatus: {status}\n"
        if sensitivity is not None:
            text += f"sensitivity: {sensitivity}\n"
        return self.write(vault, path, f"---\n{text}{extra}---\n\n{body}\n")

    @staticmethod
    def write(vault, path, text):
        path = vault / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def init_team(self, commit=False):
        return self.run_cli("init-vault", self.team, "--project", "delivery",
                            *(["--git-init"] if commit else []))

    def test_init_vault_and_check_empty_skeleton(self):
        self.assertTrue(self.init_team()["ok"])
        for path in ("wiki/decisions", "wiki/pitfalls", "wiki/nodes", "wiki/runbooks", "projects/delivery"):
            self.assertEqual([".gitkeep"], [item.name for item in (self.team / path).iterdir()])
        self.assertFalse((self.team / ".git").exists())
        self.assertIn("require_enabled: true", (self.team / GATE).read_text())
        self.assertEqual({"ok": True, "enabled": True, "violations": [], "warnings": []},
                         self.run_cli("check-gate", "--vault", self.team, "--strict"))
        self.assertEqual("INVALID_TARGET", self.run_cli("init-vault", self.team, expected=1)["error"])
        self.assertEqual("INVALID_TARGET", self.run_cli("init-vault", self.personal / "child",
                                                       expected=1)["error"])

    def test_project_public_proposal_commits_only_the_export_on_a_dedicated_branch(self):
        init_sha = self.init_team(commit=True)["commit_sha"]
        self.assertEqual(init_sha, self.git("rev-parse", "HEAD"))
        self.assertEqual("team-memory@example.com", self.git("log", "-1", "--format=%ae"))
        self.note(self.team, "wiki/decisions/prior.md", "prior", extra="topic_key: release:review\n")
        self.git("add", "wiki/decisions/prior.md")
        self.git("commit", "-qm", "Seed a comparable note")
        base = self.git("rev-parse", "HEAD")
        source = self.note(self.personal, "inbox/proposals/review.md", "review", "project-public",
                           extra='topic_key: release:review\nevidence_refs: ["internal-ref"]\n'
                                 'task: internal customer detail\ncreated_at: 2026-11-29\n',
                           status="proposed", body="# Release review\n\n## Summary\nDuplicate summary\n\n"
                           "## Detail\nReview release notes before packaging.\n\n## Provenance\n"
                           "- Task: internal customer detail\n\n## Review\n"
                           "- Proposed durable memory; requires human approval to become canonical.")
        before = source.read_bytes()
        description = self.base / "pull-request.md"
        result = self.run_cli("export-pr", "review", "--team-vault", self.team,
                              "--branch", "reviews/release", "--commit", "--out-pr", description,
                              env={**self.env, "GIT_DIR": str(self.personal / ".git"),
                                   "GIT_WORK_TREE": str(self.personal)})
        self.assertEqual("reviews/release", self.git("branch", "--show-current"))
        self.assertEqual(base, self.git("rev-parse", "HEAD^"))
        self.assertEqual(result["commit_sha"], self.git("rev-parse", "HEAD"))
        self.assertEqual(result["path"], self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"))
        self.assertEqual({}, {name: True for name in ("logs", "indexes", ".git") if (self.personal / name).exists()})
        self.assertEqual(before, source.read_bytes())
        exported = (self.team / result["path"]).read_text()
        self.assertIn('status: "active"', exported)
        self.assertIn("Review release notes before packaging.", exported)
        for value in ("internal-ref", "internal customer detail", "## Provenance", "## Review", "Duplicate summary"):
            self.assertNotIn(value, exported + result["pr_markdown"])
        self.assertEqual("prior", result["similar"][0]["id"])
        self.assertEqual("release:review", result["topic_conflicts"][0]["topic_key"])
        self.assertEqual(result["pr_markdown"], description.read_text())
        for label in ("Evidence: 1", "Sensitivity check: PASS", "Secret scan: PASS", "Topic conflict"):
            self.assertIn(label, result["pr_markdown"])
        gate = self.run_cli("check-gate", "--vault", self.team, "--strict")
        self.assertEqual({"SIMILAR_MEMORY", "TOPIC_CONFLICT"}, {warning["code"] for warning in gate["warnings"]})

    def test_exports_active_project_note_without_git(self):
        self.init_team()
        source = self.note(self.personal, "projects/delivery/release.md", "release")
        result = self.run_cli("export-pr", "release", "--team-vault", self.team)
        self.assertEqual(source.relative_to(self.personal).as_posix(), result["path"])
        self.assertIsNone(result["commit_sha"])
        self.assertEqual("ID_EXISTS", self.run_cli("export-pr", "release", "--team-vault", self.team,
                                                   expected=1)["error"])
        self.assertTrue(self.run_cli("check-gate", "--vault", self.team, "--strict")["ok"])

    def test_blocks_every_private_label_missing_label_and_every_scan_rule(self):
        base = self.init_team(commit=True)["commit_sha"]
        cases = [
            (name, sensitivity, "", "ordinary body", "SENSITIVITY_DENIED")
            for name, sensitivity in [("private", "local-private"), ("confidential", "confidential"),
                                      ("secret", "secret"), ("missing", None), ("unknown", "other")]
        ]
        prefix_secret = "gh" + "p_" + "a" * 36
        entropy_secret = "A1b2C3d4E5f6" + "G7h8J9k0L2m3N4p5"
        cases.extend([
            ("metadata", "public", f"ignored_value: {prefix_secret}\n", "ordinary body", "SECRET_DETECTED"),
            ("body", "project-public", "", entropy_secret, "SECRET_DETECTED"),
        ])
        for ident, sensitivity, extra, body, expected in cases:
            with self.subTest(ident=ident):
                self.note(self.personal, f"inbox/proposals/{ident}.md", ident, sensitivity, extra=extra, body=body)
                output = self.base / f"{ident}.md"
                result = self.run_cli("export-pr", ident, "--team-vault", self.team, "--commit",
                                      "--out-pr", output, expected=1)
                self.assertEqual(expected, result["error"])
                self.assertFalse(output.exists())
                self.assertEqual(base, self.git("rev-parse", "HEAD"))
                self.assertEqual("main", self.git("branch", "--format=%(refname:short)"))
                self.assertEqual("", self.git("status", "--porcelain"))
        self.write(self.personal, "wiki/nodes/body-only.md", "# No frontmatter")
        result = self.run_cli("export-pr", "body-only", "--team-vault", self.team, "--commit", expected=1)
        self.assertEqual("SENSITIVITY_DENIED", result["error"])
        self.assertEqual(base, self.git("rev-parse", "HEAD"))

    def test_strict_gate_checks_all_notes_and_policy_ceiling(self):
        self.init_team()
        self.note(self.team, "wiki/nodes/public.md", "public")
        self.assertTrue(self.run_cli("check-gate", "--vault", self.team, "--strict")["ok"])
        self.note(self.team, "wiki/.hidden/private.md", "private", "local-private", status="superseded")
        self.note(self.team, "projects/delivery/nolabel.md", "nolabel", None)
        self.note(self.team, "projects/delivery/secret.md", "secret", body="gh" + "p_" + "b" * 36)
        self.write(self.team, "wiki/nodes/invalid.md", "---\nsensitivity: public\ntags: [one,, two]\n---\n")
        self.write(self.team, "wiki/nodes/duplicate.md", "---\nsensitivity: secret\nsensitivity: public\n---\n")
        self.write(self.team, "wiki/nodes/comment.md", "---\nsensitivity: public#confidential\n---\n")
        loose = self.run_cli("check-gate", "--vault", self.team)
        strict = self.run_cli("check-gate", "--vault", self.team, "--strict", expected=1)
        self.assertEqual(loose, strict)
        self.assertEqual({
            ("wiki/.hidden/private.md", "SENSITIVITY_DENIED"),
            ("projects/delivery/nolabel.md", "SENSITIVITY_DENIED"),
            ("projects/delivery/secret.md", "SECRET_DETECTED"),
            ("wiki/nodes/invalid.md", "INVALID_FRONTMATTER"),
            ("wiki/nodes/duplicate.md", "INVALID_FRONTMATTER"),
            ("wiki/nodes/comment.md", "INVALID_FRONTMATTER"),
        }, {(entry["path"], entry["code"]) for entry in strict["violations"]})
        self.write(self.team, "policies/team-vault.yaml",
                   'version: 1\nenabled: true\nallowed_sensitivities: ["local-private"]\n')
        strict = self.run_cli("check-gate", "--vault", self.team, "--strict", expected=1)
        self.assertEqual("INVALID_POLICY", strict["violations"][0]["code"])

    def test_refuses_symlinked_tree_and_existing_pr_output(self):
        self.init_team()
        source = self.note(self.personal, "wiki/nodes/shared.md", "shared")
        self.assertEqual("INVALID_PR_PATH", self.run_cli("export-pr", "shared", "--team-vault", self.team,
                                                          "--out-pr", source, expected=1)["error"])
        alias = self.team / "wiki/nodes/alias.md"
        alias.symlink_to(source)
        gate = self.run_cli("check-gate", "--vault", self.team, "--strict", expected=1)
        self.assertEqual([{"code": "UNSAFE_MEMORY_TREE"}], gate["violations"])

    def test_commit_failure_restores_branch_index_and_output(self):
        base = self.init_team(commit=True)["commit_sha"]
        self.note(self.personal, "wiki/nodes/review.md", "review")
        hook = self.team / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        output = self.base / "description.md"
        result = self.run_cli("export-pr", "review", "--team-vault", self.team, "--commit",
                              "--out-pr", output, expected=1)
        self.assertEqual("GIT_FAILED", result["error"])
        self.assertEqual(base, self.git("rev-parse", "HEAD"))
        self.assertEqual("main", self.git("branch", "--format=%(refname:short)"))
        self.assertEqual("", self.git("status", "--porcelain"))
        self.assertFalse(output.exists())

    def test_refuses_git_metadata_outside_the_destination(self):
        self.init_team()
        self.note(self.personal, "wiki/nodes/review.md", "review")
        git_dir = self.team / ".git"
        git_dir.write_text(f"gitdir: {self.personal / '.git'}\n")
        result = self.run_cli("export-pr", "review", "--team-vault", self.team, "--commit", expected=1)
        self.assertEqual("INVALID_TARGET", result["error"])
        self.assertFalse((self.personal / ".git").exists())
        self.assertFalse((self.team / "wiki/decisions/review.md").exists())

    def test_invalid_target_changes_and_branch_do_not_write(self):
        self.init_team(commit=True)
        self.note(self.personal, "wiki/nodes/review.md", "review")
        result = self.run_cli("export-pr", "review", "--team-vault", self.team, "--commit",
                              "--branch=--orphan", expected=1)
        self.assertEqual("INVALID_BRANCH", result["error"])
        untracked = self.write(self.team, "pending.txt", "existing changes")
        result = self.run_cli("export-pr", "review", "--team-vault", self.team, "--commit", expected=1)
        self.assertEqual("DIRTY_TEAM_VAULT", result["error"])
        self.assertEqual("existing changes", untracked.read_text())
        self.assertFalse((self.team / "wiki/decisions/review.md").exists())
