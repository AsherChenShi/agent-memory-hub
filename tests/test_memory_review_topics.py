"""Check that topic expansion enriches review without changing memory scope."""

from contextlib import closing
import sys
import unittest

import test_memory_foundation as foundation

sys.path.insert(0, str(foundation.ROOT / 'scripts'))
from memory_review import active_pool, rank_candidates
from memory_topics import topic_hints


class TopicHintsTests(unittest.TestCase):
    def test_related_chinese_and_english_phrases(self):
        examples = {
            'workflow.resume': ('断线后继续处理剩下的步骤', 'Resume using the last offset'),
            'write.idempotency': ('取到已入库的回执就跳过', 'Persist records with an idempotency key'),
            'schedule.start_time': ('凌晨拉起批处理', 'The job starts at 04:30'),
            'data.retention': ('只留新产生的四批', 'Keep the reports indefinitely'),
        }
        for expected, phrases in examples.items():
            for phrase in phrases:
                with self.subTest(phrase=phrase):
                    self.assertEqual({expected}, topic_hints(phrase))

    def test_isolated_words_and_different_actions_stay_out(self):
        phrases = (
            '中断后整批从头重跑',
            'Checkpoint is a model filename. Continue reviewing the slides.',
            '结果已提交并记录时间戳',
            '09:00 停止写入',
            '傍晚关闭连接',
            '保留原格式',
            '第六点开始讨论这一节',
            '第十二点开始讲工具协议',
        )
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.assertFalse(topic_hints(phrase))


class TopicReviewTests(unittest.TestCase):
    memory = foundation.FoundationTests.memory

    def setUp(self):
        foundation.FoundationTests.setUp(self)
        self.m.load_policy = lambda: {'agents': {'codex': {'max_sensitivity': 'local-private'}}}

    def test_topic_recovers_legacy_record_without_inferred_scope(self):
        self.memory('legacy', 'ours', 'project', title='取到已入库的回执就跳过')
        self.memory('foreign', 'other', 'project', title='保存时用幂等键防止重复')
        self.memory('private', 'ours', 'project', title='保存时用幂等键防止重复',
                    sensitivity='local-private')
        self.m.refresh_index()
        with closing(self.m.connect_db()) as conn:
            pool = list(active_pool(conn, self.m, 'ours', 'codex', ('public', 'project-public')))
            query = ['Persist records with an idempotency key']
            source = {'project': 'ours', 'review_scope': {'subject': 'write.idempotency',
                      'value': 'enabled', 'version_axis': 'app', 'version': '2'}}
            baseline = rank_candidates(conn, self.m, pool, query, source=source, expand=False)
            expanded = rank_candidates(conn, self.m, pool, query, source=source)
        self.assertEqual([], baseline)
        self.assertEqual(['legacy'], [candidate['id'] for candidate in expanded])
        candidate = expanded[0]
        self.assertEqual(['topic'], candidate['signals'])
        self.assertEqual(['write.idempotency'], candidate['topics'])
        self.assertEqual('related', candidate['relation'])
        self.assertEqual('unknown', candidate['scope_overlap'])
        self.assertEqual({'project': 'ours', 'scope': 'project'}, candidate['scope'])

    def test_explicit_exact_match_keeps_priority(self):
        self.memory('fallback', 'ours', 'project', title='从已保存进度继续执行')
        query = 'Resume using the last offset'
        self.memory('exact', 'ours', 'project', title=query)
        self.m.refresh_index()
        with closing(self.m.connect_db()) as conn:
            pool = list(active_pool(conn, self.m, 'ours', 'codex'))
            baseline = rank_candidates(conn, self.m, pool, [query], limit=1, expand=False)
            expanded = rank_candidates(conn, self.m, pool, [query], limit=2, expand=True)
        self.assertEqual('exact', baseline[0]['id'])
        self.assertEqual(['exact', 'fallback'], [candidate['id'] for candidate in expanded])
