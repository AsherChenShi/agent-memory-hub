import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

from test_memory_foundation import ROOT, load
sys.path.insert(0, str(ROOT / 'scripts'))
import memory_dream
import memory_episodes
import memory_feedback
import memory_obsidian
import memory_startup
from memory_trajectories import trace_cases


class SemanticProcedureTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.mcp = load('coala_semantic_mcp', ROOT / 'bin/agent-memory-mcp')
        self.mcp.ROOT = self.root
        self.mcp.DB_PATH = self.root / 'indexes/memory.sqlite'
        (self.root / 'policies').mkdir()
        shutil.copyfile(ROOT / 'policies/agent-permissions.yaml', self.root / 'policies/agent-permissions.yaml')

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def note(self, ident, **values):
        metadata = dict(id=ident, title=f'{ident} procedure', type='runbook', status='active',
                        project='demo', scope='project', sensitivity='project-public')
        metadata.update(values)
        return self.write(f'wiki/runbooks/{ident}.md', self.mcp.markdown_with_frontmatter(metadata, '# Procedure body'))

    def test_blocks_and_inline_entities_index_and_build_with_provenance(self):
        self.write('wiki/runbooks/typed.md', '''---
id: typed
title: MCP uses scripts/memory_dream.py
type: runbook
status: active
project: demo
sensitivity: project-public
entities:
  - id: fts
    name: SQLite FTS5
    type: tool
relations:
  - type: depends_on
    to: fts
    evidence_refs: [wiki/runbooks/typed.md]
  - type: mitigates
    to: peer
---
[[wiki/runbooks/peer]]
''')
        self.note('peer', title='MCP diagnostics', trigger='Fixture fails')
        self.note('secret', sensitivity='secret', title='Unlisted secret semantic entity')
        notes = memory_obsidian.vault_notes(self.root, self.mcp)
        graph = memory_obsidian.build_knowledge_graph(self.root, self.mcp, notes,
                                                      memory_obsidian.lineage_data(self.mcp, notes), [])
        entities = [node for node in graph['nodes'] if node['layer'] == 'entity']
        self.assertEqual(sum(node['title'] == 'MCP' for node in entities), 1)
        self.assertTrue({'SQLite FTS5', 'demo', 'scripts/memory_dream.py'} <= {node['title'] for node in entities})
        self.assertNotIn('secret', {node['id'] for node in graph['nodes']})
        edges = {edge.get('relation_type'): edge for edge in graph['edges'] if edge['from'].endswith('/typed.md')}
        self.assertEqual(edges['depends_on']['evidence_refs'], ['wiki/runbooks/typed.md'])
        self.assertEqual(edges['mitigates']['to'], 'wiki/runbooks/peer.md')
        self.mcp.refresh_index()
        item = self.mcp.get_memory({'id_or_path': 'typed', 'agent': 'codex', 'record_log': False})['item']
        self.assertEqual(item['entities'][0]['id'], 'fts')
        self.assertIn('depends_on', {row['relation_type'] for row in item['relations']})

    def test_procedure_proposal_and_dream_validation_round_trip(self):
        values = {'trigger': 'Check reports an error', 'steps': ['Read the first result', 'Verify the retry'],
                  'script_entry': 'scripts/synthetic-check.py', 'verify_cmd': 'python3 scripts/synthetic-check.py'}
        result = self.mcp.propose_write({'type': 'runbook', 'title': 'Verify the fixture',
                                         'body': 'Fixture troubleshooting.', 'agent': 'codex', **values,
                                         'entities': [{'name': 'MCP', 'type': 'protocol'}]})
        path = self.root / result['path']
        metadata, _ = self.mcp.split_frontmatter(path.read_text())
        self.assertEqual({key: metadata[key] for key in values}, values)
        self.assertEqual(metadata['entities'][0]['type'], 'protocol')
        self.assertEqual(list(self.root.glob('wiki/**/*.md')), [])
        sample = {'events': [{'session_id': 'demo', 'event_id': 'one', 'kind': 'tool_result', 'content': 'failure'}],
                  'memories': {}, 'project': 'demo'}
        change = {'operation': 'create', 'target_ids': [], 'type': 'runbook', 'title': 'Fixture checks',
                  'claim': 'Observed tool results', 'reason': 'Reusable evidence', 'applicability': 'Fixture project',
                  'verification_kind': 'tool_observed', 'evidence_refs': ['demo:one'], **values}
        self.assertEqual(memory_dream.validate(sample, {'changes': [change]})['changes'], [change])
        with self.assertRaises(ValueError):
            memory_dream.validate(sample, {'changes': [change | {'steps': 'not a list'}]})
        with self.assertRaises(ValueError):
            self.mcp.propose_write({'type': 'decision', 'title': 'Wrong card type', 'body': 'Fixture', **values})

    def test_candidates_use_evidence_and_export_never_changes_a_memory(self):
        expected = {'trigger': 'Fixture fails', 'steps': ['Read the observed output', 'Repeat the check'],
                    'script_entry': 'scripts/fixture-check.py', 'verify_cmd': 'python3 scripts/fixture-check.py'}
        canonical = self.note('promotable', title='Fixture troubleshooting', **expected)
        self.note('needs-review', script_entry='scripts/fixture-probe.py')
        original = canonical.read_bytes()
        for index in range(3):
            memory_feedback.log_recall(self.root, {}, 'codex', 'demo', ['promotable', 'needs-review'],
                                       'context_pack', recall_id=f'synthetic-recall-{index}')
        for ident in ('promotable', 'needs-review'):
            memory_feedback.record(self.root, [memory_feedback.event(ident, 'helpful', 'human', 'explicit'),
                                               memory_feedback.event(ident, 'helpful', 'human', 'explicit')])
        when = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
        common = {'timestamp': when, 'session_id': 'synthetic-run', 'agent': 'codex'}
        rows = []
        for index, (command, exit_code) in enumerate([
            ('python3 scripts/fixture-check.py', 1), ('python3 scripts/fixture-check.py', 0),
            ('python3 scripts/fixture-probe.py', 3),
        ]):
            rows.extend([common | {'event_id': f'call-{index}', 'kind': 'tool_call', 'tool_call_id': f'call-{index}',
                                   'tool_name': 'exec', 'content': json.dumps({'cmd': command})},
                         common | {'event_id': f'result-{index}', 'kind': 'tool_result', 'tool_call_id': f'call-{index}',
                                   'content': f'fixture exited {exit_code}', 'exit_code': exit_code}])
        source = self.write('input.jsonl', memory_episodes.serialize_jsonl(rows))
        memory_episodes.import_episode(self.root, source, 'demo', 'project-public')
        result = memory_feedback.skill_candidates(self.root, self.mcp)
        promoted, = result['promotion_candidates']
        revision, = result['revision_candidates']
        self.assertEqual(promoted['id'], 'promotable')
        self.assertEqual(promoted['successful_sessions'], 1)
        self.assertEqual(revision['failure_refs'], ['synthetic-run:result-2'])
        exported = memory_startup.export_skill(self.root, self.mcp, 'promotable')
        artifact = Path(exported['path']).read_text()
        self.assertTrue(exported['structured'])
        self.assertIn('## Trigger\n\nFixture fails', artifact)
        self.assertIn('1. Read the observed output', artifact)
        self.assertIn('## Verification', artifact)
        self.assertIn(expected['verify_cmd'], artifact)
        self.assertTrue(memory_startup.export_skill(self.root, self.mcp, 'promotable')['duplicate'])
        with self.assertRaises(ValueError):
            memory_startup.export_skill(self.root, self.mcp, 'promotable', out=self.root / 'wiki')
        self.assertEqual(canonical.read_bytes(), original)
        self.assertEqual(list(self.root.glob('inbox/proposals/*.md')), [])

    def test_retry_with_different_flags_requires_the_same_verification_entry(self):
        events = []
        common = {"session_id": "sample"}
        for i, (cmd, code) in enumerate([
            ("python3 scripts/check.py --verbose", 1),
            ("pwd", 0),
            ("python3 scripts/other.py", 0),
            ("python3 scripts/check.py --quiet", 0),
        ]):
            events.extend([common | {"event_id": f"call-{i}", "kind": "tool_call", "tool_name": "exec",
                                     "tool_call_id": str(i), "content": json.dumps({"cmd": cmd})},
                           common | {"event_id": f"result-{i}", "kind": "tool_result", "content": "fixture",
                                     "tool_call_id": str(i), "exit_code": code}])
        self.assertEqual(trace_cases(events[:-2])["recoveries"], [])
        result, = trace_cases(events)["recoveries"]
        self.assertEqual(result["match"], "verification_entry")
        self.assertEqual(result["evidence_refs"][-1], "sample:result-3")
