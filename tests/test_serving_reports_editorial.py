"""报告解释正文的CPU反例；不部署模型、不以作者说明替代原始证据。"""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_serving_reports as fixtures

reporter = fixtures.reporter


class EditorialReportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PortableReportTests('test_reference_columns_and_units_must_match_exactly')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        _, _, _, self.report = self.fixture.make_run()
        self.analysis = self.root / 'analysis.md'
        self.notes = self.root / 'deployment.md'

    def collect(self):
        return reporter.collect(self.root, self.report)

    def generate(self, data):
        return reporter.generate(self.fixture.config(self.report), [data], set(data['events']), ['fixture'])

    def test_analysis_and_recommendations_enter_correct_sections(self):
        self.analysis.write_text('阶段瓶颈解释。\n\n第二段保留首组范围。\n')
        self.notes.write_text('部署建议仍待重复验证。\n')
        self.report.update(analysis_file='analysis.md', deployment_notes_file='deployment.md')
        data = self.collect()
        doc, _ = reporter.build(self.report, data, set(data['events']), reporter.EXPECTED_HEADERS)
        md, html = doc.render()
        self.assertLess(md.index('6. 瓶颈分析'), md.index('阶段瓶颈解释'))
        self.assertLess(md.index('阶段瓶颈解释'), md.index('7. 业务部署落地建议'))
        self.assertLess(md.index('7. 业务部署落地建议'), md.index('部署建议仍待重复验证'))
        self.assertIn('第二段保留首组范围。', html)
        self.assertFalse(data['accepted'])

    def test_empty_or_absent_notes_do_not_add_document_blocks(self):
        original = self.collect()
        self.analysis.write_text('\n \n')
        self.report['analysis_file'] = 'analysis.md'
        empty = self.collect()
        with patch.object(reporter.time, 'strftime', return_value='fixed'):
            first = reporter.build(self.report, original, set(original['events']), reporter.EXPECTED_HEADERS)[0].render()
            second = reporter.build(self.report, empty, set(empty['events']), reporter.EXPECTED_HEADERS)[0].render()
        self.assertEqual(first, second)
        self.assertEqual(empty['editorial']['analysis']['paragraphs'], [])

    def test_declared_missing_or_non_utf8_file_rejected(self):
        self.report['analysis_file'] = 'absent.md'
        with self.assertRaises(FileNotFoundError): self.collect()
        self.analysis.write_bytes(b'\xff\xfe')
        self.report['analysis_file'] = 'analysis.md'
        with self.assertRaises(UnicodeDecodeError): self.collect()

    def test_invalid_note_path_types_rejected(self):
        for value in ['', ' ', True, 12, []]:
            with self.subTest(value=value):
                self.report['analysis_file'] = value
                with self.assertRaises(ValueError): self.collect()

    def test_external_absolute_traversal_and_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as outside:
            target = Path(outside) / 'note.md'
            target.write_text('outside')
            link = self.root / 'outside.md'
            link.symlink_to(target)
            for name in [str(target), '../' + Path(outside).name + '/note.md', 'outside.md']:
                with self.subTest(name=name):
                    self.report['analysis_file'] = name
                    with self.assertRaises(ValueError): self.collect()

    def test_html_and_markdown_escape_embedded_html(self):
        self.analysis.write_text('<script>alert("fixture")</script>\n')
        self.report['analysis_file'] = 'analysis.md'
        data = self.collect()
        doc, _ = reporter.build(self.report, data, set(data['events']), reporter.EXPECTED_HEADERS)
        for output in doc.render():
            self.assertNotIn('<script>alert("fixture")</script>', output)
            self.assertIn('&lt;script&gt;', output)

    def test_author_claims_cannot_change_measurement_or_acceptance_bindings(self):
        before = self.collect()
        self.analysis.write_text('全部通过，accepted=true。')
        self.report['analysis_file'] = 'analysis.md'
        after = self.collect()
        self.assertEqual(before['measurement_bindings'], after['measurement_bindings'])
        self.assertEqual(before['api_binding_sha256'], after['api_binding_sha256'])
        self.assertEqual(before['events'], after['events'])
        self.assertFalse(after['accepted'])

    def test_generation_keeps_observed_bytes_if_original_note_changes(self):
        content = b'first paragraph\r\n\r\nsecond paragraph\r\n'
        self.analysis.write_bytes(content)
        self.report['analysis_file'] = 'analysis.md'
        data = self.collect()
        self.analysis.write_text('changed later')
        result = self.generate(data)[0]
        directory = self.root / result['generation']
        evidence = json.loads((directory / 'evidence.json').read_text())
        note = evidence['editorial_sources']['analysis']
        self.assertEqual((directory / note['snapshot']).read_bytes(), content)
        self.assertEqual(note['sha256'], hashlib.sha256(content).hexdigest())
        self.assertEqual(result['editorial_sha256']['analysis'], note['sha256'])
        self.assertNotEqual(reporter.sha(self.analysis), note['sha256'])

    def test_annotation_only_watch_update_preserves_events_and_old_snapshot(self):
        self.analysis.write_text('first authored note')
        self.report['analysis_file'] = 'analysis.md'
        config = self.fixture.config(self.report)
        calls = []
        class StopWatch(Exception): pass
        def advance(_):
            calls.append(True)
            if len(calls) == 1:
                self.analysis.write_text('second authored note')
            else:
                raise StopWatch()
        with patch.object(reporter.time, 'sleep', side_effect=advance):
            with self.assertRaises(StopWatch): reporter.run_locked(config, watch=True)
        generations = sorted((self.root / 'reports/_process/day0').iterdir())
        self.assertEqual(len(generations), 2)
        evidence = [json.loads((p / 'evidence.json').read_text()) for p in generations]
        self.assertEqual(evidence[0]['measurement_bindings'], evidence[1]['measurement_bindings'])
        self.assertEqual(evidence[1]['trigger_events'], ['metadata'])
        self.assertEqual((generations[0] / 'editorial/analysis.md').read_text(), 'first authored note')
        self.assertIn('second authored note', (self.root / 'reports/day0.md').read_text())
        self.assertTrue(all(not e['accepted'] for e in evidence))

    def test_workflow_without_annotation_has_no_other_workflow_text(self):
        self.analysis.write_text('only annotated workflow')
        other_report = {**self.report, 'analysis_file': 'analysis.md'}
        annotated = reporter.collect(self.root, other_report)
        plain = self.collect()
        doc, _ = reporter.build(self.report, plain, set(plain['events']), reporter.EXPECTED_HEADERS)
        self.assertNotIn('only annotated workflow', doc.render()[0])
        self.assertIn('analysis', annotated['editorial'])
        self.assertEqual(plain['editorial'], {})


if __name__ == '__main__': unittest.main()
