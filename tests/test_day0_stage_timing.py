"""CPU fixtures for stage accounting, failed attempts and evidence binding."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('day0_stage_timing', Path(__file__).resolve().parents[1] / 'tools/day0_stage_timing.py')
timing = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(timing)


class Day0StageTimingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'proof.json').write_text('{"fixture":"CPU only"}')

    def event(self, action, stage, second, **kwargs):
        minute, second = divmod(second, 60)
        return timing.record(self.root, action, stage,
            at=f'2026-12-01T08:{minute:02}:{second:02}+00:00', proof=Path('proof.json'), **kwargs)

    def row(self, stage):
        return next(row for row in timing.summarize(self.root)['rows'] if row['stage'] == stage)

    def test_download_to_ready_includes_wait_and_failed_deployment(self):
        self.event('start', 'model-download', 0)
        self.event('finish', 'model-download', 91)
        self.event('start', 'deployment', 120)
        self.event('finish', 'deployment', 180, status='failed')
        self.event('start', 'deployment', 210, attempt=2)
        self.event('finish', 'deployment', 301, attempt=2)
        self.assertEqual(self.row('model-download')['duration_minutes'], 2)
        span = self.row('download-to-ready')
        self.assertEqual(span['duration_seconds'], 210)
        self.assertEqual(span['duration_minutes'], 4)
        rows = timing.summarize(self.root)['rows']
        self.assertEqual([r['status'] for r in rows if r['stage'] == 'deployment'], ['failed', 'completed'])

    def test_reused_download_and_missing_stages_have_no_fabricated_zero(self):
        self.event('reuse', 'model-download', 0)
        self.event('start', 'deployment', 10)
        self.event('finish', 'deployment', 20)
        self.assertIsNone(self.row('model-download')['duration_minutes'])
        self.assertIsNone(self.row('download-to-ready')['duration_minutes'])
        self.assertIsNone(self.row('api')['duration_minutes'])
        self.assertEqual(self.row('deployment')['duration_minutes'], '<1')

    def test_open_stage_stays_open_and_does_not_imply_readiness(self):
        self.event('start', 'deployment', 0)
        self.assertEqual(self.row('deployment')['status'], 'running')
        self.assertIsNone(self.row('deployment')['finished_at'])
        self.assertEqual(self.row('download-to-ready')['status'], 'unrecorded')

    def test_invalid_order_and_duplicate_start_do_not_mutate_journal(self):
        self.event('start', 'api', 30)
        journal = self.root / 'timing/day0-stage-events.jsonl'
        before = journal.read_bytes()
        for action, second in [('finish', 29), ('start', 31)]:
            with self.assertRaises(ValueError):
                self.event(action, 'api', second)
            self.assertEqual(journal.read_bytes(), before)

    def test_evidence_tampering_is_not_silently_accepted(self):
        self.event('start', 'api', 0)
        self.event('finish', 'api', 60)
        (self.root / 'proof.json').write_text('changed')
        with self.assertRaisesRegex(ValueError, '证据已改变'):
            timing.summarize(self.root)

    def test_end_requires_evidence_and_timestamps_require_timezone(self):
        timing.record(self.root, 'start', 'api')
        with self.assertRaises(ValueError):
            timing.record(self.root, 'finish', 'api')
        with self.assertRaises(ValueError):
            timing.timestamp('2026-12-01T08:00:00')
        with self.assertRaises(ValueError):
            timing.record(self.root, 'finish', 'api', proof=Path('../outside.json'))

    def test_parallel_stages_report_individual_wall_time(self):
        for stage in ('api', 'image-admission'):
            self.event('start', stage, 0)
            self.event('finish', stage, 120)
        summary = timing.summarize(self.root)
        self.assertEqual(self.row('api')['duration_minutes'], 2)
        self.assertEqual(self.row('image-admission')['duration_minutes'], 2)
        self.assertNotIn('total_minutes', summary)

    def test_cli_updates_only_the_timing_section(self):
        self.event('start', 'api', 0)
        self.event('finish', 'api', 120)
        folder = self.root / 'report_by_zh'; folder.mkdir()
        md = folder / 'day0-test-report.md'
        md.write_text('# Report\n\n## 0. 上线结论\nkeep\n\n### 1.4 主要阶段耗时\nold\n\n## 2. 核心结论\nkeep2\n')
        with patch('sys.argv', ['timing', 'report', '--task-root', str(self.root), '--report-md', str(md)]), contextlib.redirect_stdout(io.StringIO()):
            timing.main()
        self.assertIn('## 0. 上线结论\nkeep', md.read_text())
        self.assertIn('## 2. 核心结论\nkeep2', md.read_text())
        self.assertIn('API与真实Claude客户端验收／1', md.read_text())
        result = json.loads((self.root / 'timing/day0-stage-summary.json').read_text())
        self.assertEqual(result['workflow'], 'day0')
