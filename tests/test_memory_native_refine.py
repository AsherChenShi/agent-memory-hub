import json
import unittest
from unittest import mock

import test_memory_native_task as native_tests
import memory_dream as dream
import memory_inference
import memory_native_task as native


class NativeRefineTests(unittest.TestCase):
    memory = native_tests.NativeTaskTests.memory
    item = native_tests.NativeTaskTests.item

    def setUp(self):
        native_tests.NativeTaskTests.setUp(self)

    def read_snapshot(self, offer):
        cursor = 0
        chunks = []
        while cursor is not None:
            page = native.read_page(self.root, self.m, offer['run_id'], cursor=cursor,
                                    limit=3000, input_hash=offer['input_hash'])
            self.assertEqual(page['input_hash'], offer['input_hash'])
            chunks.append(page['data'])
            cursor = page['next_cursor']
        return json.loads(''.join(chunks))

    def files_in(self, directory):
        return {path.relative_to(self.root): path.read_bytes()
                for path in (self.root / directory).rglob('*') if path.is_file()}

    def mcp_call(self, name, inputs):
        return json.loads(self.m.call_tool(name, inputs)['content'][0]['text'])

    def test_mcp_refines_one_snapshot_and_requires_its_hash_for_the_draft(self):
        query = 'Chroma particle coordinate frame'
        self.memory('old', 'ours', 'project', title=query)
        self.memory('foreign', 'other', 'project', title=query)
        self.memory('private', 'ours', 'project', sensitivity='local-private', title=query)
        self.memory('hidden', 'ours', 'project', title=query, agent_visibility={'codex': False})
        # Make the private row locally readable. Only the remote sensitivity gate can exclude it.
        policy = self.m.load_policy()
        policy['agents']['codex'].update(max_sensitivity='local-private', sensitive_access='full')
        self.m.load_policy = lambda: policy
        self.assertEqual('allow', self.m.get_memory({'id': 'private'})['item']['access'])
        config = self.root / 'policies/inference.yaml'
        config.write_text(config.read_text().replace('max_input_bytes: 96000', 'max_input_bytes: 6500'))
        for number in range(16):
            self.memory(f'recent-{number:03}', 'ours', 'project', title='Unrelated reference',
                        updated_at='2025-01-01')
        wiki_before = self.files_in('wiki')

        self.assertIn('memory.dream_refine', {tool['name'] for tool in self.m.tool_schemas()})
        initial = self.mcp_call('memory.dream_next', {})
        before = self.read_snapshot(initial)
        self.assertNotIn('old', before['memories'])
        self.assertGreater(before['memories_omitted'], 0)
        first_file = dream.run_dir(self.root, initial['run_id']) / 'input.json'
        first_content = first_file.read_bytes()
        inputs = {'run_id': initial['run_id'], 'input_hash': initial['input_hash'], 'queries': [query]}
        refined = self.mcp_call('memory.dream_refine', inputs)
        self.assertEqual(initial['run_id'], refined['run_id'])
        self.assertNotEqual(initial['input_hash'], refined['input_hash'])
        self.assertEqual(1, refined['added'])
        self.assertFalse(refined['duplicate'])
        replay = self.mcp_call('memory.dream_refine', inputs)
        self.assertTrue(replay['duplicate'])
        self.assertEqual(refined['input_hash'], replay['input_hash'])
        self.assertEqual(refined['added'], replay['added'])

        with self.assertRaises(ValueError):
            native.read_page(self.root, self.m, initial['run_id'], input_hash=initial['input_hash'])
        with self.assertRaises(ValueError):
            native.refine(self.root, self.m, refined['run_id'], refined['input_hash'], ['Other lookup'])
        self.assertEqual(refined['input_hash'], native.next_job(self.root, self.m)['input_hash'])
        after = self.read_snapshot(refined)
        self.assertEqual(before['events'], after['events'])
        self.assertEqual(before['project'], after['project'])
        self.assertIn('old', after['memories'])
        self.assertTrue({'foreign', 'private', 'hidden'}.isdisjoint(after['memories']))
        self.assertLessEqual(len(json.dumps(after, ensure_ascii=False, indent=2).encode()), 6500)
        self.assertEqual(first_content, first_file.read_bytes())

        draft = {'changes': [self.item('supersede', ['old'])]}
        with self.assertRaises(ValueError):
            native.submit(self.root, self.m, initial['run_id'], initial['input_hash'], draft)
        result = native.submit(self.root, self.m, refined['run_id'], refined['input_hash'], draft)
        self.assertTrue(result['pending_review_only'])
        self.assertEqual(1, result['changes'])
        with self.assertRaises(ValueError):
            native.refine(self.root, self.m, initial['run_id'], initial['input_hash'], [query])
        self.assertEqual(wiki_before, self.files_in('wiki'))
        self.assertFalse(self.files_in('inbox/proposals'))

    def test_invalid_queries_stale_hash_and_revoked_policy_preserve_snapshot(self):
        initial = native.next_job(self.root, self.m)
        run, input_hash = initial['run_id'], initial['input_hash']
        before = self.files_in('reports/dreams')
        for queries in ([], ['  '], [True], ['two\nlines'], ['a' * 121], ['a'] * 5,
                        ['https://example.invalid/search?token=fixture']):
            with self.subTest(queries=queries), self.assertRaises(ValueError):
                native.refine(self.root, self.m, run, input_hash, queries)
        with self.assertRaises(ValueError):
            native.refine(self.root, self.m, run, '0' * 64, ['previous knowledge'])
        self.assertEqual(before, self.files_in('reports/dreams'))
        self.assertEqual(input_hash, native.read_page(self.root, self.m, run)['input_hash'])

        policy = self.m.load_policy()
        policy['agents']['codex']['cloud_processing'] = False
        self.m.load_policy = lambda: policy
        with self.assertRaises(PermissionError):
            native.refine(self.root, self.m, run, input_hash, ['previous knowledge'])
        self.assertEqual(before, self.files_in('reports/dreams'))
        self.assertFalse(self.files_in('wiki'))
        self.assertFalse(self.files_in('inbox/proposals'))

    def test_stays_on_old_snapshot_when_refinement_cannot_commit(self):
        initial = native.next_job(self.root, self.m)
        run, input_hash = initial['run_id'], initial['input_hash']
        before = self.read_snapshot(initial)
        self.memory('later', 'ours', 'project', title='Flash vector subtract')
        write = native.private_write

        def stop_at_commit(path, text):
            if path.name == 'status.json':
                raise OSError('simulated interrupted status write')
            write(path, text)

        with mock.patch.object(native, 'private_write', side_effect=stop_at_commit):
            with self.assertRaisesRegex(OSError, 'simulated interrupted status write'):
                native.refine(self.root, self.m, run, input_hash, ['Flash vector subtract'])
        self.assertEqual(before, self.read_snapshot(initial))
        refined = native.refine(self.root, self.m, run, input_hash, ['Flash vector subtract'])
        self.assertIn('later', self.read_snapshot(refined)['memories'])
        self.assertFalse(self.files_in('inbox/proposals'))

    def test_analyze_cannot_commit_a_plan_for_the_pre_refinement_snapshot(self):
        initial = native.next_job(self.root, self.m)
        run, input_hash = initial['run_id'], initial['input_hash']
        self.memory('later', 'ours', 'project', title='Flash vector subtract')

        def refine_while_inference_is_running(*args, **kwargs):
            native.refine(self.root, self.m, run, input_hash, ['Flash vector subtract'])
            return {'response': {'changes': []}}

        with mock.patch.object(memory_inference, 'infer', side_effect=refine_while_inference_is_running):
            with self.assertRaises(ValueError):
                dream.analyze(self.root, run, mcp=self.m)
        directory, status, snapshot = dream.read_run(self.root, run)
        self.assertEqual('prepared', status['state'])
        self.assertNotEqual(input_hash, status['input_hash'])
        self.assertIn('later', snapshot['memories'])
        self.assertFalse((directory / 'plan.json').exists())


if __name__ == '__main__':
    unittest.main()
