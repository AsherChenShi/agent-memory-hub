import argparse
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod

class FoundationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root/"policies").mkdir()
        (self.root/"policies/staleness-thresholds.yaml").write_text((ROOT/"policies/staleness-thresholds.yaml").read_text())
        self.m = load('memory_test', ROOT/'bin/agent-memory-mcp')
        self.m.ROOT = self.root
        self.m.DB_PATH = self.root/'indexes/memory.sqlite'
        self.m.load_policy = lambda: {'agents': {'codex': {'max_sensitivity':'project-public'}}}

    def memory(self, ident, project='', scope='global', sensitivity='public', **meta):
        path = self.root/'wiki/nodes'/f'{ident}.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        data = dict(id=ident,title='memory overview rules context decision pitfalls '+ident,
                    status='active',type='pitfall',scope=scope,project=project,
                    sensitivity=sensitivity,authority_level='inferred',updated_at='2020-01-01')
        data.update(meta)
        path.write_text(self.m.markdown_with_frontmatter(data,'sharedneedle 中文经验与适用范围'))
        return path

    def test_generated_frontmatter_roundtrips_json_and_quoted_lists(self):
        metadata={'id':'quoted', 'change_plan':json.dumps({'claim':'a "quoted" # claim'}),
                  'applicability':'only "A" # scope', 'evidence_refs':['s1:e1','comma,inside']}
        parsed,_=self.m.split_frontmatter(self.m.markdown_with_frontmatter(metadata,'body'))
        self.assertEqual(parsed,metadata)

    def test_unknown_project_does_not_recall_another_project(self):
        self.memory('global')
        self.memory('foreign','other','project')
        pack=self.m.context_pack({'task':'memory overview','cwd':'/unregistered','budget_tokens':6000})
        self.assertIn('global',pack['source_ids'])
        self.assertNotIn('foreign',pack['source_ids'])

    def test_known_project_includes_global_and_its_own_memory(self):
        self.memory('global')
        self.memory('ours','ours','project')
        self.memory('foreign','other','project')
        pack=self.m.context_pack({'task':'memory overview','project':'ours','budget_tokens':6000})
        self.assertEqual(set(pack['source_ids']),{'global','ours'})

    def test_registered_hub_directory_automatically_recalls_its_project_memory(self):
        (self.root/'projects/agent-memory').mkdir(parents=True)
        self.memory('hub-note','agent-memory','project')
        self.memory('foreign','other','project')
        pack=self.m.context_pack({'task':'memory overview','cwd':'/work/example/agent-memory'})
        self.assertEqual(pack['project'],'agent-memory')
        self.assertIn('hub-note',pack['source_ids'])
        self.assertNotIn('foreign',pack['source_ids'])

    def test_project_filter_before_limit_and_policy_denials(self):
        for i in range(30):
            self.memory('foreign'+str(i),'other','project')
            self.memory('denied'+str(i),'ours','project','secret')
        self.memory('allowed','ours','project')
        items=self.m.search_memories({'query':'sharedneedle','project':'ours','limit':1})['items']
        self.assertEqual([i['id'] for i in items],['allowed'])

    def test_pack_renders_provenance_staleness_and_atomic_budget(self):
        self.memory('old',verification_kind='user_report',applicability='仅适用于项目 A')
        pack=self.m.context_pack({'task':'memory','budget_tokens':1800})
        self.assertIn('verification: user_report',pack['content'])
        self.assertIn('[stale:',pack['content'])
        self.assertIn('仅适用于项目 A',pack['content'])
        for budget in (1,200,700,1800):
            pack=self.m.context_pack({'task':'memory','budget_tokens':budget})
            self.assertLessEqual(len(pack['content'].encode()),budget)
            for ident in pack['source_ids']:
                self.assertIn('`'+ident+'`',pack['content'])
            self.assertNotIn('[truncated]',pack['content'])

    def test_approval_does_not_refresh_verification_or_age(self):
        cli=load('cli_test',ROOT/'bin/agent-memory-cli')
        cli.ROOT=self.root
        cli.PROPOSALS_DIR=self.root/'inbox/proposals'
        cli.PROPOSALS_DIR.mkdir(parents=True)
        cli._mcp=lambda:self.m
        cli._print=lambda value:None
        for ident,validated in [('never',None),('observed','2020-01-01')]:
            meta=dict(id=ident,type='decision',status='proposed',sensitivity='public',
                      scope='global',created_at='2020-01-01',last_validated_at=validated)
            (cli.PROPOSALS_DIR/f'{ident}.md').write_text(self.m.markdown_with_frontmatter(meta,'memory sharedneedle'))
            cli.proposals_approve(argparse.Namespace(id=ident,target=None,by='test'))
            out,_=self.m.split_frontmatter((self.root/f'wiki/decisions/{ident}.md').read_text())
            self.assertEqual(out['last_validated_at'] or None,validated)
        item=self.m.get_memory({'id':'never'})['item']
        self.assertIn('stale_warning',item)
        self.assertFalse(item['stale_warning']['validated'])

if __name__=='__main__':
    unittest.main()
