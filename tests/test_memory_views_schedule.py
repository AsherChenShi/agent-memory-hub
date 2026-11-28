import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import unittest
from unittest import mock
import test_memory_foundation as foundation
import test_memory_dream as dream_tests
sys.path.insert(0,str(foundation.ROOT/'scripts'))
import memory_dream as dream
import memory_episodes as ep
import memory_schedule as schedule
import memory_views as views

class ViewsScheduleTests(unittest.TestCase):
    memory=foundation.FoundationTests.memory
    item=dream_tests.DreamTests.item

    def setUp(self):
        dream_tests.DreamTests.setUp(self)
        shutil.copy2(foundation.ROOT/'policies/export-rules.yaml',self.root/'policies/export-rules.yaml')

    def test_navigation_contains_only_active_exportable_canonical_project_memories(self):
        self.memory('ours','ours','project')
        self.memory('global')
        self.memory('foreign','other','project')
        self.memory('pending','ours','project',status='proposed')
        self.memory('private','ours','project',sensitivity='local-private')
        source=self.root/'sources/web/raw.md';source.parent.mkdir(parents=True)
        source.write_text(self.m.markdown_with_frontmatter(dict(id='raw',status='active',scope='project',project='ours',sensitivity='public'),'raw source'))
        result=views.build(self.root,self.m,'ours',budget=1500,write=True)
        self.assertEqual(set(result['source_ids']),{'ours','global'})
        self.assertEqual(set(result['source_hashes']),{'ours','global'})
        self.assertTrue((self.root/result['path']).exists())
        for budget in (1,150,500,1500):
            result=views.build(self.root,self.m,'ours',budget=budget)
            self.assertLessEqual(len(result['content'].encode()),budget)
            for ident in result['source_ids']:
                self.assertIn('`'+ident+'`',result['content'])
        payload=self.m.call_tool('memory.navigation',{'project':'ours'})
        self.assertIn('ours',payload['content'][0]['text'])

    def test_navigation_rebuild_tracks_source_changes_and_does_not_modify_sources(self):
        source=self.memory('ours','ours','project')
        before=source.read_text()
        first=views.build(self.root,self.m,'ours',write=True)
        self.assertEqual(source.read_text(),before)
        source.write_text(before+'\nnew evidence\n')
        second=views.build(self.root,self.m,'ours',write=True)
        self.assertNotEqual(first['source_hashes']['ours']['hash'],second['source_hashes']['ours']['hash'])

    def test_tick_is_incremental_and_never_creates_proposals(self):
        with mock.patch.object(dream,'local_infer',return_value={'changes':[self.item()]}) as model:
            first=schedule.tick(self.root,self.m,'ours',endpoint='local',model='synthetic',backend='local')
            self.assertEqual(first['state'],'analyzed')
            self.assertTrue(first['pending_review_only'])
            second=schedule.tick(self.root,self.m,'ours',endpoint='local',model='synthetic',backend='local')
            self.assertEqual(second['state'],'unchanged')
            self.assertEqual(model.call_count,1)
            row=json.loads(self.source.read_text());row['session_id']='s2';row['event_id']='e2'
            self.source.write_text(json.dumps(row)+'\n')
            ep.import_episode(self.root,self.source,'ours','project-public')
            model.return_value={'changes':[]}
            third=schedule.tick(self.root,self.m,'ours',endpoint='local',model='synthetic',backend='local')
            self.assertEqual(third['sessions'],['s2'])
            self.assertEqual(model.call_count,2)
        self.assertEqual(list(self.root.glob('inbox/proposals/*.md')),[])

    def test_failed_tick_retries_without_losing_input(self):
        with mock.patch.object(dream,'local_infer',side_effect=OSError('model unavailable')):
            with self.assertRaises(OSError):
                schedule.tick(self.root,self.m,'ours',endpoint='local',model='synthetic',backend='local')
        with mock.patch.object(dream,'local_infer',return_value={'changes':[]}) as model:
            result=schedule.tick(self.root,self.m,'ours',endpoint='local',model='synthetic',backend='local')
            self.assertEqual(result['sessions'],['s1'])
            self.assertEqual(model.call_count,1)

    def test_schedule_is_valid_and_inactive_until_explicit_installation(self):
        result=schedule.schedule(self.root,'ours','codex','http://127.0.0.1:8080/v1/chat/completions','synthetic',backend='local')
        document=plistlib.loads(Path(result['path']).read_bytes())
        self.assertFalse(result['installed']);self.assertFalse(result['enabled'])
        self.assertFalse(document['RunAtLoad'])
        self.assertIn('tick',document['ProgramArguments'])
        self.assertNotIn('approve',document['ProgramArguments'])
        self.assertEqual(document['StartInterval'],86400)
        for endpoint in ('https://api.example.test/v1/chat/completions','http://localhost/v1/chat/completions'):
            with self.assertRaises(ValueError):
                schedule.schedule(self.root,'ours','codex',endpoint,'synthetic',backend='local')

    def test_document_links_and_runtime_entry_points_exist(self):
        import re
        for relative in ('README.md','README.zh-CN.md','AGENTS.md','docs/index.md','docs/implementation-map.md','docs/local-memory-upgrade.md'):
            file=foundation.ROOT/relative
            for target in re.findall(r'\]\(([^)#]+)(?:#[^)]*)?\)',file.read_text()):
                if '://' not in target and not target.startswith('~'):
                    self.assertTrue((file.parent/target).exists(),relative+': '+target)
        result=subprocess.run([sys.executable,str(foundation.ROOT/'bin/agent-memory-cli'),'--help'],capture_output=True,text=True)
        self.assertEqual(result.returncode,0)
        for command in ('episodes','dream','views'):
            self.assertIn(command,result.stdout)

    def test_runtime_paths_are_gitignored(self):
        for path in ('reports/dreams/demo/input.json','indexes/memory-write.lock',
                     'exports/codex/ours/MEMORY.md','sources/conversations/ours/s1.jsonl',
                     'inbox/transactions/demo.json'):
            result=subprocess.run(['git','check-ignore','--no-index',path],cwd=foundation.ROOT,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,path)

    def test_complete_cli_flow_in_a_separate_synthetic_vault(self):
        # Each call is a new process, so acceptance does not depend on a loaded
        # Python object, a real personal memory, or an installed model.
        shutil.copytree(foundation.ROOT/'bin',self.root/'bin')
        shutil.copytree(foundation.ROOT/'scripts',self.root/'scripts',ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(foundation.ROOT/'policies',self.root/'policies',dirs_exist_ok=True)
        self.memory('old','ours','project')
        def command(*args):
            p=subprocess.run([sys.executable,str(self.root/'bin/agent-memory-cli'),*args],capture_output=True,text=True,cwd=self.root)
            self.assertEqual(p.returncode,0,p.stderr+p.stdout)
            return json.loads(p.stdout)
        run=command('dream','prepare','--project','ours')['run_id']
        response=self.root/'response.json';response.write_text(json.dumps({'changes':[self.item('supersede',['old'])]}))
        command('dream','analyze',run,'--response',str(response))
        shown=command('dream','show',run)
        self.assertEqual(shown['changes'][0]['target_ids'],['old'])
        proposal=command('dream','propose',run,'--select','1','--confirmed')['proposals']['1']
        command('proposals','approve',proposal)
        nav=command('views','build','--project','ours')
        self.assertIn(proposal,nav['source_ids'])
        self.assertNotIn('old',nav['source_ids'])
        get=subprocess.run([sys.executable,str(self.root/'bin/agent-memory-mcp'),'get',proposal],capture_output=True,text=True,cwd=self.root)
        self.assertEqual(get.returncode,0,get.stderr)
        item=json.loads(get.stdout)['item']
        self.assertEqual(item['evidence_refs'],['s1:e1'])
        self.assertIn('Use python unittest',item['body'])

if __name__=='__main__':
    unittest.main()
