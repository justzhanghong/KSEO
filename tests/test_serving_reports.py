"""独立报告工具的 CPU synthetic fixtures；不会部署模型或产生实测收益。"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools/serving_reports.py'
if not TOOL.exists():
    TOOL = ROOT / 'tools/portable_serving_reports.py'
spec = importlib.util.spec_from_file_location('report_tool_under_test', TOOL)
reporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reporter)


class PortableReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        reporter.CACHE.clear()
        self.contract = self.root / 'columns.json'
        self.put(self.contract, dict(headers=reporter.EXPECTED_HEADERS, reference_sha256='a' * 64))

    def put(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def measurement(self, directory, case_id='i65536-p0-c1', output=256):
        directory.mkdir(parents=True, exist_ok=True)
        rows = [dict(request_id='request-' + str(i), case_id=case_id, status='completed',
                     input_tokens=10, expected_input_tokens=10, output_tokens=output, cache_read_tokens=0,
                     start_monotonic=1+i, first_output_monotonic=2+i,
                     last_output_monotonic=3+i, end_monotonic=4+i) for i in range(2)]
        raw = directory / 'requests.jsonl'
        raw.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        summary = dict(case_id=case_id, passed=True, planned=2, terminal=2, success=2, failed=0,
                       ttft_ms=dict(mean=1000, p50=1000, p90=1000, p99=1000),
                       tpot_ms=dict.fromkeys(['mean', 'p50', 'p90', 'p99'], 1000 / (output-1)),
                       e2e_seconds=dict(mean=3, p50=3, p90=3, p99=3), window_seconds=4,
                       input_tokens=20, output_tokens=output*2, cache_read_tokens=0, gpu_count=2,
                       output_tokens_per_second=output/2, total_tokens_per_second=(20+output*2)/4,
                       tpgs=(20+output*2)/8, raw_sha256=reporter.sha(raw))
        self.put(directory / 'summary.json', summary)
        return summary

    def make_run(self, name='run', model='model-revision', output=256):
        run = self.root / name
        directory = run / 'steps/benchmark/case'
        summary = self.measurement(directory, output=output)
        case = dict(id=summary['case_id'], body_tokens=65536, shared_prefix_ratio=0,
                    concurrency=1, requests=2, capability='SUPPORTED')
        dataset = run / 'dataset.json'
        self.put(dataset, dict(cases=[case]))
        task = dict(mode='measured', workflow='day0', purpose='formal', dataset_manifest=str(dataset),
                    inputs=dict(model_revision=model, workload_sha256=reporter.sha(dataset), source_sha256='b'*64))
        self.put(run / 'task.json', task)
        runtime = dict(deployment_id='fixture-deployment', image='fixture-image',
                       effective_config_sha256='c'*64, gpu_uuids=['fixture-gpu'], active_gpu_count=2)
        state = dict(status='COMPLETED', case_results=dict(benchmark={summary['case_id']: dict(directory='steps/benchmark/case', summary=summary)}),
                     results=dict(deploy=dict(runtime=runtime)))
        self.put(run / 'state.json', state)
        report = dict(workflow='day0', model='synthetic fixture', title='CPU synthetic fixture', stem='day0',
                      sources=[dict(run_dir=name, scopes=['benchmark'], label='synthetic fixture')])
        return run, task, state, report

    def test_reference_columns_and_units_must_match_exactly(self):
        self.assertEqual(reporter.validate_columns(json.loads(self.contract.read_text())), reporter.EXPECTED_HEADERS)
        wrong = json.loads(self.contract.read_text())
        wrong['headers'][0][2] = 'TTFT(s)'
        with self.assertRaises(ValueError):
            reporter.validate_columns(wrong)

    def test_inclusive_percentiles_are_independently_known(self):
        value = reporter.distribution([0, 10, 20])
        self.assertEqual(value['mean'], 10)
        self.assertEqual(value['p90'], 18)
        self.assertEqual(value['p99'], 19.8)

    def test_cached_raw_is_rehashed_even_when_size_and_mtime_are_preserved(self):
        directory = self.root / 'measurement'
        self.measurement(directory)
        reporter.verify_measurement(directory)
        raw = directory / 'requests.jsonl'
        before = raw.stat()
        raw.write_text(raw.read_text().replace('request-0', 'request-9'))
        os.utime(raw, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, '摘要不符'):
            reporter.verify_measurement(directory)

    def test_claimed_percentile_and_false_success_are_rejected(self):
        directory = self.root / 'measurement'
        summary = self.measurement(directory)
        summary['ttft_ms']['p90'] = 1
        self.put(directory / 'summary.json', summary)
        with self.assertRaisesRegex(ValueError, '重算不一致'):
            reporter.verify_measurement(directory)
        summary = self.measurement(directory)
        summary['planned'] = 3
        self.put(directory / 'summary.json', summary)
        with self.assertRaisesRegex(ValueError, '通过标记'):
            reporter.verify_measurement(directory)

    def test_synthetic_and_replay_runs_are_not_reported_as_measured(self):
        run, task, _, report = self.make_run()
        for mode in ['synthetic', 'replay']:
            task['mode'] = mode
            self.put(run / 'task.json', task)
            with self.assertRaisesRegex(ValueError, 'measured'):
                reporter.collect(self.root, report)

    def test_foreign_raw_directory_and_wrong_fixed_output_are_rejected(self):
        run, _, state, report = self.make_run()
        state['case_results']['benchmark']['i65536-p0-c1']['directory'] = str(self.root / 'foreign')
        self.put(run / 'state.json', state)
        with self.assertRaisesRegex(ValueError, '实际运行目录'):
            reporter.collect(self.root, report)
        run, _, _, report = self.make_run(name='wrong-output', output=3)
        with self.assertRaisesRegex(ValueError, '固定256'):
            reporter.collect(self.root, report)

    def test_extra_stability_from_a_different_model_cannot_merge(self):
        _, _, _, report = self.make_run()
        other, _, _, _ = self.make_run(name='other', model='foreign-model')
        report['measurements'] = [dict(run_dir='other', kind='stability', directory=str(other/'steps/benchmark/case'), label='synthetic fixture')]
        with self.assertRaisesRegex(ValueError, '不同模型'):
            reporter.collect(self.root, report)

    def api_record(self, run, task, state):
        runtime = state['results']['deploy']['runtime']
        expected = {**runtime, 'source_sha256': task['inputs']['source_sha256']}
        client = dict(kind='measured', passed=True, runtime=expected, cases=[dict(case_id=cid, passed=True, runtime=expected) for cid, _ in reporter.CLIENTS])
        return dict(kind='measured', source_sha256=task['inputs']['source_sha256'], runtime=runtime,
                    api=dict(passed=True, checks=dict.fromkeys(reporter.REQUIRED_API, True)), claude=client)

    def test_api_and_real_client_records_are_bound_to_actual_deployment(self):
        run, task, state, report = self.make_run()
        path = self.root / 'api.json'
        api = self.api_record(run, task, state)
        report['api_reports'] = [dict(run_dir='run', path=str(path))]
        self.put(path, api)
        self.assertEqual(len(reporter.collect(self.root, report)['api']['claude']['cases']), 5)
        wrong = copy.deepcopy(api)
        wrong['runtime']['deployment_id'] = 'foreign-deployment'
        self.put(path, wrong)
        with self.assertRaisesRegex(ValueError, '实际部署'):
            reporter.collect(self.root, report)
        wrong = copy.deepcopy(api)
        wrong['claude']['cases'][0]['runtime']['deployment_id'] = 'foreign-deployment'
        self.put(path, wrong)
        with self.assertRaisesRegex(ValueError, '当前API部署'):
            reporter.collect(self.root, report)

    def test_external_green_flags_cannot_replace_missing_api_or_clients(self):
        run, task, state, report = self.make_run()
        stability = run / 'steps/stability'
        self.measurement(stability, case_id='stability')
        report['measurements'] = [dict(run_dir='run', kind='stability', directory=str(stability), label='synthetic fixture')]
        collected = reporter.collect(self.root, report)
        approval = dict(kind='measured', status='COMPLETED', acceptance_gates=dict(external=True), independent_audit=dict(passed=True),
                        report_measurements=collected['measurement_bindings'], api_binding_sha256=reporter.digest({}))
        path = self.root / 'approval.json'
        self.put(path, approval)
        report.update(acceptance_report=str(path), acceptance_sha256=reporter.sha(path))
        self.assertFalse(reporter.collect(self.root, report)['accepted'])
        api_path = self.root / 'api.json'
        api = self.api_record(run, task, state)
        api['claude']['passed'] = False
        api['claude']['cases'].pop()
        self.put(api_path, api)
        report['api_reports'] = [dict(run_dir='run', path=str(api_path))]
        approval['api_binding_sha256'] = reporter.digest(api)
        self.put(path, approval)
        report['acceptance_sha256'] = reporter.sha(path)
        self.assertFalse(reporter.collect(self.root, report)['accepted'])
        api = self.api_record(run, task, state)
        self.put(api_path, api)
        approval['api_binding_sha256'] = reporter.digest(api)
        self.put(path, approval)
        report['acceptance_sha256'] = reporter.sha(path)
        self.assertFalse(reporter.collect(self.root, report)['accepted'], '完整 API 和客户端不能代替1200稳定样本')

    def test_fractional_prefix_ratio_and_svg_values_use_actual_units(self):
        run, _, _, report = self.make_run()
        collected = reporter.collect(self.root, report)
        event = next(iter(collected['events'].values()))
        cases = [dict(id=event['case_id'], body_tokens=65536, shared_prefix_ratio=.8, concurrency=1)]
        doc = reporter.Document('synthetic fixture')
        reporter.latency_curves(doc, cases, {event['case_id']: event}, .8)
        self.assertEqual(set(doc.figures), {'ttft-ms-p80.svg', 'tpot-ms-p80.svg'})
        for svg in doc.figures.values():
            ET.fromstring(svg)
            self.assertIn('前缀目标 80%', svg)
            self.assertNotIn('0.8%', svg)
        self.assertIn('mean=1.00 s', doc.figures['ttft-ms-p80.svg'])
        self.assertIn('mean=3.92 ms/token', doc.figures['tpot-ms-p80.svg'])

    def config(self, report):
        return dict(task_root=str(self.root), output_dir='reports', tmp_dir='tmp',
                    columns_contract=str(self.contract), reports=[report])

    def test_generated_assets_stay_in_process_directory_and_links_resolve(self):
        _, _, _, report = self.make_run()
        config = self.config(report)
        data = reporter.collect(self.root, report)
        result = reporter.generate(config, [data], set(data['events']), ['fixture'])
        destination = self.root / 'reports'
        self.assertEqual({p.name for p in destination.iterdir()}, {'day0.md', 'day0.html', '_process'})
        generation = self.root / result[0]['generation']
        self.assertEqual(len(list((generation/'figures').glob('*.svg'))), 2)
        self.assertIn('_process/day0/', (destination/'day0.html').read_text())
        self.assertNotIn(str(self.root), (destination/'day0.html').read_text())

    def test_renderer_failure_preserves_all_previously_published_documents(self):
        _, _, _, report = self.make_run()
        config = self.config(report)
        destination = self.root / 'reports'
        destination.mkdir()
        for suffix in ['md', 'html', 'pdf']:
            (destination / ('day0.'+suffix)).write_text('old-'+suffix)
        config['pdf_renderer'] = dict(command=[sys.executable, '-c', 'raise SystemExit(7)'])
        data = reporter.collect(self.root, report)
        with self.assertRaisesRegex(RuntimeError, 'PDF生成失败'):
            reporter.generate(config, [data], set(data['events']), ['fixture'])
        for suffix in ['md', 'html', 'pdf']:
            self.assertEqual((destination/('day0.'+suffix)).read_text(), 'old-'+suffix)

    def test_watch_publishes_each_new_case_once_and_only_affected_workflow(self):
        empty = dict(events={}, client_events={}, accepted=False, api={}, states=[])
        changed = {**empty, 'events': {'first': {}, 'second': {}}}
        report_a = dict(workflow='day0', stem='day0')
        report_b = dict(workflow='best', stem='best')
        config = self.config(report_a)
        config['reports'] = [report_a, report_b]
        calls = []
        def generated(config, data, allowed, triggers):
            (self.root/'reports/_process').mkdir(parents=True, exist_ok=True)
            calls.append(dict(stages=[r['workflow'] for r in config['reports']], allowed=set(allowed), triggers=list(triggers)))
            return [dict(workflow=r['workflow'], events=0, accepted=False) for r in config['reports']]
        with patch.object(reporter, 'collect', side_effect=[empty, empty, changed, empty]), patch.object(reporter, 'generate', side_effect=generated), patch.object(reporter.time, 'sleep', side_effect=[None, StopIteration]):
            with self.assertRaises(StopIteration):
                reporter.run(config, watch=True)
        self.assertEqual([row['stages'] for row in calls], [['day0', 'best'], ['day0'], ['day0']])
        self.assertEqual([row['triggers'] for row in calls[1:]], [['first'], ['second']])
        self.assertEqual(calls[1]['allowed'], {'first'})
        self.assertEqual(calls[2]['allowed'], {'first', 'second'})

    def test_actual_file_lock_excludes_second_writer_and_releases_on_exit(self):
        _, _, _, report = self.make_run()
        config = self.config(report)
        process = self.root / 'reports/_process'
        process.mkdir(parents=True)
        with (process / 'day0_portable.lock').open('a+') as lock:
            reporter.fcntl.flock(lock, reporter.fcntl.LOCK_EX | reporter.fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, '实际写入进程'):
                reporter.run(config)
        reporter.run(config)
        self.assertTrue((self.root / 'reports/day0.html').exists())
        self.assertTrue((process / 'portable_registry_day0.json').exists())


    def test_launch_conclusion_default_and_separate_from_technical_acceptance(self):
        _, _, _, report = self.make_run()
        data = reporter.collect(self.root, report)
        before = copy.deepcopy(data['measurement_bindings'])
        doc, _ = reporter.build(report, data, set(data['events']), reporter.EXPECTED_HEADERS)
        md, html = doc.render()
        self.assertEqual(doc.headings[0]['title'], '0. 上线结论')
        self.assertIn('总体上线结论 | 证据不足', md)
        self.assertEqual(data['measurement_bindings'], before)
        self.assertFalse(data['accepted'])
        self.assertIn('1. 测试说明', md)

    def test_launch_conclusion_rejects_false_pass_and_missing_criteria(self):
        conclusion = reporter.launch_conclusion_defaults()
        conclusion.update(overall='通过', performance='通过', capability='通过')
        with self.assertRaises(ValueError):
            reporter.append_launch_conclusion(reporter.Document('test'), json.dumps(conclusion))
        conclusion = reporter.launch_conclusion_defaults()
        conclusion['criteria'].pop()
        with self.assertRaises(ValueError):
            reporter.append_launch_conclusion(reporter.Document('test'), json.dumps(conclusion))
        conclusion = reporter.launch_conclusion_defaults()
        conclusion['criteria'][0]['verdict'] = '不通过'
        with self.assertRaises(ValueError):
            reporter.append_launch_conclusion(reporter.Document('test'), json.dumps(conclusion))

    def test_launch_conclusion_snapshot_escaping_and_metadata_update(self):
        _, _, _, report = self.make_run()
        note = self.root / 'notes/launch.json'
        first = reporter.launch_conclusion_defaults()
        first['summary'] = '<script>not executable</script>'
        self.put(note, first)
        report['launch_conclusion_file'] = str(note.relative_to(self.root))
        config = self.config(report)
        reporter.run(config)
        root = self.root / 'reports'
        self.assertNotIn('<script>not executable</script>', (root/'day0.html').read_text())
        self.assertIn('&lt;script&gt;not executable&lt;/script&gt;', (root/'day0.html').read_text())
        snapshots = list((root/'_process/day0').glob('*/editorial/launch_conclusion.md'))
        self.assertEqual(len(snapshots), 1)
        original = snapshots[0].read_bytes()
        first['summary'] = 'changed conclusion, same measurements'
        self.put(note, first)
        second = reporter.collect(self.root, report)
        self.assertNotEqual(second['editorial']['launch_conclusion']['sha256'], reporter.sha(snapshots[0]))
        self.assertEqual(snapshots[0].read_bytes(), original)
        outside = self.root.parent / 'outside-conclusion.json'
        report['launch_conclusion_file'] = str(outside)
        with self.assertRaises(ValueError):
            reporter.collect(self.root, report)


if __name__ == '__main__':
    unittest.main()
