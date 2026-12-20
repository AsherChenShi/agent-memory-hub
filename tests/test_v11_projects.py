"""Scope A/B checks using synthetic host transcripts and an isolated registry."""
import json
import os
import subprocess
import unittest
from unittest.mock import patch

import test_coala_harvest as fixtures
import test_upgrade_v1 as upgrade
import memory_dream
import memory_episodes
import memory_harvester
import memory_projects


def enable_scope(test):
    env = patch.dict(os.environ, AMH_V11='all', WORKBUDDY_CONFIG_DIR='')
    env.start()
    test.addCleanup(env.stop)


class ScopeTests(unittest.TestCase):
    def setUp(self):
        enable_scope(self)
        self.vault = fixtures.HarvestTests()
        self.vault.setUp()
        self.addCleanup(self.vault.doCleanups)
        self.root = self.vault.root
        os.environ['GIT_CEILING_DIRECTORIES'] = str(self.root)
        for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR'):
            os.environ.pop(key, None)
        self.mcp = self.vault.mcp
        self.path = self.root / 'indexes/projects.local.json'
        self.path.parent.mkdir(exist_ok=True)
        self.demo = self.root / 'work/demo'
        self.other = self.root / 'elsewhere/demo'
        self.nested = self.demo / 'component'
        self.nested.mkdir(parents=True)
        self.other.mkdir(parents=True)
        self.register(demo=self.demo, sub=self.nested)

    def register(self, **projects):
        rows = [dict(id=name, aliases=[name + '-alias'], roots=[str(folder)],
                     confirmed_at='2026-12-18', confirmed_by='fixture')
                for name, folder in projects.items()]
        self.path.write_text(json.dumps(dict(version=1, projects=rows)))

    def session(self, sid, cwd, content='synthetic', append=False):
        return self.vault.rows('.codex/sessions/' + sid + '.jsonl', [
            {'type': 'session_meta', 'timestamp': fixtures.T, 'payload': {'id': sid, 'cwd': str(cwd)}},
            self.vault.codex('message', role='user', content=content)], append=append)

    def test_registry_miss_matches_reader_and_legacy_fallback_is_reproducible(self):
        cwd = str(self.other)
        with patch.dict(os.environ, AMH_V11='off'):
            self.assertEqual('demo', memory_harvester.project_for(self.mcp, cwd))
        self.assertIsNone(self.mcp.project_for_cwd(cwd))
        self.assertEqual('unassigned', memory_harvester.project_for(self.mcp, cwd))
        self.session('unknown', cwd)
        self.assertEqual({'unassigned': 1}, self.vault.scan()['projects'])
        self.assertFalse(list((self.root / 'sources/conversations/demo').glob('*.jsonl')))

    def test_longest_root_alias_and_missing_or_moved_directory(self):
        args = dict(project='SUB-Alias', cwd=str(self.nested))
        self.assertEqual('sub', memory_projects.normalize(self.root, args)['project'])
        self.assertEqual('demo', memory_projects.normalize(self.root, {'project': 'DEMO-alias'})['project'])
        for invalid in (dict(args, project='demo'), dict(args, cwd=str(self.other)),
                        dict(args, cwd='relative'), dict(args, project='other')):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'conflicting'):
                memory_projects.normalize(self.root, invalid)
        self.session('nested', self.nested)
        self.assertEqual({'sub': 1}, self.vault.scan()['projects'])
        self.register(demo=self.other)
        for cwd, expected in [(self.demo, None), (self.nested, None), (self.root / 'missing/demo', None),
                              ('', None), (self.other, 'demo')]:
            self.assertEqual(expected, self.mcp.project_for_cwd(str(cwd)))
            self.assertEqual(expected or 'unassigned', memory_harvester.project_for(self.mcp, str(cwd)))

    def test_symbolic_escape_and_broken_registry_do_not_infer_scope(self):
        link = self.demo / 'escape'
        link.symlink_to(self.other)
        self.assertEqual('unassigned', memory_harvester.project_for(self.mcp, str(link)))
        self.path.unlink()
        self.path.symlink_to(self.root / 'missing-registry')
        with self.assertRaisesRegex(ValueError, 'unsafe'):
            memory_harvester.project_for(self.mcp, str(self.demo))
        self.path.unlink()
        self.register(unassigned=self.demo)
        with self.assertRaisesRegex(ValueError, 'reserved'):
            memory_projects.registry(self.root)

    def test_no_registry_preview_uses_only_aggregate_counts(self):
        self.path.unlink()
        self.session('private', self.root / 'private-leaf')
        self.session('known', self.demo)
        result = self.vault.scan()
        self.assertEqual({'demo': 1, 'unassigned': 1}, result['projects'])
        self.assertEqual(2, result['run']['codex']['scope_preview_checked'])
        self.assertEqual(1, result['run']['codex']['scope_preview_changed'])
        self.assertNotIn('private-leaf', json.dumps(result))
        self.assertEqual(2, self.vault.scan()['hosts']['codex']['scope_preview_checked'])

    def test_prior_session_conflict_preserves_source_and_cursor_then_allows_retry(self):
        self.session('moved', self.demo)
        self.vault.scan()
        previous = memory_harvester.load_state(self.root)
        evidence, = (self.root / 'sources/conversations/demo').glob('*.jsonl')
        before = evidence.read_bytes()
        self.register(reassigned=self.demo)
        self.session('moved', self.demo, 'held', append=True)
        result = self.vault.scan()
        self.assertEqual(1, result['run']['codex']['scope_conflicts'])
        self.assertEqual(1, result['events'])
        self.assertEqual(previous, memory_harvester.load_state(self.root))
        self.assertEqual(before, evidence.read_bytes())
        self.assertFalse((self.root / 'sources/conversations/reassigned').exists())
        self.register(demo=self.demo)
        self.assertEqual(2, self.vault.scan()['events'])
        self.assertEqual(['synthetic', 'held'],
                         [row['content'] for row in memory_episodes.read_events(self.root, 'demo')])
        self.assertEqual(2, self.vault.scan()['events'])

    def test_git_root_precedes_known_leaf_and_new_or_unrepresentable_names_are_held(self):
        self.path.unlink()
        (self.root / 'projects/component').mkdir()
        (self.root / 'projects/project with spaces').mkdir()
        for name, expected in (('demo', 'demo'), ('project with spaces', 'unassigned'),
                               ('undeclared', 'unassigned')):
            repo = self.root / 'work' / name
            cwd = repo / 'component'
            cwd.mkdir(parents=True, exist_ok=True)
            subprocess.run(['git', 'init', '--quiet', str(repo)], check=True)
            self.assertEqual('component', self.mcp.detect_project(str(cwd)))
            self.assertEqual(name, self.mcp.project_for_cwd(str(cwd)))
            self.assertEqual(expected, memory_harvester.project_for(self.mcp, str(cwd)))
            self.session(name, cwd)
        result = self.vault.scan()
        self.assertEqual({'demo': 1, 'unassigned': 2}, result['projects'])
        self.assertEqual(3, result['run']['codex']['scope_preview_changed'])

    def test_mixed_session_has_no_last_directory_wins_or_limit_starvation(self):
        self.session('good', self.demo)
        self.session('mixed', self.demo)
        mixed = self.session('mixed', self.nested, 'held', append=True)
        os.utime(mixed, (2_000_000_000, 2_000_000_000))
        result = self.vault.scan(limit=1)
        self.assertEqual(1, result['run']['codex']['scope_conflicts'])
        self.assertEqual({'demo': 1}, result['projects'])
        self.assertEqual(1, result['sessions'])

    def test_tool_target_does_not_override_host_project(self):
        self.vault.rows('.gemini/antigravity/brain/fake/.system_generated/logs/transcript.jsonl', [
            {'type': 'USER_INPUT', 'cwd': str(self.demo), 'created_at': fixtures.T, 'content': 'example'},
            {'type': 'PLANNER_RESPONSE', 'created_at': fixtures.T, 'step_index': 1,
             'tool_calls': [{'name': 'run_command', 'args': {'Cwd': str(self.nested), 'CommandLine': 'make'}}]}])
        self.assertEqual({'demo': 2}, self.vault.scan()['projects'])

    def test_unassigned_repetition_never_becomes_project_learning(self):
        for sid in ('first', 'second'):
            self.session(sid, self.other, '决定：保留人工复核')
        self.assertEqual({'unassigned': 2}, self.vault.scan()['projects'])
        events = memory_episodes.read_events(self.root, 'unassigned')
        self.assertEqual(1, len(list(memory_dream.local_changes(events))))
        for project in (None, 'unassigned'):
            result = memory_dream.plan_local(self.root, self.mcp, project)
            self.assertEqual([], result['runs'])
        self.assertEqual(2, len(memory_episodes.read_events(self.root, 'unassigned')))


class ScopedReadTests(unittest.TestCase):
    def setUp(self):
        enable_scope(self)
        vault = upgrade.Upgrade()
        vault.setUp()
        self.addCleanup(vault.doCleanups)
        self.mcp = vault.m
        rows = []
        for name in ('alpha', 'beta'):
            vault.rule('scopecheck', name, 'projects/' + name, project=name)
            rows.append(dict(id=name, roots=['/work/' + name], aliases=[name + '-alias'],
                             confirmed_by='fixture', confirmed_at='2026-12-18'))
        vault.rule('scopecheck', 'misfiled', 'projects/beta', project='alpha')
        vault.rule('scopecheck', 'shared', 'projects/_global', project='', scope='global')
        vault.rule('scopecheck', 'withdrawn', 'projects/alpha', project='alpha', status='recalled')
        path = vault.root / 'indexes/projects.local.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(dict(version=1, projects=rows)))

    def call(self, method, **args):
        reply = self.mcp.call_tool('memory.' + method, dict(agent='codex', record_log=False, **args))
        return json.loads(reply['content'][-1]['text'])

    def search(self, **args):
        return self.call('search', query='scopecheck', retrieval='lexical', explain=True, **args)

    def test_scoped_alias_get_respects_project_and_revision_even_for_paths(self):
        for kwargs in (dict(project='ALPHA-alias'), dict(cwd='/work/alpha')):
            self.assertEqual('alpha', self.call('get', id_or_path='alpha', **kwargs)['item']['id'])
            self.assertEqual('shared', self.call('get', id_or_path='shared', **kwargs)['item']['id'])
            for ident in ('beta', 'projects/beta/beta.md', 'misfiled', 'withdrawn'):
                with self.subTest(kwargs=kwargs, ident=ident):
                    self.assertEqual('deny', self.call('get', id_or_path=ident, **kwargs)['access'])
            with self.assertRaisesRegex(ValueError, 'stale'):
                self.call('get', id_or_path='alpha', expected_revision='stale', **kwargs)
            self.assertEqual('deny', self.call('get', id_or_path='beta', expected_revision='stale', **kwargs)['access'])

    def test_unknown_cwd_is_global_only_while_unscoped_manual_access_remains(self):
        unknown = dict(cwd='/elsewhere/alpha')
        self.assertEqual({'shared'}, {item['id'] for item in self.search(**unknown)['items']})
        self.assertEqual('deny', self.call('get', id_or_path='alpha', **unknown)['access'])
        self.assertEqual('shared', self.call('get', id_or_path='shared', **unknown)['item']['id'])
        self.assertIn('beta', {item['id'] for item in self.search()['items']})
        self.assertEqual('beta', self.call('get', id_or_path='beta')['item']['id'])

    def test_scoped_pack_and_search_do_not_leak_foreign_or_misfiled_rows(self):
        for kwargs in (dict(project='ALPHA-alias'), dict(cwd='/work/alpha')):
            search = self.search(**kwargs)
            self.assertIn('alpha', {item['id'] for item in search['items']})
            pack = self.call('context_pack', task='scopecheck', retrieval='lexical', explain=True, **kwargs)
            self.assertIn('alpha', pack['source_ids'])
            for result in (search, pack):
                self.assertNotIn('misfiled', json.dumps(result))
                self.assertNotIn('projects/beta/', json.dumps(result))

    def test_declared_alias_cannot_override_mismatched_or_unknown_cwd(self):
        for cwd in ('/work/beta', '/elsewhere/alpha'):
            for name, args in [('get', {'id_or_path': 'alpha'}), ('search', {'query': 'scopecheck'})]:
                with self.assertRaisesRegex(ValueError, 'conflicting'):
                    self.call(name, project='alpha-alias', cwd=cwd, **args)

    def test_explicit_empty_scope_never_inherits_cwd_or_manual_scope(self):
        for cwd in ("", "/work/alpha"):
            for view in ("full", "compact"):
                result = self.call("get", id_or_path="alpha", project="", cwd=cwd,
                                   view=view, expected_revision="a"*64)
                self.assertEqual("deny", result["access"])
            self.assertEqual(["shared"], [i["id"] for i in self.search(project="", cwd=cwd)["items"]])
            self.assertEqual(["shared"], self.call("context_pack", task="scopecheck",
                                                    project="", cwd=cwd)["source_ids"])
