import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import test_memory_foundation as foundation

sys.path.insert(0, str(foundation.ROOT / 'scripts'))
import memory_episodes
import memory_native_task
import memory_obsidian
import memory_startup as startup
import memory_views


class WorkBuddyIdentityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        shutil.copytree(foundation.ROOT / 'policies', self.root / 'policies')
        (self.root / 'agents').mkdir()
        shutil.copy2(foundation.ROOT / 'agents/registry.md', self.root / 'agents/registry.md')
        self.m = foundation.load('workbuddy_mcp_test', foundation.ROOT / 'bin/agent-memory-mcp')
        self.m.ROOT = self.root
        self.m.DB_PATH = self.root / 'indexes/memory.sqlite'
        self.m.SOURCE_INDEX_PATH = self.root / 'indexes/source-index.json'
        for level in ('public', 'project-public', 'local-private', 'confidential', 'secret'):
            foundation.FoundationTests.memory(self, f'{level}-body', sensitivity=level)
        scoped = mock.patch.dict(os.environ)
        scoped.start()
        self.addCleanup(scoped.stop)
        os.environ.pop('AGENT_MEMORY_DEFAULT_AGENT', None)
        os.environ.pop('AGENT_MEMORY_BOUND_AGENT', None)

    def rpc(self, tool, arguments):
        return self.m.handle_mcp({'jsonrpc': '2.0', 'method': 'tools/call', 'id': 7,
                                  'params': {'name': f'memory.{tool}', 'arguments': arguments}})

    def test_policy_and_visibility_flow_into_episodes_navigation_and_obsidian(self):
        self.assertEqual(self.m.agent_policy('workbuddy', allow_fallback=False), {
            'allowed_scopes': ['global', 'project', 'repo'], 'max_sensitivity': 'local-private',
            'sensitive_access': 'reference_only', 'write_mode': 'proposal_only',
            'export_targets': ['workbuddy_rules_md'], 'cloud_processing': False,
        })
        rules = self.m.yaml_like_load((self.root / 'policies/export-rules.yaml').read_text())['targets']
        self.assertEqual({k: v for k, v in rules['workbuddy_rules_md'].items() if k != 'description'}, {
            'allow': ['public', 'project-public'], 'redact': ['local-private'],
            'reference_only': ['confidential'], 'deny': ['secret'],
        })
        for agent in ('workbuddy', 'workbuddy-ai', 'workbuddy_ai', 'codebuddy'):
            self.assertEqual(self.m.canonical_agent_id(agent), 'workbuddy')
            for level, expected in (('project-public', 'allow'), ('local-private', 'reference'),
                                    ('confidential', 'reference'), ('secret', 'deny')):
                with self.subTest(agent=agent, level=level):
                    response = self.m.get_memory({'id_or_path': f'{level}-body', 'agent': agent})
                    self.assertEqual(response.get('item', response)['access'], expected)
                    body = response.get('item', {}).get('body', '')
                    self.assertEqual('sharedneedle' in body, expected == 'allow')
                    self.assertEqual(memory_episodes.access(self.m, {'sensitivity': level}, agent), expected)
        notes = memory_views.build(self.root, self.m, 'sample', 'workbuddy-ai')
        self.assertIn('public-body', notes['source_ids'])
        self.assertNotIn('local-private-body', notes['source_ids'])
        row = next(row for row in memory_obsidian.agents_data(self.root, self.m) if row['id'] == 'workbuddy')
        self.assertIn('WorkBuddy AI', row['role'])
        self.assertFalse(row['cloud_processing'])

    def test_identity_defaults_and_bound_aliases_with_clear_mismatch_error(self):
        def identity(arguments):
            result = self.rpc('get', {'id_or_path': 'public-body', **arguments})
            return json.loads(result['result']['content'][0]['text'])['agent']

        self.assertEqual(identity({}), 'codex')
        os.environ['AGENT_MEMORY_DEFAULT_AGENT'] = 'workbuddy_ai'
        self.assertEqual(identity({}), 'workbuddy')
        self.assertEqual(identity({'agent': ''}), 'workbuddy')
        self.assertEqual(identity({'agent': 'codex'}), 'codex')
        os.environ['AGENT_MEMORY_DEFAULT_AGENT'] = 'codex'
        os.environ['AGENT_MEMORY_BOUND_AGENT'] = 'workbuddy-ai'
        for arguments in ({}, {'agent': ''}, {'agent': 'codebuddy'}, {'agent': 'workbuddy_ai'}):
            self.assertEqual(identity(arguments), 'workbuddy')
        denied = self.rpc('get', {'id_or_path': 'public-body', 'agent': 'claude-code'})
        self.assertEqual(denied['error']['message'], "MCP session is bound to agent 'workbuddy'; got 'claude-code'")
        schemas = {item['name']: item['inputSchema'] for item in self.m.tool_schemas()}
        for name in ('memory.get', 'memory.feedback'):
            self.assertEqual(schemas[name]['properties']['agent']['default'], 'workbuddy')
        feedback = self.rpc('feedback', {'id': 'public-body', 'verdict': 'helpful',
                                         'evidence': 'Local test confirmed the documented command.'})
        self.assertTrue(json.loads(feedback['result']['content'][0]['text'])['ok'])

    def test_bound_identity_cannot_be_replaced_by_delegation_or_dream_run(self):
        grant, _ = self.m.memory_delegation.issue(
            self.root, 'codex', self.m.agent_policy('codex'), 'worker', project='sample')
        os.environ['AGENT_MEMORY_BOUND_AGENT'] = 'workbuddy'
        denied = self.rpc('get', {'id_or_path': 'public-body', 'delegation_token': grant})
        self.assertEqual(denied['error']['message'], "MCP session is bound to agent 'workbuddy'; got 'codex'")
        denied = self.rpc('dream_next', {'project': 'sample'})
        self.assertIn('remote processing is not authorized', denied['error']['message'])
        with mock.patch.object(memory_native_task.dream, 'read_run', return_value=(None, {}, {'agent': 'codex'})):
            denied = self.rpc('dream_read', {'run_id': 'test-run'})
        self.assertEqual(denied['error']['message'], 'Dreaming run belongs to a different agent')


class WorkBuddyRecallHookTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'isolated home $literal'
        self.config = self.home / '.workbuddy'
        self.state_dir = self.root / 'agent-memory-workbuddy-recall'
        shutil.copytree(foundation.ROOT / 'docs/startup', self.root / 'docs/startup')
        source = self.root / startup.WORKBUDDY_HOOK_SOURCE
        source.parent.mkdir(parents=True)
        shutil.copy2(foundation.ROOT / startup.WORKBUDDY_HOOK_SOURCE, source)
        self.program = self.root / 'bin/agent-memory-mcp'
        self.program.parent.mkdir()
        self.program.write_text(f'#!{sys.executable}\n' + """
import json
import os
import sys
import time
from pathlib import Path

assert sys.argv[1] == 'context-pack'
assert sys.argv[2].startswith('--task=')
assert sys.argv[3:10] == ['--agent', 'workbuddy', '--budget-tokens', '6000', '--no-record-log', '--mode', 'auto_recall']
assert not sys.argv[10:] or sys.argv[10].startswith('--cwd=')
with Path(os.environ['BUDDY_TEST_CALLS']).open('a') as calls:
    calls.write('called\\n')
if os.environ.get('BUDDY_TEST_TIMEOUT'):
    time.sleep(30)
pack = json.loads(os.environ["BUDDY_TEST_PACK"])
previous = json.loads(os.environ["AMH_DELIVERY"]).get("seen", {})
current = {key: "r1" for key in pack["source_ids"]}
pack["source_ids"] = sorted(set(current) - set(previous))
pack["delivery"] = {"seen": dict(previous, **current)}
print(json.dumps(pack))
""")
        self.program.chmod(0o700)
        with mock.patch.dict(os.environ, WORKBUDDY_CONFIG_DIR=str(self.config)):
            self.assertTrue(startup.workbuddy_bundle_sync(self.root, home=self.home)['ok'])
        settings = json.loads((self.config / 'settings.json').read_text())
        self.command = settings['hooks']['UserPromptSubmit'][0]['hooks'][0]['command']
        self.calls = self.root / 'call-count'
        self.env = dict(os.environ, TMPDIR=str(self.root), BUDDY_TEST_CALLS=str(self.calls))

    def hook(self, prompt='example', source_ids=None, content='A memory pack', **overrides):
        payload = {'session_id': 'sample-session', 'cwd': str(self.home), 'prompt': prompt,
                   'hook_event_name': 'UserPromptSubmit', **overrides}
        env = dict(self.env, BUDDY_TEST_PACK=json.dumps({'mode': 'auto_recall', 'content': content, 'source_ids': source_ids or []}))
        return self.invoke(json.dumps(payload), env)

    def invoke(self, payload, env=None):
        program = self.command.replace('python3 ', shlex.quote(sys.executable) + ' ', 1)
        result = subprocess.run(['/bin/sh', '-c', program], input=payload, text=True,
                                env=env or self.env, capture_output=True, timeout=9)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        return result.stdout

    def test_recall_dedup_seen_sources_and_private_hashed_state(self):
        prompt = '--synthetic user prompt'
        result = self.hook('  ' + prompt + '\r\n', ['a'])
        self.assertEqual(json.loads(result), {'hookSpecificOutput': {
            'hookEventName': 'UserPromptSubmit',
            'additionalContext': '<agent-memory-auto-recall>\nA memory pack\n</agent-memory-auto-recall>',
        }})
        self.assertEqual(self.hook(prompt, ['a']), '')
        self.assertEqual(self.calls.read_text().splitlines(), ['called', 'called'])
        self.assertEqual(self.hook('second prompt', ['a']), '')
        self.assertIn('A memory pack', self.hook('third prompt', ['a', 'b']))
        self.assertEqual(self.hook('empty recall'), '')
        self.assertIn('A memory pack', self.hook('empty recall', ['c']))
        state_files = list(self.state_dir.glob('recall_*.json'))
        self.assertEqual(len(state_files), 1)
        state = state_files[0]
        self.assertEqual(state.name, f"recall_{hashlib.sha256(b'sample-session').hexdigest()[:24]}.json")
        self.assertEqual(stat.S_IMODE(self.state_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
        self.assertNotIn(prompt, state.read_text())
        self.assertEqual(json.loads(state.read_text()), {
            'seen': {'a': 'r1', 'b': 'r1', 'c': 'r1'},
        })
        self.assertEqual(len(self.calls.read_text().splitlines()), 6)

    def test_invalid_internal_empty_and_missing_binary_are_silent(self):
        self.assertEqual(self.hook(is_internal_continuation=True, source_ids=['a']), '')
        self.assertEqual(self.hook(' \r\n'), '')
        self.assertEqual(self.hook(prompt=None), '')
        self.assertEqual(self.hook(hook_event_name='Stop'), '')
        self.assertEqual(self.invoke('{invalid'), '')
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.state_dir.exists())
        self.program.unlink()
        self.assertEqual(self.hook(source_ids=['a']), '')

    def test_timeout_returns_success_with_zero_stdout_bytes(self):
        self.env['BUDDY_TEST_TIMEOUT'] = '1'
        self.assertEqual(self.hook(source_ids=['a']), '')
        self.assertEqual(self.calls.read_text(), 'called\n')
