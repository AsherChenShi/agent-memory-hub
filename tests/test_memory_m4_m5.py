from contextlib import closing
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_memory_foundation import ROOT, load

sys.path.insert(0, str(ROOT / 'scripts'))
import memory_startup as startup


class StalenessAndHealthTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.root = base / 'vault'
        self.home = base / 'client'
        self.home.mkdir()
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ('WORKBUDDY_CONFIG_DIR', 'CODEBUDDY_CONFIG_DIR')}
        for directory in ('policies', 'docs/startup', 'exports'):
            shutil.copytree(ROOT / directory, self.root / directory)
        for directory in ('wiki/nodes', 'inbox/proposals', 'profile', 'agents',
                          'projects/example-project', '.git/hooks', 'bin', 'scripts/hooks'):
            (self.root / directory).mkdir(parents=True)
        for filename in ('bin/agent-memory-cli', 'bin/agent-memory-mcp', 'scripts/hooks/pre-commit'):
            shutil.copy2(ROOT / filename, self.root / filename)
        for path in (ROOT / 'scripts').glob('*.py'):
            shutil.copy2(path, self.root / 'scripts' / path.name)
        hook = self.root / startup.ANTIGRAVITY_HOOK_SOURCE
        shutil.copy2(ROOT / startup.ANTIGRAVITY_HOOK_SOURCE, hook)
        self.mcp = load('mcp_m4_m5', self.root / 'bin/agent-memory-mcp')
        self.today = dt.date.today().isoformat()

    def run_cli(self, *args):
        result = subprocess.run(
            [sys.executable, '-B', str(self.root / 'bin/agent-memory-cli'), *args],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def memory(self, ident, *, directory='wiki/nodes', **changes):
        metadata = dict(id=ident, title='rankneedle', status='active', scope='global',
                        type='knowledge_node', sensitivity='public', authority_level='inferred',
                        updated_at='2020-01-01')
        metadata.update(changes)
        file = self.root / directory / f'{ident}.md'
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(self.mcp.markdown_with_frontmatter(metadata, 'rankneedle evidence.'), encoding='utf-8')
        return file

    def search(self, **args):
        return {item['id']: item for item in self.mcp.search_memories(
            {'query': 'rankneedle', 'explain': True, **args})['items']}

    def test_policy_votes_and_index_backfill_reach_search_pack_and_cli(self):
        threshold = self.mcp.staleness_threshold
        project = {'scope': 'project', 'project': 'example-project'}
        self.assertEqual(90, threshold('project_rule', 'user_confirmed'))
        self.assertEqual(60, threshold('project_rule', 'user_confirmed', **project))
        self.assertEqual(365, threshold('decision', 'accepted_decision', **project))
        self.assertEqual(14, threshold('project_rule', 'user_confirmed', **project,
                                       tags=['tool-version', 'model-pricing']))
        self.assertEqual(30, threshold('project_rule', 'inferred', **project))
        self.assertEqual(90, threshold('project_rule', 'user_confirmed', scope='global', project='example-project'))
        self.assertIsNone(threshold('decision', 'accepted_decision'))
        self.memory('with-tag', authority_level='user_confirmed', type='project_rule',
                    tags=['model-pricing'], **project)
        self.mcp.refresh_index()
        with closing(self.mcp.connect_db()) as conn, conn:
            conn.execute('PRAGMA user_version = 4')
            conn.execute("UPDATE memories SET evidence_meta = '{}' WHERE id = 'with-tag'")
        item = self.search(project='example-project')['with-tag']
        self.assertEqual(14, item['stale_warning']['threshold_days'])
        pack = self.mcp.context_pack({'task': 'rankneedle', 'project': 'example-project', 'record_log': False})
        self.assertIn('with-tag', pack['source_ids'])
        self.assertIn(f"[stale: {item['stale_warning']['days_since']} days", pack['content'])
        report = self.run_cli('hygiene', 'stale', '--json')
        self.assertEqual({'status_filter', 'scanned', 'stale_count', 'items'}, report.keys())
        self.assertEqual(14, next(item for item in report['items'] if item['id'] == 'with-tag')['threshold_days'])

    def test_lint_reports_unknown_project_overrides_without_making_them_effective(self):
        policy = self.root / 'policies/staleness-thresholds.yaml'
        policy.write_text(policy.read_text().replace('project: example-project', 'project: missing-project'))
        self.assertEqual(90, self.mcp.staleness_threshold(
            'project_rule', 'user_confirmed', scope='project', project='missing-project'))
        process = subprocess.run([sys.executable, '-B', str(self.root / 'bin/agent-memory-mcp'), 'lint-policies'],
                                 cwd=self.root, env=self.env, capture_output=True, text=True, check=True, timeout=15)
        report = json.loads(process.stdout)
        self.assertTrue(report['ok'])
        self.assertIn('missing-project', report['warnings'][0])

    def test_old_rules_keep_rank_but_expired_and_flagged_rules_yield(self):
        self.memory('a-rule', type='project_rule')
        self.memory('b-preference', type='preference')
        self.memory('c-hard-authority', authority_level='hard_rule')
        self.memory('d-project-authority', authority_level='project_rule')
        self.memory('e-expired', type='project_rule', valid_until='2021-01-01')
        self.memory('f-broken', type='project_rule', anchors=['missing-module.py'])
        self.memory('z-fresh', updated_at=self.today)
        items = self.search(cwd=str(self.root))
        self.assertEqual(['a-rule', 'b-preference', 'c-hard-authority', 'd-project-authority',
                          'z-fresh', 'f-broken'], list(items))
        self.assertIn('anchor_missing', items['f-broken']['explanation']['warnings'])
        for ident in list(items)[:4]:
            self.assertFalse(items[ident]['explanation']['demoted'])

    def test_factual_rank_recovers_with_feedback_validation_and_approval(self):
        self.memory('a-old')
        self.memory('b-validated', last_validated_at=self.today)
        self.memory('c-approved', approved_at=self.today)
        self.memory('d-updated', created_at='2020-01-01', updated_at=self.today)
        self.memory('z-fresh', updated_at=self.today, authority_level='external_source')
        items = self.search()
        self.assertEqual(['b-validated', 'c-approved', 'd-updated', 'z-fresh', 'a-old'], list(items))
        self.assertIn('staleness_demoted', items['a-old']['explanation']['warnings'])
        self.assertNotIn('staleness_demoted', items['c-approved']['explanation']['warnings'])
        log = self.root / 'logs/memory-feedback.ndjson'
        log.parent.mkdir(exist_ok=True)
        log.write_text(json.dumps({'memory_id': 'a-old', 'signal': 'helpful', 'updated_at': '2020-01-01'}) + '\n')
        self.assertEqual('a-old', next(iter(self.search())))
        log.write_text(''.join(json.dumps(dict(memory_id='a-old', signal=signal, updated_at=stamp)) + '\n'
                               for signal, stamp in [('helpful', self.today), ('misleading', self.today)]))
        self.assertEqual('a-old', next(iter(self.search())))
        with log.open('a') as handle:
            handle.write(json.dumps(dict(memory_id='a-old', signal='misleading', updated_at=self.today)) + '\n')
        items = self.search()
        self.assertEqual('a-old', list(items)[-1])
        self.assertIn('feedback_demoted', items['a-old']['explanation']['warnings'])

    def test_startup_and_doctor_report_nonblocking_client_and_export_watermarks(self):
        source = self.root / startup.PROFILES['gemini']['source']
        with source.open('a', encoding='utf-8') as handle:
            handle.write('x\n' * 201)
        self.assertTrue(self.run_cli('init', '--yes', '--no-obsidian', '--agents',
                                     'codex,claude,gemini,antigravity', '--home', str(self.home), '--json')['ok'])
        claude = startup.default_target('claude', self.home)
        with claude.open('ab') as handle:
            handle.write(('\n' + '界' * 6500).encode('utf-8'))
        codex = startup.default_target('codex', self.home)
        with codex.open('ab') as handle:
            handle.write(b'\n' * (181 - codex.read_bytes().count(b'\n')))
        bundle = startup.plugin_directory(self.home)
        rules = bundle / 'rules/AGENTS.md'
        with rules.open('ab') as handle:
            handle.write(b'\n' * 201)
        plugin = self.run_cli('startup', 'plugin-check', '--plugin-dir', str(bundle))
        self.assertTrue(plugin['ok'])
        self.assertEqual('high', plugin['truncation_warnings'][0]['level'])
        check = self.run_cli('startup', 'check', '--agent', 'claude', '--home', str(self.home))
        self.assertTrue(check['ok'])
        self.assertEqual('warning', check['truncation_warnings'][0]['level'])
        report = self.run_cli('doctor', '--home', str(self.home), '--json')
        self.assertTrue(report['ok'])
        warnings = {Path(file['path']): file for file in report['truncation_warnings']}
        self.assertEqual('warning', warnings[claude]['level'])
        self.assertEqual(claude.stat().st_size, warnings[claude]['bytes'])
        self.assertEqual(181, warnings[codex]['lines'])
        self.assertEqual('high', warnings[rules]['level'])
        self.assertEqual('high', warnings[self.root / startup.PROFILES['gemini']['export']]['level'])
        link = self.root / 'exports/codex/linked.md'
        link.symlink_to(claude)
        self.assertIsNone(startup.startup_file_size(link))

    def test_watermark_boundaries_count_physical_lines_and_utf8_bytes(self):
        path = self.root / 'exports/codex/AGENTS.md'
        for content, lines, level in (
            (b'x\r\n' * 179 + b'x', 180, None),
            (b'x\r\n' * 200, 200, 'warning'),
            (b'x\r\n' * 200 + b'x', 201, 'high'),
            (b'x' * 18432, 1, None),
            (b'x' * 18433, 1, 'warning'),
            (b'x' * 25000, 1, 'warning'),
            (b'x' * 25001, 1, 'high'),
        ):
            with self.subTest(lines=lines, size=len(content)):
                path.write_bytes(content)
                result = startup.startup_file_size(path)
                self.assertEqual((lines, len(content), level), (result['lines'], result['bytes'], result['level']))

    def test_metrics_deduplicate_lifecycle_and_recall_entries_without_writing(self):
        self.memory('active')
        self.memory('recalled', status='recalled', recalled_at=self.today)
        cutoff = dt.date.today() - dt.timedelta(days=29)
        self.memory('old', status='superseded', superseded_at=(cutoff - dt.timedelta(days=1)).isoformat())
        self.memory('rejected', directory='inbox/rejected', status='rejected', rejected_at=cutoff.isoformat())
        logs = self.root / 'logs'
        logs.mkdir()
        records = [
            ('recalled', 'recalled'), ('rejected', 'rejected'), ('deleted', 'rejected'), ('active', 'recalled'),
        ]
        (logs / 'tombstones.jsonl').write_text(''.join(
            json.dumps(dict(tombstone_id=f'{action}:{ident}', memory_id=ident, action=action,
                            created_at=self.today)) + '\n' for ident, action in records))
        feedback = [('active', 'helpful'), ('active', 'misleading'), ('recalled', 'misleading'),
                    ('recalled', 'misleading'), ('old', 'helpful')]
        (logs / 'memory-feedback.ndjson').write_text(''.join(
            json.dumps(dict(memory_id=ident, signal=signal, updated_at=self.today)) + '\n'
            for ident, signal in feedback))
        packs = [('one', ['active', 'active', 'recalled']), ('one', ['ignored']), ('two', ['active', 'old'])]
        (logs / 'packs.ndjson').write_text(''.join(
            json.dumps(dict(pack_id=pack_id, source_ids=ids)) + '\n' for pack_id, ids in packs))
        export = self.root / 'exports/codex/long.md'
        export.write_bytes(b'x' * 25001)

        before = {path: path.stat().st_mtime_ns for path in self.root.rglob('*')}
        report = self.run_cli('hygiene', 'metrics', '--home', str(self.home), '--json')
        self.assertEqual(before, {path: path.stat().st_mtime_ns for path in self.root.rglob('*')})
        self.assertEqual((2, 4), (report['recall_events'], report['total_recalled_entries']))
        self.assertAlmostEqual(3 / 5, report['misleading_recall_rate'])
        self.assertAlmostEqual(3 / 4, report['misleading_per_recall'])
        self.assertEqual(['recalled', 'active'], [row['id'] for row in report['top_misleading']])
        self.assertEqual({'active': 1, 'recalled': 1, 'superseded': 1, 'rejected': 2}, report['lifecycle_counts'])
        self.assertEqual(4, report['tombstones'])
        self.assertAlmostEqual(4 / 5, report['churn_rate'])
        self.assertEqual(3, report['churn_count_30d'])
        self.assertAlmostEqual(3 / 5, report['churn_rate_30d'])
        warning, = report['startup_sizes']['truncation_warnings']
        self.assertEqual(str(export), warning['path'])
        self.assertEqual(25001 / 25000, warning['byte_utilization'])
        combined = self.run_cli('hygiene', 'stale', '--with-metrics', '--home', str(self.home), '--json')
        self.assertEqual(report, combined['metrics'])

    def test_empty_metrics_have_zero_rates_without_creating_an_index(self):
        report = self.run_cli('hygiene', 'metrics', '--home', str(self.home), '--json')
        for rate in ('misleading_recall_rate', 'misleading_per_recall', 'churn_rate', 'churn_rate_30d'):
            self.assertEqual(0, report[rate])
        self.assertEqual([], report['top_misleading'])
        self.assertFalse((self.root / 'indexes').exists())
