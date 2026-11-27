import argparse
import sys
import unittest
from unittest import mock

import test_memory_dream as dream_tests
import test_memory_foundation as foundation

sys.path.insert(0, str(foundation.ROOT / 'scripts'))
import evaluate_memory_review
import memory_dream
from memory_review import describe_scope, relationship, scope_relation, validate_scope
import memory_native_task


class ScopeTests(unittest.TestCase):
    def make_scope(self, version=None, project='sample', axis='app', value='18'):
        raw = dict(project=project, scope='project' if project else 'global',
                   review_scope=dict(subject='node.runtime', value=value, version_axis=axis, version=version))
        return describe_scope(raw)

    def test_exact_and_half_open_boundaries(self):
        for left, right, expected in (
            ('[1.0,2.0)', '2', 'disjoint'),
            ('[1.0,2.0)', '1.0.0', 'overlap'),
            ('[,2.0)', '[2.0,)', 'disjoint'),
            ('[1.0,2.0)', '[1.5,3.0)', 'overlap'),
            ('[2.0,)', '*', 'overlap'),
            ('2.0', '2.0.0', 'overlap'),
        ):
            with self.subTest(left=left, right=right):
                self.assertEqual(expected, scope_relation(self.make_scope(left), self.make_scope(right)))
                self.assertEqual(expected, scope_relation(self.make_scope(right), self.make_scope(left)))

    def test_project_scope_and_unknown_versions(self):
        base = self.make_scope('2.0')
        self.assertEqual('disjoint', scope_relation(base, self.make_scope('2.0', project='other')))
        self.assertEqual('overlap', scope_relation(base, self.make_scope('*', project='')))
        self.assertEqual('unknown', scope_relation(base, self.make_scope('*', axis='other')))
        self.assertEqual('unknown', scope_relation(base, self.make_scope()))
        legacy = describe_scope({'project': 'sample', 'applicability': '2.0 and newer'})
        self.assertEqual('unknown', scope_relation(base, legacy))
        self.assertEqual(('needs_review', 'unknown'), relationship(base, self.make_scope(), True))

    def test_labels_require_both_subject_and_applicability(self):
        base = self.make_scope('2.0')
        self.assertEqual(('possible_conflict', 'overlap'), relationship(base, self.make_scope('2', value='22'), True))
        self.assertEqual(('same_value', 'overlap'), relationship(base, self.make_scope('2'), True))
        self.assertEqual(('related', 'overlap'), relationship(base, self.make_scope('2', value='22'), False))
        self.assertEqual(('different_scope', 'disjoint'), relationship(base, self.make_scope('3'), True))

    def test_ambiguous_versions_leave_no_machine_comparable_scope(self):
        for expression in ('2.*', '(1,2]', '2.0-rc1', '[2,1)', '[1,1)', '[,)'):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                validate_scope({'subject': 'node.runtime', 'version_axis': 'app', 'version': expression})
        self.assertEqual({}, validate_scope(None))
        with self.assertRaises(ValueError):
            validate_scope({'subject': 'node.runtime', 'version': '2'})
        with self.assertRaises(ValueError):
            validate_scope({'subject': 'node.runtime', 'project': 'other'})


class ReviewFlowTests(unittest.TestCase):
    memory = foundation.FoundationTests.memory
    item = dream_tests.DreamTests.item

    def setUp(self):
        dream_tests.DreamTests.setUp(self)
        (self.root / 'policies/inference.yaml').write_text((foundation.ROOT / 'policies/inference.yaml').read_text())
        policy = {'agents': {'codex': {'max_sensitivity': 'local-private', 'sensitive_access': 'full',
                                        'cloud_processing': True, 'allowed_scopes': ['global', 'project']}}}
        self.m.load_policy = lambda: policy

    def review_scope(self, version, value):
        return dict(subject='test.runner', value=value, version_axis='app', version=version)

    def test_proposal_review_shares_scoped_candidates_without_intercepting_approval(self):
        old = self.memory('current', 'ours', 'project', title='Use pytest',
                          review_scope=self.review_scope('[1.0,2.0)', 'pytest'))
        self.memory('next-version', 'ours', 'project', title='Use pytest later',
                    review_scope=self.review_scope('[2.0,3.0)', 'pytest'))
        self.memory('foreign', 'other', 'project', title='Current test command')
        self.memory('restricted', 'ours', 'project', title='Current test command',
                    agent_visibility={'codex': False})
        before = {path.name: path.read_bytes() for path in old.parent.glob('*.md')}
        proposal = self.m.propose_write(dict(title='Current test command', project='ours',
            type='procedural', body='Use unittest', review_scope=self.review_scope('1.1', 'unittest')))
        outputs = []
        self.cli._print = outputs.append
        self.cli.proposals_list(argparse.Namespace(project='ours', type=None, no_similar=False))
        row = outputs[-1]['proposals'][0]
        self.assertEqual('1.1', row['review_scope']['version'])
        self.assertEqual({'current': 'possible_conflict', 'next-version': 'different_scope'},
                         {candidate['id']: candidate['relation'] for candidate in row['review_candidates']})
        self.assertEqual(before, {path.name: path.read_bytes() for path in old.parent.glob('*.md')})
        self.cli.proposals_approve(argparse.Namespace(id=proposal['proposal_id'], target=None, by='test-reviewer'))
        self.assertEqual('active', self.m.get_memory({'id': 'current'})['item']['status'])
        self.assertEqual('active', self.m.get_memory({'id': proposal['proposal_id']})['item']['status'])

    def test_dream_ranks_old_matching_memory_ahead_of_100_unrelated_items(self):
        for number in range(105):
            self.memory(f'new-{number:03}', 'ours', 'project', title='Unrelated schedule entry',
                        updated_at='2025-01-01')
        self.memory('older', 'ours', 'project', title='Use pytest for automated tests')
        self.memory('remote-private', 'ours', 'project', title='Use pytest for automated tests',
                    sensitivity='local-private')
        self.memory('foreign', 'other', 'project', title='Use pytest for automated tests')
        job = memory_native_task.next_job(self.root, self.m)
        _, _, snapshot = memory_dream.read_run(self.root, job['run_id'])
        self.assertIn('older', snapshot['memories'])
        self.assertIn('review_signals', snapshot['memories']['older'])
        self.assertNotIn('remote-private', snapshot['memories'])
        self.assertNotIn('foreign', snapshot['memories'])
        self.assertGreater(snapshot['memories_omitted'], 0)
        self.assertLessEqual(len(snapshot['memories']), 100)

    def test_native_scope_is_draft_only_and_roundtrips_after_review(self):
        self.memory('current', 'ours', 'project', review_scope=self.review_scope('1.1', 'pytest'))
        job = memory_native_task.next_job(self.root, self.m)
        change = dict(self.item('supersede', ['current']), review_scope=self.review_scope('1.1.0', 'unittest'))
        outcome = memory_native_task.submit(self.root, self.m, job['run_id'], job['input_hash'], {'changes': [change]})
        self.assertTrue(outcome['pending_review_only'])
        self.assertFalse(list(self.root.glob('inbox/proposals/*.md')))
        self.assertEqual('active', self.m.get_memory({'id': 'current'})['item']['status'])
        self.assertEqual(change['review_scope'], memory_dream.show(self.root, job['run_id'])['changes'][0]['review_scope'])
        with self.assertRaises(PermissionError):
            memory_dream.propose(self.root, self.m, job['run_id'], [1])
        proposed = memory_dream.propose(self.root, self.m, job['run_id'], [1], confirmed=True)
        stored = self.m.get_memory({'id': proposed['proposals']['1']})['item']
        self.assertEqual('proposed', stored['status'])
        self.assertEqual(change['review_scope'], stored['review_scope'])
        self.assertEqual('active', self.m.get_memory({'id': 'current'})['item']['status'])

    def test_snapshot_refuses_a_memory_reclassified_during_preparation(self):
        candidate = self.memory('changes-project', 'ours', 'project', title='Use pytest')
        rank = memory_dream.rank_candidates

        def move_after_ranking(*args, **kwargs):
            reviewed = rank(*args, **kwargs)
            candidate.write_text(candidate.read_text().replace('project: "ours"', 'project: "other"'))
            return reviewed

        with mock.patch.object(memory_dream, 'rank_candidates', side_effect=move_after_ranking):
            with self.assertRaisesRegex(ValueError, 'changed while preparing'):
                memory_dream.prepare(self.root, self.m, 'ours')
        self.assertFalse(list(self.root.glob('reports/dreams/*/input.json')))


class RecallBenchmarkTests(unittest.TestCase):
    def test_labelled_corpus_and_candidate_budget(self):
        rows = evaluate_memory_review.evaluate()
        self.assertEqual(60, len(rows))
        positives = [row for row in rows if row['group'] in ('duplicate', 'conflict')]
        self.assertEqual(40, len(positives))
        self.assertGreaterEqual(sum(row['review_at_10'] for row in positives), 36)
        self.assertGreater(sum(row['text_only_at_10'] for row in positives),
                           sum(row['scoped_fts_at_10'] for row in positives))
        for row in rows:
            with self.subTest(id=row['id']):
                if row['group'] == 'different_project':
                    self.assertFalse(row['review_at_10'])
                elif row['group'] == 'different_version':
                    self.assertEqual('different_scope', row['relation'])
                elif row['group'] == 'complementary':
                    self.assertNotEqual('possible_conflict', row['relation'])
