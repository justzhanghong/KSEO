"""CPU synthetic fixtures：总览用卡数跟随采集归属，不依赖展示标签。"""
import copy
from html.parser import HTMLParser
import unittest
import test_serving_reports as fixtures

reporter = fixtures.reporter


class Rows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell = [], [], None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row = []
        if tag in ['td', 'th']:
            self.cell = ''

    def handle_data(self, text):
        if self.cell is not None:
            self.cell += text

    def handle_endtag(self, tag):
        if tag in ['td', 'th']:
            self.row.append(self.cell)
            self.cell = None
        if tag == 'tr':
            self.rows.append(self.row)


class GpuSummaryTests(unittest.TestCase):
    put = fixtures.PortableReportTests.put
    measurement = fixtures.PortableReportTests.measurement
    make_run = fixtures.PortableReportTests.make_run

    def setUp(self):
        fixtures.PortableReportTests.setUp(self)

    def render_rows(self, report, data):
        doc, _ = reporter.build(report, data, set(data['events']), reporter.EXPECTED_HEADERS)
        parser = Rows()
        parser.feed(doc.render()[1])
        labels = {identity['label'] for identity in data['source_metadata']}
        return [row for row in parser.rows if len(row) == 6 and row[0] in labels]

    def test_search_label_expansion_does_not_blank_source_gpu_count(self):
        run, task, state, report = self.make_run()
        records = state['case_results'].pop('benchmark')
        self.put(run / 'state.json', state)
        self.put(run / 'search_state.json', dict(trials=[dict(candidate_id='replica', group=0, cases=records)]))
        report['sources'][0].update(label='原运行', scopes=['search'])
        data = reporter.collect(self.root, report)
        self.assertEqual([row[-1] for row in self.render_rows(report, data)], ['2'])

    def test_same_source_and_display_label_do_not_mix_distinct_run_gpu_counts(self):
        run_a, _, _, report = self.make_run(name='run-a')
        run_b, _, state_b, _ = self.make_run(name='run-b')
        record = next(iter(state_b['case_results']['benchmark'].values()))
        record['summary']['gpu_count'] = 8
        record['summary']['tpgs'] = record['summary']['total_tokens_per_second'] / 8
        self.put(run_b / record['directory'] / 'summary.json', record['summary'])
        self.put(run_b / 'state.json', state_b)
        report['sources'] = [dict(run_dir='run-a', label='同名'), dict(run_dir='run-b', label='同名')]
        data = reporter.collect(self.root, report)
        self.assertEqual([row[-1] for row in self.render_rows(report, data)], ['2', '8'])

    def cohort_data(self):
        _, _, _, report = self.make_run()
        data = reporter.collect(self.root, report)
        point = copy.deepcopy(next(iter(data['events'].values())))
        point.pop('report_source_id', None)
        identity = copy.deepcopy(data['source_metadata'][0])
        identity.pop('report_source_id', None)
        identity['label'] = '同名批次'
        data['events'] = {}
        data['source_metadata'] = []
        return report, data, identity, point

    def test_cohort_gpu_counts_do_not_merge_same_source_and_same_label(self):
        report, data, identity, point = self.cohort_data()
        for cohort, gpu in [('a', 2), ('b', 8)]:
            data['source_metadata'].append(dict(identity, search_cohort_id=cohort))
            event = copy.deepcopy(point)
            event.update(kind='search', label='同名批次／baseline／第1组', search_cohort_id=cohort)
            event['summary']['gpu_count'] = gpu
            event['summary']['tpgs'] = event['summary']['total_tokens_per_second'] / gpu
            data['events'][cohort] = event
        self.assertEqual([row[-1] for row in self.render_rows(report, data)], ['2', '8'])

    def test_failed_cohort_without_measurements_keeps_gpu_blank(self):
        report, data, identity, point = self.cohort_data()
        data['source_metadata'] = [dict(identity, search_cohort_id='measured'), dict(identity, search_cohort_id='failed')]
        point.update(kind='search', label='同名批次／baseline／第1组', search_cohort_id='measured')
        data['events']['one'] = point
        self.assertEqual([row[-1] for row in self.render_rows(report, data)], ['2', ''])


if __name__ == '__main__':
    unittest.main()
