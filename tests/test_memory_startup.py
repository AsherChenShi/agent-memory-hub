import json
from pathlib import Path
import sys
import tempfile
import unittest
import test_memory_foundation as foundation
sys.path.insert(0, str(foundation.ROOT / 'scripts'))
import memory_dream as dream
import memory_episodes as episodes
import memory_native_task as native_task
import memory_startup as startup
import memory_views as views


class StartupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / 'docs/startup').mkdir(parents=True)
        for name, profile in startup.PROFILES.items():
            body = (foundation.ROOT / profile['source']).read_text(encoding='utf-8')
            (self.root / profile['source']).write_text(body, encoding='utf-8')
            export = self.root / profile['export']
            export.parent.mkdir(parents=True, exist_ok=True)
            export.write_text(startup.render_export(body, name), encoding='utf-8')
        skill = (foundation.ROOT / 'docs/startup/antigravity-skill.md').read_text(encoding='utf-8')
        (self.root / 'docs/startup/antigravity-skill.md').write_text(skill, encoding='utf-8')
        self.body = (self.root / 'docs/startup/codex.md').read_text(encoding='utf-8')
        self.target = self.root / 'client/AGENTS.md'
        self.target.parent.mkdir()

    def test_feedback_rule_syncs_to_all_managed_startup_files_and_skills(self):
        for path in sorted((foundation.ROOT / "docs/startup").glob("*.md")):
            with self.subTest(template=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertEqual(1, text.count("memory.feedback(id=..., verdict=..., evidence=...)"))
                self.assertLess(len(text.splitlines()), startup.STARTUP_SIZE_BUDGET["warn_lines"])
        for agent, profile in startup.PROFILES.items():
            body = (foundation.ROOT / profile["source"]).read_text(encoding="utf-8")
            prior, _, _ = body.partition(startup.FEEDBACK_HEADING)
            updated = startup.update(prior + "\nPersonal rules\n", body, agent)
            self.assertEqual(startup.render(body, agent) + "Personal rules\n", updated)
            self.assertEqual(startup.render_export(body, agent),
                             (foundation.ROOT / profile["export"]).read_text(encoding="utf-8"))

    def test_legacy_migration_preserves_all_other_rule_bytes_and_is_idempotent(self):
        suffix = '\n<!-- thinking-guide:start -->\n我的规则\n<!-- thinking-guide:end -->\n'
        self.target.write_text(self.body + suffix, encoding='utf-8')
        result = startup.sync(self.root, self.target)
        self.assertTrue(result['ok'])
        self.assertEqual(self.target.read_text(encoding='utf-8'), startup.render(self.body) + suffix)
        self.assertFalse(startup.sync(self.root, self.target)['changed'])

    def test_owned_section_updates_without_changing_prefix_or_suffix(self):
        before = 'Personal rules\n\n' + startup.render('old body') + '\nCoding rules\n'
        self.target.write_text(before, encoding='utf-8')
        startup.sync(self.root, self.target)
        self.assertEqual(
            self.target.read_text(encoding='utf-8'),
            'Personal rules\n\n' + startup.render(self.body) + '\nCoding rules\n',
        )

    def test_check_rejects_missing_corrupt_duplicate_and_misordered_sections(self):
        for text in (
            'other rules',
            startup.render(self.body.replace('memory.context_pack', 'missing')),
            startup.render(self.body) * 2,
            startup.END + '\n' + startup.START + '\n',
            startup.START + '\n',
        ):
            with self.subTest(text=text[:30]):
                self.target.write_text(text, encoding='utf-8')
                self.assertFalse(startup.check(self.root, self.target)['ok'])

    def test_unmanaged_rules_are_allowed_but_export_drift_is_still_rejected(self):
        self.target.write_text('other rules\n' + startup.render(self.body) + 'extra rules\n', encoding='utf-8')
        self.assertTrue(startup.check(self.root, self.target)['ok'])
        (self.root / 'exports/codex/AGENTS.md').write_text('wrong export', encoding='utf-8')
        self.assertFalse(startup.check(self.root, self.target)['ok'])

    def test_ambiguous_legacy_and_symlinks_are_not_overwritten(self):
        self.target.write_text('## Shared Memory\nUnknown old instructions\n', encoding='utf-8')
        before = self.target.read_text(encoding='utf-8')
        with self.assertRaises(ValueError):
            startup.sync(self.root, self.target)
        self.assertEqual(self.target.read_text(encoding='utf-8'), before)
        self.target.unlink()
        destination = self.root / 'other'
        destination.write_text('protected', encoding='utf-8')
        self.target.symlink_to(destination)
        with self.assertRaises(ValueError):
            startup.sync(self.root, self.target)
        self.assertEqual(destination.read_text(encoding='utf-8'), 'protected')

    def test_gemini_and_antigravity_profiles_sync_preserve_user_rules_and_aliases(self):
        for agent, alias, expected_marker in (
            ('gemini', 'gemini_cli', 'agent = "gemini_cli"'),
            ('antigravity', 'agy', 'agent = "antigravity"'),
        ):
            with self.subTest(agent=agent):
                target = self.root / f'{agent}/RULES.md'
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text('# User custom rules\n\nKeep me intact.\n', encoding='utf-8')
                synced = startup.sync(self.root, target, agent=alias)
                self.assertTrue(synced['ok'])
                self.assertEqual(synced['agent'], agent)
                self.assertTrue(synced['changed'])
                text = target.read_text(encoding='utf-8')
                self.assertTrue(text.startswith('# User custom rules\n\nKeep me intact.\n'))
                self.assertIn(expected_marker, text)
                self.assertFalse(startup.sync(self.root, target, agent=agent)['changed'])
                self.assertTrue(startup.check(self.root, target, agent=alias)['ok'])

    def test_antigravity_plugin_bundle_sync_check_drift_and_symlink_guard(self):
        plugin_dir = self.root / 'plugins/agent-memory'
        plugin_dir.mkdir(parents=True)
        (plugin_dir / 'mcp_config.json').write_text(json.dumps({
            'mcpServers': {'agent_memory': {
                'command': str(self.root / 'bin/agent-memory-mcp'), 'args': ['serve'],
            }},
        }), encoding='utf-8')
        self.assertFalse(startup.plugin_check(self.root, plugin_dir)['ok'])
        res = startup.plugin_sync(self.root, plugin_dir)
        self.assertTrue(res['ok'])
        self.assertTrue(res['changed'])
        manifest = json.loads((plugin_dir / 'plugin.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['name'], 'agent-memory')
        mcp_cfg = json.loads((plugin_dir / 'mcp_config.json').read_text(encoding='utf-8'))
        self.assertEqual(
            mcp_cfg['mcpServers']['agent_memory'],
            {'command': str(self.root / 'bin/agent-memory-mcp'),
             'args': ['serve', '--default-agent', 'antigravity']},
        )
        skill_text = (plugin_dir / 'skills/agent-memory/SKILL.md').read_text(encoding='utf-8')
        self.assertIn('name: agent-memory', skill_text)
        hooks_cfg = json.loads((plugin_dir / 'hooks.json').read_text(encoding='utf-8'))
        self.assertIn('agent-memory-auto-recall', hooks_cfg)
        self.assertEqual(
            hooks_cfg['agent-memory-auto-recall']['PreInvocation'][0]['command'],
            'python3 ./hooks/auto_recall.py',
        )
        self.assertTrue((plugin_dir / 'hooks/auto_recall.py').exists())
        self.assertIn('seen_source_ids', (plugin_dir / 'hooks/auto_recall.py').read_text(encoding='utf-8'))
        self.assertIn('agent = "antigravity"', (plugin_dir / 'rules/AGENTS.md').read_text(encoding='utf-8'))
        # Idempotent re-sync
        self.assertFalse(startup.plugin_sync(self.root, plugin_dir)['changed'])
        # Drift detection
        (plugin_dir / 'mcp_config.json').write_text('{}', encoding='utf-8')
        self.assertFalse(startup.plugin_check(self.root, plugin_dir)['ok'])
        # Symlink refusal
        linked = self.root / 'plugins/symlinked-agent-memory'
        linked.symlink_to(plugin_dir)
        with self.assertRaises(ValueError):
            startup.plugin_sync(self.root, linked)

    def test_gemini_mcp_sync_preserves_existing_settings_and_rejects_symlinks(self):
        settings = self.root / 'gemini/settings.json'
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(
            json.dumps({'theme': 'dark', 'mcpServers': {
                'other': {'command': 'echo'},
                'agent_memory': {'command': str(self.root / 'bin/agent-memory-mcp'), 'args': ['serve']},
            }}),
            encoding='utf-8',
        )
        self.assertFalse(startup.gemini_mcp_check(self.root, settings)['ok'])
        res = startup.gemini_mcp_sync(self.root, settings)
        self.assertTrue(res['ok'])
        self.assertTrue(res['changed'])
        parsed = json.loads(settings.read_text(encoding='utf-8'))
        self.assertEqual(parsed['theme'], 'dark')
        self.assertEqual(parsed['mcpServers']['other'], {'command': 'echo'})
        self.assertEqual(
            parsed['mcpServers']['agent_memory'],
            {'command': str(self.root / 'bin/agent-memory-mcp'),
             'args': ['serve', '--default-agent', 'gemini_cli']},
        )
        self.assertFalse(startup.gemini_mcp_sync(self.root, settings)['changed'])
        # Invalid JSON is flagged by check
        settings.write_text('{not json', encoding='utf-8')
        self.assertFalse(startup.gemini_mcp_check(self.root, settings)['ok'])
        # Symlink refusal
        link_settings = self.root / 'gemini/link-settings.json'
        link_settings.symlink_to(settings)
        with self.assertRaises(ValueError):
            startup.gemini_mcp_sync(self.root, link_settings)


class GeminiAntigravityPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / 'policies').mkdir()
        for name in ('agent-permissions.yaml', 'export-rules.yaml', 'staleness-thresholds.yaml', 'inference.yaml'):
            (self.root / 'policies' / name).write_text(
                (foundation.ROOT / 'policies' / name).read_text(encoding='utf-8'),
                encoding='utf-8',
            )
        self.m = foundation.load('memory_startup_policy_test', foundation.ROOT / 'bin/agent-memory-mcp')
        self.m.ROOT = self.root
        self.m.DB_PATH = self.root / 'indexes/memory.sqlite'
        self.m.SOURCE_INDEX_PATH = self.root / 'indexes/source-index.json'

    def write(self, rel, meta, body):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.m.markdown_with_frontmatter(meta, body), encoding='utf-8')
        return path

    def test_antigravity_and_gemini_cli_aliases_access_project_memory_and_block_remote_dreaming(self):
        self.write(
            'wiki/nodes/n1.md',
            {'id': 'n1', 'type': 'knowledge_node', 'status': 'active', 'scope': 'project',
             'project': 'ours', 'sensitivity': 'project-public', 'authority_level': 'accepted_decision'},
            '# Shared rule\nAlways validate schemas.\n',
        )
        self.write(
            'wiki/nodes/priv.md',
            {'id': 'priv', 'type': 'knowledge_node', 'status': 'active', 'scope': 'project',
             'project': 'ours', 'sensitivity': 'local-private', 'authority_level': 'inferred'},
            '# Private note\nLocal detail.\n',
        )
        self.write(
            'wiki/nodes/pub.md',
            {'id': 'pub', 'type': 'knowledge_node', 'status': 'active', 'scope': 'global',
             'project': '', 'sensitivity': 'public', 'authority_level': 'trusted_source'},
            '# Public note\nOpen fact.\n',
        )
        self.m.refresh_index()

        for agent in ('antigravity', 'agy', 'gemini_cli', 'gemini-cli'):
            with self.subTest(agent=agent):
                item = self.m.get_memory({'id_or_path': 'n1', 'agent': agent})['item']
                self.assertEqual(item['access'], 'allow')
                priv = self.m.get_memory({'id_or_path': 'priv', 'agent': agent})['item']
                self.assertEqual(priv['access'], 'reference')
                nav = views.build(self.root, self.m, 'ours', agent=agent)
                self.assertIn('n1', nav['source_ids'])
                with self.assertRaises(PermissionError):
                    native_task.next_job(self.root, self.m, 'ours', agent=agent)

    def test_gemini_web_app_is_public_global_only_and_cannot_propose_or_capture(self):
        self.write(
            'wiki/nodes/n1.md',
            {'id': 'n1', 'type': 'knowledge_node', 'status': 'active', 'scope': 'project',
             'project': 'ours', 'sensitivity': 'project-public', 'authority_level': 'accepted_decision'},
            '# Project fact\nInternal detail.\n',
        )
        self.write(
            'wiki/nodes/proj_pub.md',
            {'id': 'proj_pub', 'type': 'knowledge_node', 'status': 'active', 'scope': 'project',
             'project': 'ours', 'sensitivity': 'public', 'authority_level': 'trusted_source'},
            '# Project public\nProject scoped.\n',
        )
        self.write(
            'wiki/nodes/global_pub.md',
            {'id': 'global_pub', 'type': 'knowledge_node', 'status': 'active', 'scope': 'global',
             'project': '', 'sensitivity': 'public', 'authority_level': 'trusted_source'},
            '# Global public\nSafe to read.\n',
        )
        self.m.refresh_index()

        for agent in ('gemini', 'gemini-web', 'gemini-app', 'chatgpt'):
            with self.subTest(agent=agent):
                self.assertEqual(self.m.get_memory({'id_or_path': 'n1', 'agent': agent})['access'], 'deny')
                self.assertEqual(self.m.get_memory({'id_or_path': 'proj_pub', 'agent': agent})['access'], 'deny')
                self.assertEqual(self.m.get_memory({'id_or_path': 'global_pub', 'agent': agent})['item']['access'], 'allow')
                with self.assertRaises(PermissionError):
                    self.m.propose_write({'title': 'Blocked', 'type': 'decision', 'body': 'No writes', 'agent': agent})
                with self.assertRaises(PermissionError):
                    self.m.capture_text({'text': 'Blocked capture', 'agent': agent})

    def test_agent_visibility_respects_canonical_aliases(self):
        self.write(
            'wiki/nodes/hidden.md',
            {'id': 'hidden', 'type': 'knowledge_node', 'status': 'active', 'scope': 'project',
             'project': 'ours', 'sensitivity': 'project-public',
             'agent_visibility': {'gemini_cli': False, 'antigravity': False}},
            '# Hidden\nNot for these agents.\n',
        )
        self.m.refresh_index()
        self.assertEqual(self.m.get_memory({'id_or_path': 'hidden', 'agent': 'gemini-cli'})['access'], 'deny')
        self.assertEqual(self.m.get_memory({'id_or_path': 'hidden', 'agent': 'agy'})['access'], 'deny')
        self.assertEqual(self.m.get_memory({'id_or_path': 'hidden', 'agent': 'codex'})['item']['access'], 'allow')

    def test_episodes_and_dream_resolve_aliases(self):
        event = {'sensitivity': 'project-public'}
        self.assertEqual(episodes.access(self.m, event, 'agy'), 'allow')
        self.assertEqual(episodes.access(self.m, event, 'gemini-cli'), 'allow')
        self.assertEqual(episodes.access(self.m, event, 'gemini'), 'deny')
        self.assertEqual(dream.prepare(self.root, self.m, 'ours', agent='agy')['status'], 'unchanged')
        self.assertEqual(dream.prepare(self.root, self.m, 'ours', agent='gemini-cli')['status'], 'unchanged')


if __name__ == '__main__':
    unittest.main()
