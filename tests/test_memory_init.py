import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import test_memory_foundation as foundation

sys.path.insert(0, str(foundation.ROOT / 'scripts'))
import memory_init
import memory_startup as startup


class MemoryInitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.home = self.base / 'client-home'
        self.env_home = self.base / 'env-home'
        self.root = self.base / 'vault'
        for path in (self.home, self.env_home, self.root):
            path.mkdir()
        for directory in ('policies', 'exports', 'docs/startup', 'integrations/obsidian-plugin'):
            shutil.copytree(foundation.ROOT / directory, self.root / directory)
        for directory in ('profile', 'agents', 'wiki', 'inbox/proposals', '.git/hooks'):
            (self.root / directory).mkdir(parents=True)
        for relative in ('.gitignore', 'agents/registry.md', 'profile/preferences.md',
                         'bin/agent-memory-cli', 'bin/agent-memory-mcp', 'scripts/hooks/pre-commit',
                         startup.WORKBUDDY_HOOK_SOURCE, startup.ANTIGRAVITY_HOOK_SOURCE, 'secrets/refs.yaml'):
            dest = self.root / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(foundation.ROOT / relative, dest)
        for script in (foundation.ROOT / 'scripts').glob('*.py'):
            shutil.copy2(script, self.root / 'scripts' / script.name)
        home_override = mock.patch.dict(os.environ, HOME=str(self.env_home))
        home_override.start()
        self.addCleanup(home_override.stop)
        self.env = dict(os.environ, HOME=str(self.env_home), PYTHONDONTWRITEBYTECODE='1')
        self.env.pop('WORKBUDDY_CONFIG_DIR', None)
        self.env.pop('CODEBUDDY_CONFIG_DIR', None)

    def cli(self, *args, code=0, home=True, json_output=True, env=None, result_json=False):
        command = [sys.executable, '-B', str(self.root / 'bin/agent-memory-cli'), *args]
        if home:
            command.extend(('--home', str(self.home)))
        if json_output:
            command.append('--json')
        result = subprocess.run(command, cwd=self.root, env=env or self.env, capture_output=True,
                                text=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertEqual(list(self.env_home.iterdir()), [])
        return json.loads(result.stdout) if json_output or result_json else result.stdout

    def write(self, relative, content):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode('utf-8'))
        return path

    def set_up_all(self):
        return self.cli('init', '--yes', '--no-obsidian', '--agents', 'codex,claude,antigravity,gemini,workbuddy')

    def snapshot(self, directory):
        return {
            path.relative_to(directory): (
                path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns, path.stat().st_ino,
            )
            for path in directory.rglob('*') if path.is_file()
        }

    def test_default_and_explicit_previews_write_nothing(self):
        before = self.snapshot(self.root)
        report = self.cli('init', '--with-obsidian')
        self.assertEqual(report['mode'], 'dry_run')
        self.assertFalse(report['applied'])
        self.assertCountEqual(report['agents'], startup.PROFILES)
        actions = report['actions']
        self.assertEqual(len(actions), 12)
        self.assertEqual(
            {item['action'] for item in actions},
            {'index_refresh', 'git_hooks', 'startup', 'startup_bundle', 'mcp_config', 'obsidian_sync'},
        )
        for item in actions:
            self.assertEqual(item['status'], 'planned')
            self.assertTrue(all(Path(path).is_absolute() for path in item['targets']))
        self.assertIn(str(self.home / '.claude.json'),
                      [path for item in actions for path in item['targets']])
        self.assertIn(str(self.root / '.obsidian/graph.json'),
                      [path for item in actions for path in item['targets']])
        self.assertEqual(self.cli('init', '--with-obsidian', '--dry-run'), report)
        self.assertIn('use --yes to apply', self.cli('init', json_output=False))
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(self.snapshot(self.root), before)

    def test_detection_and_explicit_aliases(self):
        (self.home / '.codex').mkdir()
        (self.home / '.gemini/antigravity').mkdir(parents=True)
        self.assertCountEqual(self.cli('init')['agents'], ['codex', 'antigravity', 'gemini'])
        self.assertEqual(self.cli('init', '--agents', 'claude-code,claude_code')['agents'], ['claude'])
        invalid = self.cli('init', '--agents', 'codex,', code=1)
        self.assertIn('comma-separated', invalid['error'])
        self.assertFalse(self.cli('init', '--agents', 'unknown', code=1)['ok'])

    def test_all_agents_preserve_existing_settings_and_backups_are_idempotent(self):
        codex = self.write('.codex/config.toml',
                           '# Private settings\r\n[mcp_servers.agent_memory]\r\n'
                           'command = "/opt/example/bin/agent-memory-mcp"\r\nargs = ["serve"]\r\n'
                           '[mcp_servers.other]\r\ncommand = "echo"\r\n')
        claude = self.write('.claude.json', '{"theme":"dark","mcpServers":{"other":{"command":"echo"}}}')
        gemini = self.write('.gemini/settings.json', '{"theme":"light","mcpServers":{"other":{"command":"echo"}}}')
        rules = self.write('.claude/CLAUDE.md', startup.CLAUDE_LEGACY + '\nPersonal rules\n')
        agy = self.write('.gemini/config/plugins/agent-memory/hooks.json', '{}\n')
        originals = {path: path.read_bytes() for path in (codex, claude, gemini, rules, agy)}

        report = self.set_up_all()
        self.assertTrue(report['ok'])
        self.assertEqual(report['mode'], 'apply')
        self.assertTrue(report['applied'])
        self.assertEqual(codex.read_bytes(), originals[codex])
        self.assertEqual(codex.read_text().count('[mcp_servers.agent_memory]'), 1)
        self.assertFalse(startup.backup_path(codex).exists())
        for path in (claude, gemini, rules, agy):
            backup = startup.backup_path(path)
            self.assertEqual(backup.read_bytes(), originals[path])
            self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        for path, theme, expected in (
            (claude, 'dark', startup.python_mcp_entry(self.root, 'claude_code')),
            (gemini, 'light', startup.gemini_mcp_entry(self.root)),
        ):
            config = json.loads(path.read_text())
            self.assertEqual(config['theme'], theme)
            self.assertEqual(config['mcpServers'], {'other': {'command': 'echo'}, 'agent_memory': expected})
        self.assertTrue(rules.read_text().endswith('\nPersonal rules\n'))
        self.assertEqual(rules.read_text().count('## Shared Memory'), 1)
        for agent in startup.PROFILES:
            target = startup.default_target(agent, self.home)
            self.assertTrue(startup.check(self.root, target, agent)['ok'])
            self.assertIn("memory.feedback(id=..., verdict=..., evidence=...)", target.read_text())
        hook = self.root / memory_init.HOOK
        self.assertTrue(os.access(hook, os.X_OK))
        self.assertEqual(hook.read_bytes(), (self.root / memory_init.HOOK_SOURCE).read_bytes())
        home_snapshot = self.snapshot(self.home)
        hook_mtime = hook.stat().st_mtime_ns
        self.assertTrue(self.set_up_all()['ok'])
        self.assertEqual(self.snapshot(self.home), home_snapshot)
        self.assertEqual(hook.stat().st_mtime_ns, hook_mtime)
        self.assertTrue(startup.codex_mcp_check(self.root, self.home)['already_present'])
        health = self.cli('doctor')
        self.assertTrue(health['ok'])
        self.assertCountEqual(health['checks']['client_wiring']['agents'], startup.PROFILES)
        self.assertGreater(health['checks']['index_and_recall']['recalled'], 0)
        self.assertIn('Memory Hub health', self.cli('doctor', json_output=False))

    def test_workbuddy_full_bundle_dual_roots_preserves_settings_rules_and_mcp_backups(self):
        originals = {}
        custom_hook = {'type': 'command', 'command': 'python3 /tmp/user/auto_recall.py', 'timeout': 3}
        other_hook = {'matcher': 'shell', 'hooks': [{'type': 'command', 'command': 'echo done'}]}
        original_settings = {
            'sandbox': {'mode': 'sandboxed'}, 'claw': {'enabled': False}, 'enabledPlugins': ['custom'],
            'hooks': {
                'PostToolUse': [other_hook],
                'UserPromptSubmit': [
                    {'matcher': '*', 'hooks': [custom_hook, {'type': 'command',
                                                             'command': 'python3 ./hooks/auto_recall.py'}]},
                    {'matcher': 'legacy', 'hooks': [{'type': 'command',
                                                     'command': 'python3 hooks/auto_recall.py'}]},
                ],
            },
        }
        default_roots = ('.workbuddy', '.workbuddy-ai')
        for name in default_roots:
            for relative, content in {
                'mcp.json': json.dumps({'settings': 1, 'mcpServers': {'other': {'command': 'echo'}}}),
                '.mcp.json': json.dumps({'mcpServers': {'agent_memory': {'command': 'old'}, 'other': {}}}),
                'settings.json': json.dumps(original_settings),
                'CODEBUDDY.md': '# Personal instructions\r\n',
                startup.WORKBUDDY_RULE: ('---\r\ndescription: My rules\r\nenabled: true\r\n'
                                         'alwaysApply: true\r\n---\r\nPersonal intro\r\n'
                                         + startup.render('old rules', 'workbuddy') + 'Personal end\r\n'),
            }.items():
                originals[self.write(f'{name}/{relative}', content)] = content.encode()
        preview = self.cli('init', '--dry-run', '--no-obsidian')
        self.assertEqual(preview['agents'], ['workbuddy'])
        plan = next(action for action in preview['actions'] if action['action'] == 'startup_bundle')
        self.assertTrue(set(str(path) for path in originals if path.name != 'CODEBUDDY.md') <= set(plan['targets']))
        self.assertTrue(self.cli('init', '--yes', '--agents', 'codebuddy', '--no-obsidian')['ok'])
        for path, original in originals.items():
            backup = startup.backup_path(path)
            if path.name == 'CODEBUDDY.md':
                self.assertEqual(path.read_bytes(), original)
                self.assertFalse(backup.exists())
            else:
                self.assertEqual(backup.read_bytes(), original)
                self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        for name in default_roots:
            config = self.home / name
            rule = (config / startup.WORKBUDDY_RULE).read_bytes()
            self.assertTrue(rule.startswith(originals[config / startup.WORKBUDDY_RULE].split(
                b'<!-- agent-memory:workbuddy:start -->')[0]))
            self.assertTrue(rule.endswith(b'Personal end\r\n'))
            self.assertEqual(rule.count(b'## Shared Memory'), 1)
            settings = json.loads((config / 'settings.json').read_text())
            self.assertEqual({k: v for k, v in settings.items() if k != 'hooks'},
                             {k: v for k, v in original_settings.items() if k != 'hooks'})
            self.assertEqual(settings['hooks']['PostToolUse'], [other_hook])
            self.assertEqual(settings['hooks']['UserPromptSubmit'], [{'matcher': '*', 'hooks': [
                custom_hook, {'type': 'command', 'command': f'python3 "{config / startup.WORKBUDDY_HOOK}"', 'timeout': 10},
            ]}])
            for filename, expected_other in (('mcp.json', {'command': 'echo'}), ('.mcp.json', {})):
                data = json.loads((config / filename).read_text())
                self.assertEqual(data['mcpServers'], {
                    'other': expected_other, 'agent_memory': startup.workbuddy_mcp_entry(self.root),
                })
                if filename == 'mcp.json':
                    self.assertEqual(data['settings'], 1)
            self.assertTrue((config / startup.WORKBUDDY_SKILL).is_file())

        before = self.snapshot(self.home)
        sync = self.cli('startup', 'sync', '--agent', 'workbuddy_ai', '--backup', json_output=False, result_json=True)
        self.assertFalse(sync['changed'])
        self.assertEqual(self.snapshot(self.home), before)
        health = self.cli('doctor')['checks']['client_wiring']['agents']['workbuddy']
        self.assertEqual([item['mcp_stdio'] for item in health['roots']], ['passed', 'passed'])
        (self.home / '.workbuddy-ai/.mcp.json').write_text('{}')
        health = self.cli('doctor', code=1)['checks']['client_wiring']['agents']['workbuddy']
        self.assertEqual([item['ok'] for item in health['roots']], [True, False])
        self.assertIn('.mcp.json', health['roots'][1]['problems'][0])
        self.assertTrue(self.cli('startup', 'workbuddy-sync', '--backup', json_output=False, result_json=True)['ok'])
        self.assertEqual(startup.backup_path(self.home / '.workbuddy-ai/.mcp.json').read_bytes(),
                         originals[self.home / '.workbuddy-ai/.mcp.json'])

    def test_workbuddy_override_takes_precedence_in_startup_init_and_doctor(self):
        self.write('.workbuddy/CODEBUDDY.md', 'Keep default rules')
        self.write('.workbuddy-ai/CODEBUDDY.md', 'Keep alternate rules')
        home_snapshot = self.snapshot(self.home)
        override = self.base / 'Work Buddy settings $local'
        env = dict(self.env, WORKBUDDY_CONFIG_DIR=str(override),
                   CODEBUDDY_CONFIG_DIR=str(self.base / 'legacy'))
        result = self.cli('init', '--yes', '--no-obsidian', env=env)
        self.assertEqual(result['agents'], ['workbuddy'])
        self.assertFalse((override / '.mcp.json').exists())
        health = self.cli('doctor', env=env)['checks']['client_wiring']['agents']['workbuddy']
        self.assertEqual([(item['config_dir'], item['mcp_stdio']) for item in health['roots']],
                         [(str(override), 'passed')])
        self.assertTrue(self.cli('startup', 'workbuddy-check', env=env, json_output=False, result_json=True)['ok'])
        self.assertTrue(self.cli('startup', 'sync', '--agent', 'all', env=env,
                                 json_output=False, result_json=True)['ok'])
        self.assertTrue(self.cli('startup', 'check', '--agent', 'all', env=env,
                                 json_output=False, result_json=True)['ok'])
        workbuddy_files = {key: value for key, value in self.snapshot(self.home).items()
                           if key.parts[0] in ('.workbuddy', '.workbuddy-ai')}
        self.assertEqual(workbuddy_files, home_snapshot)
        self.assertFalse(Path(env['CODEBUDDY_CONFIG_DIR']).exists())

    def test_workbuddy_preflight_rejects_invalid_second_root_without_partial_sync(self):
        target = self.write('.workbuddy/settings.json', '{"sandbox":{"mode":"sandboxed"}}')
        self.write('.workbuddy-ai/settings.json', '{"hooks":{"UserPromptSubmit":false}}')
        before = self.snapshot(self.home)
        result = self.cli('startup', 'workbuddy-sync', '--backup', code=1,
                          json_output=False, result_json=True)
        self.assertIn('UserPromptSubmit must be a JSON array', result['error'])
        self.assertEqual(self.snapshot(self.home), before)
        self.assertFalse(startup.backup_path(target).exists())

    def test_workbuddy_app_detection_for_an_unconfigured_home(self):
        apps = self.base / 'applications'
        apps.mkdir()
        with mock.patch.object(startup, 'WORKBUDDY_APP_DIR', apps), mock.patch.dict(os.environ):
            os.environ.pop('WORKBUDDY_CONFIG_DIR', None)
            self.assertNotIn('workbuddy', memory_init.installed_agents())
            self.assertEqual(startup.workbuddy_roots(), [self.env_home / '.workbuddy'])
            (apps / 'WorkBuddy AI.app').mkdir()
            self.assertEqual(memory_init.installed_agents(), ['workbuddy'])
            (apps / 'WorkBuddy.app').mkdir()
            self.assertEqual(startup.workbuddy_roots(), [self.env_home / '.workbuddy', self.env_home / '.workbuddy-ai'])

    def test_managed_codex_insertion_repair_and_backup_only_once(self):
        prefix = '# User configuration\r\n[features]\r\ncustom = true\r\n'
        codex = self.write('.codex/config.toml', prefix)
        self.cli('init', '--yes', '--agents', 'codex', '--no-obsidian')
        canonical = codex.read_bytes()
        self.assertTrue(canonical.startswith(prefix.encode()))
        self.assertIn(b'[mcp_servers.agent_memory]', canonical)
        self.assertTrue(startup.codex_mcp_check(self.root, self.home)['ok'])
        self.assertFalse(startup.codex_mcp_check(self.root, self.home)['already_present'])
        parts = startup.split_marked(canonical.decode(), *startup.CODEX_MCP_MARKERS)
        suffix = '[mcp_servers.other]\r\ncommand = "echo"\r\n'
        corrupted = parts[1].replace('command = "python3"', 'command = "unfinished')
        codex.write_bytes((prefix + corrupted + suffix).encode())
        self.assertFalse(startup.codex_mcp_check(self.root, self.home)['ok'])
        self.cli('init', '--yes', '--agents', 'codex', '--no-obsidian')
        self.assertEqual(codex.read_bytes(), canonical + suffix.encode())
        self.assertEqual(startup.backup_path(codex).read_bytes(), prefix.encode())

    def test_unmanaged_codex_quoted_registration_and_multiline_description(self):
        before = ('description = """\n[mcp_servers.agent_memory]\ncommand = "example"\n"""\n'
                  '[ "mcp_servers" . \'agent_memory\' ] # keep this\n'
                  'command = "python3"\nargs = [\n "/opt/example/agent-memory-mcp", # existing\n]\n')
        codex = self.write('.codex/config.toml', before)
        self.assertTrue(self.cli('init', '--yes', '--agents', 'codex', '--no-obsidian')['ok'])
        self.assertEqual(codex.read_bytes(), before.encode())
        self.assertFalse(startup.backup_path(codex).exists())

    def test_unmanaged_codex_conflict_is_preserved(self):
        for original in (
            '[mcp_servers.agent_memory]\ncommand = "other-command" # agent-memory-mcp\n',
            '[mcp_servers]\nagent_memory = {command = "other-command"}\n',
        ):
            with self.subTest(original=original):
                codex = self.write('.codex/config.toml', original)
                result = self.cli('init', '--yes', '--agents', 'codex', '--no-obsidian', code=1)
                self.assertIn('unmanaged mcp_servers.agent_memory', result['error'])
                self.assertEqual(codex.read_text(), original)
                self.assertFalse(startup.backup_path(codex).exists())

    def test_canonical_json_config_keeps_noncanonical_formatting(self):
        expected = startup.python_mcp_entry(self.root, 'claude_code')
        original = json.dumps({'mcpServers': {'agent_memory': expected}})
        path = self.write('.claude.json', original)
        self.cli('init', '--yes', '--agents', 'claude', '--no-obsidian')
        self.assertEqual(path.read_text(), original)
        self.assertFalse(startup.backup_path(path).exists())

    def test_invalid_client_json_is_preserved(self):
        for original in ('{bad', '[]', '{"mcpServers": []}'):
            with self.subTest(original=original):
                path = self.write('.claude.json', original)
                self.assertFalse(self.cli('init', '--yes', '--agents', 'claude', '--no-obsidian', code=1)['ok'])
                self.assertEqual(path.read_text(), original)
                self.assertFalse(startup.backup_path(path).exists())

    def test_refuses_file_directory_backup_and_vault_symlinks_before_writes(self):
        protected = self.base / 'protected'
        protected.mkdir()
        for location in (self.home / '.claude.json', self.home / '.claude',
                         self.home / '.claude.json.bak', self.root / 'indexes',
                         self.root / 'obsidian'):
            with self.subTest(location=location.name):
                location.symlink_to(protected)
                before = self.snapshot(self.root)
                with self.assertRaisesRegex(ValueError, 'symlink target'):
                    memory_init.init(self.root, mock.Mock(), home=self.home, agents='claude',
                                     with_obsidian=True, yes=True)
                result = self.cli('init', '--yes', '--agents', 'claude', '--with-obsidian', code=1)
                self.assertIn('symlink target', result['error'])
                self.assertEqual(self.snapshot(self.root), before)
                self.assertEqual(list(protected.iterdir()), [])
                location.unlink()

    def test_readonly_hook_is_skipped_and_client_setup_continues(self):
        mcp = foundation.load('test_init_readonly_mcp', self.root / 'bin/agent-memory-mcp')
        create_temp = tempfile.mkstemp

        def reject_hook_write(*args, **kwargs):
            if Path(kwargs['dir']) == self.root / memory_init.HOOK.parent:
                raise PermissionError('read-only hooks')
            return create_temp(*args, **kwargs)

        with mock.patch('memory_init.tempfile.mkstemp', side_effect=reject_hook_write):
            result = memory_init.init(self.root, lambda: mcp, home=self.home, agents='claude',
                                      with_obsidian=False, yes=True)
        self.assertTrue(result['ok'])
        self.assertEqual(result['actions'][1]['status'], 'skipped_readonly')
        self.assertTrue(startup.claude_mcp_check(self.root, self.home)['ok'])
        self.assertFalse((self.root / memory_init.HOOK).exists())

    def test_existing_unmanaged_hook_is_backed_up(self):
        hook = self.root / memory_init.HOOK
        hook.write_text('# custom hook\n')
        self.cli('init', '--agents', 'codex', '--yes', '--no-obsidian')
        self.assertEqual(startup.backup_path(hook).read_text(), '# custom hook\n')
        self.assertTrue(os.access(hook, os.X_OK))

    def test_obsidian_autodetection_and_explicit_flags(self):
        (self.root / '.obsidian').mkdir()
        disabled = self.cli('init', '--yes', '--no-obsidian', '--agents', 'codex')
        self.assertEqual(disabled['actions'][-1]['status'], 'skipped_disabled')
        self.assertFalse((self.root / 'obsidian').exists())
        automatic = self.cli('init', '--yes', '--agents', 'codex')
        self.assertEqual(automatic['actions'][-1]['status'], 'synced')
        self.assertTrue(automatic['actions'][-1]['result']['plugin_installed'])
        self.assertTrue((self.root / 'obsidian/Dashboard.md').is_file())
        settings = self.snapshot(self.root / '.obsidian')
        views = self.snapshot(self.root / 'obsidian')
        self.cli('init', '--yes', '--with-obsidian', '--agents', 'codex')
        self.assertEqual(self.snapshot(self.root / '.obsidian'), settings)
        self.assertEqual(self.snapshot(self.root / 'obsidian'), views)

    def test_doctor_portable_clean_checkout_with_no_ruby_or_client_settings(self):
        empty_path = self.base / 'empty-path'
        empty_path.mkdir()
        env = dict(self.env, PATH=str(empty_path))
        self.assertIsNone(shutil.which('ruby', path=env['PATH']))
        report = self.cli('doctor', '--portable', home=False, env=env)
        self.assertTrue(report['ok'])
        self.assertEqual(
            {name: check['status'] for name, check in report['checks'].items()},
            {'python_fts5': 'passed', 'vault_layout': 'passed', 'index_and_recall': 'passed',
             'secret_hygiene': 'passed', 'git_pre_commit': 'skipped', 'client_wiring': 'skipped'},
        )
        self.assertIn('inference.yaml', report['checks']['vault_layout']['policies'])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_doctor_reports_multiple_independent_failures(self):
        self.set_up_all()
        (self.root / memory_init.HOOK).chmod(0o600)
        (self.home / '.claude.json').write_text('{}')
        (self.root / 'secrets/refs.yaml').write_text('secrets:\n  sample:\n    service: example\n')
        (self.root / 'policies/inference.yaml').write_text('version: 1\n  unexpected indentation\n')
        report = self.cli('doctor', code=1)
        self.assertFalse(report['ok'])
        for name in ('vault_layout', 'secret_hygiene', 'git_pre_commit', 'client_wiring'):
            self.assertEqual(report['checks'][name]['status'], 'failed')
        self.assertFalse(report['checks']['client_wiring']['agents']['claude']['ok'])
        self.assertTrue(report['checks']['client_wiring']['agents']['gemini']['ok'])
        self.assertIn('inference.yaml', report['checks']['vault_layout']['error'])

    def test_antigravity_only_does_not_require_gemini_cli(self):
        self.cli('init', '--yes', '--agents', 'antigravity', '--no-obsidian')
        self.assertEqual(self.cli('init')['agents'], ['antigravity'])
        self.assertEqual(list(self.cli('doctor')['checks']['client_wiring']['agents']), ['antigravity'])

    def test_generated_mcp_registrations_start_with_registered_client_defaults(self):
        self.cli('init', '--yes', '--agents', 'codex,claude,gemini,antigravity', '--no-obsidian')
        codex = startup._codex_toml_entry((self.home / '.codex/config.toml').read_text())
        configs = {'codex': codex}
        for agent, path in (
            ('claude_code', '.claude.json'),
            ('gemini_cli', '.gemini/settings.json'),
            ('antigravity', '.gemini/config/plugins/agent-memory/mcp_config.json'),
        ):
            configs[agent] = json.loads((self.home / path).read_text())['mcpServers']['agent_memory']

        params = {'name': 'memory.search', 'arguments': {'query': 'fixture'}}
        requests = (
            ('initialize', {'protocolVersion': '2024-11-05'}),
            ('tools/list', {}),
            ('tools/call', params),
            ('tools/call', {**params, 'arguments': {**params['arguments'], 'agent': ''}}),
            ('tools/call', {**params, 'arguments': {**params['arguments'], 'agent': None}}),
        )
        payload = ''.join(json.dumps({'jsonrpc': '2.0', 'id': n, 'method': method, 'params': args}) + '\n'
                          for n, (method, args) in enumerate(requests, 1))
        for agent, config in configs.items():
            with self.subTest(agent=agent):
                self.assertEqual(config['args'][-3:], ['serve', '--default-agent', agent])
                result = subprocess.run([config['command'], *config['args']], cwd=self.root, env=self.env,
                                        input=payload, capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                initialize, tools, *calls = [json.loads(line)['result'] for line in result.stdout.splitlines()]
                self.assertEqual(initialize['serverInfo']['name'], 'agent-memory')
                search = next(item for item in tools['tools'] if item['name'] == 'memory.search')
                self.assertEqual(search['inputSchema']['properties']['agent']['default'], agent)
                for response in calls:
                    self.assertEqual(json.loads(response['content'][0]['text'])['agent'], agent)

        result = subprocess.run([sys.executable, str(self.root / 'bin/agent-memory-mcp')], cwd=self.root,
                                env=self.env, input=payload, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.splitlines()[0])['result']['serverInfo']['name'], 'agent-memory')

    def test_fts_probe_requires_supported_python_and_reports_missing_extension(self):
        with mock.patch.object(memory_init.sys, 'version_info', (3, 8)):
            with self.assertRaisesRegex(RuntimeError, '3.9'):
                memory_init.check_fts5()
        import sqlite3
        with mock.patch.object(sqlite3, 'connect', side_effect=sqlite3.OperationalError('FTS unavailable')):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'FTS unavailable'):
                memory_init.check_fts5()


if __name__ == '__main__':
    unittest.main()
