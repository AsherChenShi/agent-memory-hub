"""Dedicated MCP workspace lock and strict automatic project selection."""
import json
import os
import sys
import unittest
from unittest.mock import patch

import test_upgrade_v1 as fixtures
sys.path.insert(0, str(fixtures.ROOT / "scripts"))
import memory_projects


class Binding(unittest.TestCase):
    rule = fixtures.Upgrade.rule

    def setUp(self):
        fixtures.Upgrade.setUp(self)
        self.demo = self.root / 'workspace' / 'demo'
        self.child = self.demo / 'nested'
        self.child.mkdir(parents=True)
        self.config = self.root / 'indexes/projects.local.json'
        self.config.parent.mkdir(exist_ok=True)
        self.config.write_text(json.dumps(dict(version=1, projects=[
            dict(id=key, roots=[str(path)], aliases=[key + '-alias'],
                 confirmed_by='test', confirmed_at='2026-12-19')
            for key, path in [('demo', self.demo), ('other', self.child)]])))
        env = patch.dict(os.environ, AMH_V11='all', AMH_BOUND_CWD=str(self.demo),
                         AMH_AUTO_PROJECT_POLICY='bound', AMH_DELIVERY='{}')
        env.start()
        self.addCleanup(env.stop)
        self.args.update(agent='codex', strict_read=True, mode=None, task='telescope')
        self.args.pop('project')
        for name in ('demo', 'other'):
            self.rule('align the telescope', name, 'projects/' + name,
                      title='telescope', type='decision', project=name)

    def pack(self, **kwargs):
        return self.m.context_pack(dict(self.args, **kwargs))

    def test_omission_and_alias_resolve_to_host(self):
        for args in ({}, dict(project='demo-alias'), dict(cwd=str(self.demo))):
            item = self.pack(**args)
            self.assertEqual('demo', item['project'])
            self.assertEqual(['demo'], item['source_ids'])

    def test_declared_project_cwd_and_unknown_cannot_override(self):
        for args in (dict(project='other'), dict(cwd=str(self.child)),
                     dict(cwd=str(self.root)), dict(cwd='demo'), dict(cwd=str(self.demo / 'gone')),
                     dict(cwd=str(self.child), project='other-alias')):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, 'conflicting'):
                self.pack(**args)

    def test_symlink_into_foreign_nested_root(self):
        alias = self.demo / 'alias'
        alias.symlink_to(self.child, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            self.pack(cwd=str(alias))

    def test_bad_lock_and_removed_registry_do_not_fall_back(self):
        for value in ('', 'demo', str(self.root), str(self.demo / 'gone')):
            with patch.dict(os.environ, AMH_BOUND_CWD=value), self.assertRaises(ValueError):
                self.pack(project='demo')
        self.config.unlink()
        with self.assertRaisesRegex(ValueError, 'registered workspace'):
            self.pack()

    def test_words_cannot_rebind_and_get_cannot_bypass(self):
        item = self.pack(intent_terms=['other'])
        self.assertEqual('demo', item['project'])
        self.assertNotIn('other', item['source_ids'])
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            self.m.call_tool('memory.get', dict(id_or_path='other', project='other',
                                                agent='codex', record_log=False))

    def test_rollback_and_host_scope_is_process_local(self):
        with patch.dict(os.environ, AMH_V11='on'), self.assertRaises(ValueError):
            self.assertEqual('other', self.pack(cwd=str(self.child))['project'])
        with patch.dict(os.environ):
            os.environ.pop('AMH_BOUND_CWD')
            self.assertEqual('other', self.pack(cwd=str(self.child))['project'])
            self.assertEqual('', self.pack()['project'])
        self.assertEqual('demo', self.pack()['project'])

    def test_bound_auto_ignores_task_and_unregistered_directory(self):
        os.environ.pop('AMH_BOUND_CWD')
        args = dict(agent='antigravity', task='demo telescope', mode='auto_recall')
        self.assertEqual(['demo'], self.pack(**args, cwd=str(self.demo))['source_ids'])
        self.config.unlink()
        with patch.object(self.m, 'infer_project_from_task', return_value='demo') as inference:
            for cwd in ('', str(self.demo)):
                out = self.pack(**args, cwd=cwd)
                self.assertFalse(out['project'])
                self.assertNotIn('demo', out['source_ids'])
            inference.assert_not_called()
            self.assertEqual('demo', self.pack(**args, project='demo')['project'])

    def test_bound_project_checks_apply_before_delegation(self):
        for project in ('other', 'wrong'):
            with self.assertRaisesRegex(ValueError, 'conflicting'):
                memory_projects.normalize(self.root, dict(project=project, delegation_token='unused'))


if __name__ == '__main__':
    unittest.main()
