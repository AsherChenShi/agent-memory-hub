import json
from pathlib import Path
import sys
import unittest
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

if __name__=='__main__':
    unittest.main()
