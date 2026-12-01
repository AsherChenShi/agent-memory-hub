from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest import mock
import test_memory_foundation as foundation
ROOT=foundation.ROOT
sys.path.insert(0,str(ROOT/'scripts'))
import memory_episodes as ep

class EpisodeTests(unittest.TestCase):
    def setUp(self):
        foundation.FoundationTests.setUp(self)
        self.m.load_policy=lambda:{'agents':{'codex':{'allowed_scopes':['global','project'],'max_sensitivity':'project-public','sensitive_access':'reference_only'}}}

    def source(self,content='episodeonlyneedle',kind='user_message',session='session-one',event='event-one',**extra):
        row=dict(session_id=session,event_id=event,timestamp='2026-11-20T10:00:00+08:00',kind=kind,content=content)
        row.update(extra)
        path=self.root/'input.jsonl'
        path.write_text(json.dumps(row,ensure_ascii=False)+'\n')
        return path

    def test_import_is_immutable_and_idempotent(self):
        path=self.source()
        first=ep.import_episode(self.root,path,'ours','project-public')
        self.assertFalse(first['duplicate'])
        self.assertTrue(ep.import_episode(self.root,path,'ours','project-public')['duplicate'])
        self.source('changed')
        with self.assertRaisesRegex(ValueError,'immutable'):
            ep.import_episode(self.root,path,'ours','project-public')
        self.assertEqual(ep.get_event(self.root,self.m,'ours','session-one:event-one')['content'],'episodeonlyneedle')

    def test_speaker_claims_are_preserved_and_do_not_enter_canonical_recall(self):
        ep.import_episode(self.root,self.source('all tests passed episodeonlyneedle','assistant_message'),'ours','project-public')
        hit=ep.search(self.root,self.m,'ours','episodeonlyneedle')[0]
        self.assertEqual(hit['kind'],'assistant_message')
        self.assertNotIn('verification_kind',hit)
        self.assertEqual(self.m.search_memories({'query':'episodeonlyneedle'})['items'],[])
        self.assertEqual(ep.search(self.root,self.m,'other','episodeonlyneedle'),[])

    def test_private_and_unknown_agent_cannot_read_bodies(self):
        ep.import_episode(self.root,self.source(),'ours')
        item=ep.get_event(self.root,self.m,'ours','session-one:event-one')
        self.assertEqual(item['access'],'reference')
        self.assertNotIn('content',item)
        self.assertEqual(ep.search(self.root,self.m,'ours','episodeonlyneedle'),[])
        with self.assertRaises(PermissionError):
            ep.get_event(self.root,self.m,'ours','session-one:event-one','unknown')

    def test_rejects_secrets_urls_bad_ids_and_timestamps_without_writes(self):
        cases=[dict(content='sk-proj-'+'Ab93Cd72Ef61'+'Gh50Ij49Kl38Mn27'),
               dict(content='https://example.test/path?token=REDACTED'),
               dict(session='../escape'),dict(timestamp='2026-11-20T10:00:00')]
        for case in cases:
            with self.subTest(case=list(case)):
                with self.assertRaises(ValueError):
                    ep.import_episode(self.root,self.source(**case),'ours')
        self.assertEqual(list(self.root.glob('sources/**/*.jsonl')),[])

    def test_corrupted_hash_or_changed_metadata_is_refused(self):
        result=ep.import_episode(self.root,self.source(),'ours','project-public')
        path=self.root/result['path']
        row=json.loads(path.read_text())
        row['content']='changed after import'
        path.write_text(json.dumps(row)+'\n')
        with self.assertRaisesRegex(ValueError,'hash mismatch'):
            ep.read_events(self.root,'ours')

    def test_tool_result_requires_call_and_keeps_failure_evidence(self):
        path=self.source('tests failed','tool_result',tool_call_id='call-one',exit_code=1)
        with self.assertRaisesRegex(ValueError,'tool_call'):
            ep.import_episode(self.root,path,'ours','project-public')
        result=json.loads(path.read_text())
        call=dict(result,event_id='call-event',kind='tool_call',content='run tests')
        del call['exit_code']
        path.write_text(json.dumps(call)+'\n'+json.dumps(result)+'\n')
        ep.import_episode(self.root,path,'ours','project-public')
        observed=ep.get_event(self.root,self.m,'ours','session-one:event-one')
        self.assertEqual(observed['exit_code'],1)
        self.assertEqual(observed['tool_call_id'],'call-one')

    def test_empty_duplicate_events_and_symlink_escape_refused(self):
        path=self.source()
        path.write_text(path.read_text()*2)
        with self.assertRaises(ValueError):
            ep.import_episode(self.root,path,'ours')
        with self.assertRaises(ValueError):
            ep.import_episode(self.root,self.source(),'../escape')
        (self.root/'sources').symlink_to('/tmp',target_is_directory=True)
        with self.assertRaises(ValueError):
            ep.import_episode(self.root,self.source(),'ours')


class WorkBuddyEpisodeTests(unittest.TestCase):
    def setUp(self):
        foundation.FoundationTests.setUp(self)
        self.cli = foundation.load('workbuddy_episode_cli', ROOT / 'bin/agent-memory-cli')
        self.cli.ROOT = self.root
        self.cli._mcp = lambda: self.fail('episode import and normalization do not need an MCP client')
        self.input = self.root / 'working-session.jsonl'

    def raw(self, rows):
        self.input.write_text(ep.serialize_jsonl(rows), encoding='utf-8')

    def run_cli(self, *args, code=0):
        with mock.patch.object(sys, 'argv', ['agent-memory-cli', 'episodes', *args]), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.cli.main(), code, err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_normalize_stdout_and_import_auto_explicit_and_hub_formats(self):
        timestamp = 1_700_000_000_123
        self.raw([
            {'type': 'message', 'role': 'system', 'content': 'system-only'},
            {'type': 'message', 'id': 'u1', 'timestamp': timestamp, 'role': 'user', 'content': [
                {'type': 'input_text', 'text': 'First line\u2028second'},
                {'type': 'image_blob_ref', 'fileName': 'diagram.png', 'mimeType': 'image/png',
                 'sizeBytes': 512, 'blobId': 'b1'},
            ]},
            {'type': 'function_call_result', 'timestamp': timestamp, 'callId': 'absent', 'output': 'orphan'},
            {'type': 'function_call', 'timestamp': timestamp, 'callId': 'paired', 'name': 'lookup',
             'arguments': '{malformed raw argument'},
            {'type': 'function_call_result', 'timestamp': timestamp, 'callId': 'paired', 'exitCode': 1,
             'output': [{'type': 'text', 'text': 'result'}, {'type': 'text', 'text': 'detail'}]},
            {'type': 'function_call_result', 'timestamp': timestamp, 'callId': 'paired',
             'output': {'nested': ['structured', {'detail': 1}]}},
            {'type': 'function_call_result', 'timestamp': timestamp, 'callId': 'paired',
             'output': {'type': 'text', 'text': 'single block'}},
            {'type': 'function_call', 'timestamp': timestamp, 'callId': 'incomplete', 'name': 'lookup',
             'arguments': '{"query": "value"}'},
            {'type': 'file-history-snapshot', 'content': 'internal'},
            {'type': 'reasoning', 'content': 'internal'},
            {'type': 'resend-fork-notice', 'content': 'internal'},
            {'type': 'ai-title', 'content': 'internal'},
            {'type': 'message', 'id': 'a1', 'timestamp': '2023-11-15T06:13:20.456+08:00',
             'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Done'}]},
            {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '   '}]},
            {'type': 'session-meta', 'payload': {'sessionId': 'actual-session', 'cwd': '/synthetic/project'}},
        ])
        stdout, stderr = self.run_cli('normalize', '--file', str(self.input), '--format', 'workbuddy')
        self.assertEqual(stderr, '')
        events = [json.loads(line) for line in stdout.split('\n') if line]
        self.assertEqual([row['kind'] for row in events], [
            'user_message', 'tool_call', 'tool_result', 'tool_result', 'tool_result', 'tool_call', 'assistant_message',
        ])
        self.assertEqual({row['session_id'] for row in events}, {'actual-session'})
        self.assertEqual({row['agent'] for row in events}, {'workbuddy'})
        self.assertEqual({row['cwd'] for row in events}, {'/synthetic/project'})
        self.assertEqual(events[0]['timestamp'], '2023-11-14T22:13:20.123Z')
        self.assertEqual(events[-1]['timestamp'], '2023-11-14T22:13:20.456000Z')
        self.assertEqual(events[0]['content'],
                         'First line\u2028second\n[attachment: diagram.png (image/png, 512B, blob_id=b1)]')
        self.assertEqual(events[1]['content'], '{malformed raw argument')
        self.assertEqual(events[2]['content'], 'result\ndetail')
        self.assertEqual(events[2]['tool_name'], 'lookup')
        self.assertEqual(events[2]['tool_call_id'], 'paired')
        self.assertEqual(events[2]['exit_code'], 1)
        self.assertEqual(json.loads(events[3]['content']), {'nested': ['structured', {'detail': 1}]})
        self.assertEqual(events[4]['content'], 'single block')
        self.assertEqual(events[5]['tool_call_id'], 'incomplete')

        out = self.root / 'normalized.jsonl'
        result, _ = self.run_cli('normalize', '--file', str(self.input), '--out', str(out))
        self.assertEqual(json.loads(result), {'events': len(events), 'path': str(out)})
        self.assertEqual(out.read_text(), stdout)
        _, error = self.run_cli('normalize', '--file', str(self.input), '--out', str(out), code=1)
        self.assertIn('output must be a new file', error)
        for path, format_name, duplicate in ((self.input, 'auto', False), (self.input, 'workbuddy', True),
                                                (out, 'normalized', True)):
            stdout, stderr = self.run_cli('import', '--file', str(path), '--format', format_name, '--project', 'ours')
            self.assertEqual(stderr, '')
            self.assertEqual(json.loads(stdout)['duplicate'], duplicate)
        original = ep.read_events(self.root, 'ours')
        self.assertEqual([row['content'] for row in original], [row['content'] for row in events])
        self.assertEqual({row['sensitivity'] for row in original}, {'local-private'})

    def test_filename_fallback_and_waiting_for_an_actual_call(self):
        self.raw([
            {'type': 'function_call_result', 'callId': 'c1', 'output': 'already happened'},
            {'type': 'message', 'message': {'role': 'user', 'content': 'hello'},
             'timestamp': '2026-12-01T01:00:00'},
            {'type': 'function_call', 'callId': 'c1', 'name': 'work', 'timestamp': '1700000000123'},
        ])
        events = ep.normalize_workbuddy_jsonl(self.input)
        self.assertEqual([row['kind'] for row in events], ['user_message', 'tool_call'])
        self.assertEqual({row['session_id'] for row in events}, {'working-session'})
        self.assertEqual(events[0]['timestamp'], '2026-12-01T01:00:00Z')
        self.assertNotIn('cwd', events[0])
        self.assertEqual(ep.normalize_workbuddy_jsonl(self.input), events)

    def test_workbuddy_import_refuses_secrets_oversize_and_mixed_sessions_before_writing(self):
        row = {'type': 'message', 'role': 'user', 'timestamp': 1_700_000_000_123}
        for rows, expected in [
            ([{**row, 'content': 'https://example.test/path?token=REDACTED'}], 'access-bearing URL refused'),
            ([{**row, 'content': 'x' * 1_000_001}], 'at most 1 MB'),
            ([{**row, 'content': 'one', 'sessionId': 'one'},
              {**row, 'content': 'two', 'sessionId': 'two'}], 'belongs to a different session'),
        ]:
            with self.subTest(expected=expected):
                self.raw(rows)
                stdout, error = self.run_cli('import', '--file', str(self.input), '--project', 'ours', code=1)
                self.assertEqual(stdout, '')
                self.assertIn(expected, error)
        self.input.write_bytes(b' ' * (ep.EPISODE_MAX_BYTES + 1))
        _, error = self.run_cli('import', '--file', str(self.input), '--project', 'ours', code=1)
        self.assertIn('episode exceeds 8 MB', error)
        self.assertFalse((self.root / 'sources').exists())

if __name__=='__main__':
    unittest.main()
