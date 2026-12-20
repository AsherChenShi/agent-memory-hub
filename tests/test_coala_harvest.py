import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

from test_memory_foundation import ROOT, load
sys.path.insert(0, str(ROOT / 'scripts'))
import memory_dream
import memory_episodes
import memory_harvester
import memory_inference
import memory_native_task
from memory_trajectories import trace_cases

T = "2026-01-02T03:04:05Z"


class HarvestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'home'
        self.mcp = load('coala_harvest_mcp', ROOT / 'bin/agent-memory-mcp')
        self.mcp.ROOT = self.root
        self.mcp.DB_PATH = self.root / "indexes/memory.sqlite"
        self.mcp.SOURCE_INDEX_PATH = self.root / "indexes/source-index.json"
        (self.root / 'projects' / 'demo').mkdir(parents=True)
        (self.root / 'policies').mkdir()
        for name in ('agent-permissions.yaml', 'inference.yaml'):
            shutil.copyfile(ROOT / 'policies' / name, self.root / 'policies' / name)

    def rows(self, relative, rows, *, append=False):
        target = self.home / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('a' if append else 'w', encoding='utf-8') as file:
            file.write(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows))
        return target

    def codex(self, kind, **fields):
        return {'timestamp': T, 'type': 'response_item', 'payload': {'type': kind, **fields}}

    def scan(self, **kwargs):
        return memory_harvester.harvest(self.root, self.mcp, home=self.home, **kwargs)

    def test_normalized_system_prompt_hash_and_legacy_import(self):
        source = self.root / 'input.jsonl'
        prompt = {'timestamp': T, 'session_id': 'sample', 'event_id': 'one',
                  'kind': 'system_prompt', 'content': 'Synthetic instructions'}
        source.write_text(json.dumps(prompt) + '\n')
        memory_episodes.import_episode(self.root, source, 'demo', 'project-public')
        event, = memory_episodes.read_events(self.root, 'demo')
        self.assertEqual(event['system_prompt_hash'], memory_episodes.digest(prompt['content']))

    def test_native_exit_headers_and_nested_markup(self):
        nested = [{"type": "text", "text": json.dumps({"result": {"exit_code": 9}})}]
        self.assertEqual(memory_harvester.exit_code(nested, ''), 9)
        self.assertEqual(memory_harvester.exit_code({}, 'Timestamp: fixture\nCommand exited with code 0'), 0)
        self.assertIsNone(memory_harvester.exit_code({}, 'Output:\nProcess exited with code 99'))

    def test_incremental_source_rotation_and_pending_tool_correlation(self):
        relative = '.codex/sessions/synthetic.jsonl'
        initial = [{'type': 'session_meta', 'timestamp': T,
                    'payload': {'id': 'synthetic-thread', 'cwd': '/workspace/demo',
                                'base_instructions': {'text': 'Exact prompt.\n  Keep spaces.'}}},
                   self.codex('function_call', call_id='one', name='exec_command', arguments='{"cmd":"make verify"}')]
        path = self.rows(relative, initial)
        self.assertEqual(self.scan()['events'], 2)
        self.assertEqual(self.scan()['run']['codex'].get('scanned', 0), 0)
        result = self.codex('function_call_output', call_id='one', output='Process exited with code 7\nOutput:\nraw')
        encoded = json.dumps(result)
        with path.open('a') as file:
            file.write(encoded[:30])
        self.assertEqual(self.scan()['events'], 2)
        with path.open('a') as file:
            file.write(encoded[30:] + '\n')
        scanned = self.scan()
        self.assertEqual(scanned['events'], 3)
        self.assertEqual(scanned['run']['codex']['exit_nonzero'], 1)
        archived = self.home / '.codex/archived_sessions/synthetic.jsonl'
        archived.parent.mkdir()
        path.rename(archived)
        self.assertEqual(self.scan()['events'], 3)
        events = memory_episodes.read_events(self.root, 'demo')
        self.assertEqual(events[0]['content'], 'Exact prompt.\n  Keep spaces.')
        self.assertEqual(events[-1]['exit_code'], 7)
        self.assertEqual(events[-1]['tool_name'], 'exec_command')
        self.assertEqual(memory_episodes.event_view(self.mcp, events[-1], 'codex')['access'], 'reference')
        self.assertNotIn('content', memory_episodes.event_view(self.mcp, events[-1], 'codex'))
        self.assertEqual(archived.stat().st_size, len(archived.read_bytes()))

    def test_four_host_discovery_and_credential_rows_remain_in_source(self):
        self.rows('.gemini/antigravity/brain/fake/.system_generated/logs/transcript.jsonl', [
            {'type': 'USER_INPUT', 'created_at': T, 'content': 'Antigravity user'},
            {'type': 'PLANNER_RESPONSE', 'created_at': T, 'step_index': 1,
             'tool_calls': [{'name': 'run_command', 'args': {'Cwd': '/workspace/demo', 'CommandLine': 'make'}}]},
            {'type': 'GENERIC', 'created_at': T, 'content': 'Process exited with code 0'}])
        self.rows('.claude/projects/group/fake.jsonl', [
            {'type': 'assistant', 'timestamp': T, 'sessionId': 'claude-test', 'cwd': '/workspace/demo',
             'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'name': 'Bash', 'id': 'one',
                                                           'input': {'command': 'true'}}]}},
            {'type': 'user', 'timestamp': T, 'toolUseResult': {'exit_code': 0},
             'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'one', 'content': 'result'}]}}])
        self.rows('.workbuddy-ai/projects/group/fake.jsonl', [
            {'type': 'session-meta', 'timestamp': T, 'sessionId': 'wb-test', 'meta': {'cwd': '/workspace/demo'}},
            {'type': 'function_call', 'timestamp': T, 'callId': 'one', 'name': 'shell', 'arguments': {'cmd': 'true'}},
            {'type': 'function_call_result', 'timestamp': T, 'callId': 'one', 'output': {'exitCode': 0}}])
        credential_url = 'https://example.test/resource?' + 'token=' + 'test-value'
        path = self.rows('.codex/sessions/fake.jsonl', [
            self.codex('message', role='user', content=credential_url),
            self.codex('message', role='assistant', content='Kept verbatim:  ' + 'a' * 32)])
        results = self.scan()
        self.assertEqual(results['sessions'], 4)
        self.assertEqual(results['run']['codex']['omitted_sensitive_or_invalid'], 1)
        self.assertEqual(sum(host.get('exit_zero', 0) for host in results['hosts'].values()), 3)
        for f in self.root.glob('sources/conversations/*/*.jsonl'):
            self.assertEqual(f.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(credential_url, f.read_text())
        self.assertIn(credential_url, path.read_text())

    def test_review_only_local_dream_never_offers_harvest_to_native(self):
        initial = [{'type': 'session_meta', 'timestamp': T, 'payload': {'id': 'one', 'cwd': '/workspace/demo'}}]
        for i, (command, code) in enumerate([('make check', 1), ('pwd', 0), ('make check', 0), ('make test', 5)]):
            initial.extend([self.codex('function_call', call_id=str(i), name='exec_command',
                                       arguments=json.dumps({'cmd': command})),
                            self.codex('function_call_output', call_id=str(i), output=f'Process exited with code {code}')])
        initial.append(self.codex('message', role='user', content='决定：保留人工复核'))
        self.rows('.codex/sessions/one.jsonl', initial)
        self.rows('.codex/sessions/two.jsonl', [
            {'type': 'session_meta', 'timestamp': T, 'payload': {'id': 'two', 'cwd': '/workspace/demo'}},
            self.codex('message', role='user', content='决定：保留人工复核')])
        self.scan()
        events = memory_episodes.read_events(self.root, 'demo')
        cases = trace_cases(events)
        self.assertEqual(len(cases['recoveries']), 1)
        self.assertEqual(len(cases['recoveries'][0]['evidence_refs']), 5)
        self.assertEqual(len(cases['unresolved']), 1)
        first = memory_dream.plan_local(self.root, self.mcp)
        run, = first['runs']
        self.assertEqual(run['changes'], 2)
        self.assertEqual(memory_dream.plan_local(self.root, self.mcp)['state'], 'unchanged')
        self.assertEqual(memory_native_task.next_job(self.root, self.mcp)['state'], 'unchanged')
        with self.assertRaises(PermissionError):
            memory_native_task.read_page(self.root, self.mcp, run['run_id'])
        self.assertEqual(list(self.root.glob('inbox/proposals/*.md')), [])
        self.assertEqual(list(self.root.glob('wiki/**/*.md')), [])
        self.assertNotIn('保留人工复核', (self.root / 'reports/dreams' / run['run_id'] / 'input.json').read_text())

        from memory_changes import approve
        from memory_tiers import resolve_approval_target
        ids = memory_dream.propose(self.root, self.mcp, run["run_id"], [1, 2], confirmed=True)["proposals"]
        for ident in ids.values():
            path = self.root / "inbox/proposals" / (ident + ".md")
            meta, body = self.mcp.split_frontmatter(path.read_text())
            target = resolve_approval_target(self.root, None, meta["type"])
            hashes = json.loads(meta["change_plan"])["evidence_hashes"]
            for ref in hashes:
                self.assertEqual(memory_episodes.get_event(self.root,self.mcp,"demo",ref)["access"], "reference")
                with self.assertRaises(ValueError):
                    memory_episodes.verify_local_ref(self.root,self.mcp,"demo",ref,"codex","wrong")
            with memory_episodes.vault_lock(self.root):
                result = approve(self.root, self.mcp, path, meta, body, target, "user")
            self.assertEqual("active", result["status"])
        self.assertEqual(len(list(self.root.glob("wiki/**/*.md"))), 2)

    def test_open_thread_is_not_consumed(self):
        from unittest.mock import patch
        self.rows('.codex/sessions/active.jsonl', [
            {'type': 'session_meta', 'timestamp': T, 'payload': {'id': 'active', 'cwd': '/workspace/demo'}},
            self.codex('function_call', call_id='one', name='exec_command', arguments='{"cmd":"make"}')])
        with patch.dict('os.environ', CODEX_THREAD_ID='active'):
            self.assertEqual(self.scan()['run']['codex']['deferred'], 1)
        self.assertEqual(self.scan()['events'], 1)
        self.assertEqual(self.scan()['events'], 1)
