import copy
import json
from pathlib import Path
import shutil
import sys
import unittest
from unittest import mock
import test_memory_foundation as foundation
import test_memory_dream as dream_tests
sys.path.insert(0,str(foundation.ROOT/'scripts'))
import memory_dream as dream
import memory_episodes as ep
import memory_native_task as native

class NativeTaskTests(unittest.TestCase):
    memory=foundation.FoundationTests.memory
    item=dream_tests.DreamTests.item

    def setUp(self):
        dream_tests.DreamTests.setUp(self)
        shutil.copy2(foundation.ROOT/'policies/inference.yaml',self.root/'policies/inference.yaml')
        self.m.load_policy=lambda:{'agents':{'codex':{'allowed_scopes':['global','project'],
            'max_sensitivity':'project-public','sensitive_access':'reference_only','cloud_processing':True}}}

    def read_all(self,run):
        cursor=0;parts=[]
        while True:
            page=native.read_page(self.root,self.m,run,cursor,limit=137)
            self.assertLessEqual(len(page['data']),137)
            parts.append(page['data'])
            cursor=page['next_cursor']
            if cursor is None:break
        return json.loads(''.join(parts))

    def test_next_resumes_paginates_and_submit_only_creates_an_idempotent_draft(self):
        first=native.next_job(self.root,self.m)
        second=native.next_job(self.root,self.m)
        self.assertEqual(first['run_id'],second['run_id'])
        snapshot=self.read_all(first['run_id'])
        self.assertEqual(snapshot['events'][0]['content_hash'],ep.digest(snapshot['events'][0]['content']))
        response={'changes':[self.item()]}
        result=native.submit(self.root,self.m,first['run_id'],first['input_hash'],response)
        self.assertTrue(result['pending_review_only'])
        self.assertFalse(result['duplicate'])
        self.assertTrue(native.submit(self.root,self.m,first['run_id'],first['input_hash'],response)['duplicate'])
        self.assertEqual(native.next_job(self.root,self.m)['state'],'unchanged')
        self.assertEqual(list(self.root.glob('wiki/**/*.md')),[])
        self.assertEqual(list(self.root.glob('inbox/proposals/*.md')),[])
        self.assertEqual(dream.read_run(self.root,first['run_id'])[1]['inference']['backend'],'codex-task')

    def test_private_projects_are_not_exposed_to_the_task(self):
        private=self.root/'private.jsonl'
        row=json.loads(self.source.read_text());row['session_id']='private';row['content']='private body marker'
        private.write_text(json.dumps(row)+'\n');ep.import_episode(self.root,private,'private-project')
        first=native.next_job(self.root,self.m)
        self.assertEqual(first['project'],'ours')
        native.submit(self.root,self.m,first['run_id'],first['input_hash'],{'changes':[]})
        remaining=native.next_job(self.root,self.m)
        self.assertEqual(remaining,{'state':'unchanged','eligible_jobs':0})
        self.assertNotIn('private-project',json.dumps(remaining))
        for path in self.root.glob('reports/dreams/*/input.json'):
            self.assertNotIn('private body marker',path.read_text())

    def test_wrong_hash_unsupported_plan_and_overwrite_are_refused(self):
        first=native.next_job(self.root,self.m)
        with self.assertRaises(ValueError):native.submit(self.root,self.m,first['run_id'],'wrong',{'changes':[]})
        invalid=self.item();invalid['evidence_refs']=['unknown:event']
        with self.assertRaises(ValueError):native.submit(self.root,self.m,first['run_id'],first['input_hash'],{'changes':[invalid]})
        native.submit(self.root,self.m,first['run_id'],first['input_hash'],{'changes':[]})
        with self.assertRaises(ValueError):native.submit(self.root,self.m,first['run_id'],first['input_hash'],{'changes':[self.item()]})

    def test_permission_revocation_blocks_read_and_submit(self):
        first=native.next_job(self.root,self.m)
        policy=self.m.load_policy();policy['agents']['codex']['cloud_processing']=False
        self.m.load_policy=lambda:policy
        for function,args in [(native.next_job,()),(native.read_page,(first['run_id'],)),
                              (native.submit,(first['run_id'],first['input_hash'],{'changes':[]}))]:
            with self.assertRaises(PermissionError):function(self.root,self.m,*args)

    def test_mcp_native_tools_execute_the_real_bridge(self):
        names={t['name'] for t in self.m.tool_schemas()}
        self.assertTrue({'memory.dream_next','memory.dream_read','memory.dream_submit'}<=names)
        job=json.loads(self.m.call_tool('memory.dream_next',{})['content'][0]['text'])
        page=json.loads(self.m.call_tool('memory.dream_read',{'run_id':job['run_id']})['content'][0]['text'])
        self.assertEqual(page['input_hash'],job['input_hash'])
        result=json.loads(self.m.call_tool('memory.dream_submit',{'run_id':job['run_id'],
            'input_hash':job['input_hash'],'response':{'changes':[]}})['content'][0]['text'])
        self.assertEqual(result['state'],'analyzed')
        self.assertEqual(list(self.root.glob('inbox/proposals/*.md')),[])

    def test_invalid_page_cursor_and_size_are_refused(self):
        first=native.next_job(self.root,self.m)
        for cursor,limit in [(-1,3000),(999999,3000),(0,3001),(0,0)]:
            with self.assertRaises(ValueError):native.read_page(self.root,self.m,first['run_id'],cursor,limit)

    def test_changed_memory_requires_a_fresh_snapshot(self):
        path=self.memory('old','ours','project')
        first=native.next_job(self.root,self.m)
        path.write_text(path.read_text()+'\nHuman change\n')
        second=native.next_job(self.root,self.m)
        self.assertNotEqual(first['run_id'],second['run_id'])
        with self.assertRaises(ValueError):native.submit(self.root,self.m,first['run_id'],first['input_hash'],{'changes':[]})

    def test_large_group_does_not_block_queue(self):
        prepare = dream.prepare
        def limited(*args, **kw):
            if "huge" in kw["sessions"]:
                raise ValueError("byte budget")
            return prepare(*args, **kw)
        events = native.read_events(self.root, "ours", include_harvest=False)
        extra = dict(events[0], session_id="huge", kind="user_message")
        with mock.patch.object(native, "read_events", return_value=[extra, *events]), mock.patch.object(dream, "prepare", limited):
            job = native.next_job(self.root, self.m, "ours")
        self.assertNotIn("huge", [e["session_id"] for e in self.read_all(job["run_id"])["events"]])
        call = dict(extra, kind="tool_call", tool_call_id="one")
        result = dict(call, kind="tool_result")
        self.assertEqual([[call, extra, result]], list(native.groups([call, extra, result])))

if __name__=='__main__':unittest.main()
