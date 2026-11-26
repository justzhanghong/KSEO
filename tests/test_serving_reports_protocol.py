"""CPU synthetic反例：协议诊断与正式矩阵身份、分母及验收隔离。"""
import copy
import json
from pathlib import Path
import unittest
import test_serving_reports as fixtures

reporter = fixtures.reporter


class ProtocolDiagnosticReportTests(unittest.TestCase):
    put = fixtures.PortableReportTests.put
    measurement = fixtures.PortableReportTests.measurement
    make_run = fixtures.PortableReportTests.make_run
    config = fixtures.PortableReportTests.config

    def setUp(self):
        fixtures.PortableReportTests.setUp(self)
        reporter.CACHE.clear()

    def diagnostic(self, *, name='diagnostic', protocol='kseo_messages_v1', model='model-revision'):
        run, task, _, _ = self.make_run(name=name, model=model)
        directory = run / 'steps/benchmark/case'
        original = json.loads((run / 'dataset.json').read_text())
        case = {**original['cases'][0], 'protocol': protocol, 'file': 'protocol-payload.jsonl'}
        payloads = [dict(request_id='request-' + str(i), input_tokens=10, payload=dict(model='fixture-model', prompt=[i] * 10, max_tokens=256)) for i in range(2)]
        payload_file = run / case['file']
        payload_file.write_text(''.join(json.dumps(row) + '\n' for row in payloads))
        case['sha256'] = reporter.sha(payload_file)
        manifest = run / 'protocol-manifest.json'
        self.put(manifest, dict(cases=[case], protocol=protocol))
        checksum = reporter.sha(manifest)
        task.update(purpose='matched_protocol_diagnostic', protocol_manifests={'selected': str(manifest)},
                    assets={'protocol-manifest': dict(path=str(manifest), sha256=checksum)})
        self.put(run / 'task.json', task)
        raw = directory / 'requests.jsonl'
        rows = [json.loads(line) for line in raw.read_text().splitlines()]
        for row, payload in zip(rows, payloads):
            row.update(protocol=protocol, source_sha256=task['inputs']['source_sha256'], model_revision=model,
                       workload_sha256=checksum, deployment_id='protocol-deployment', payload_sha256=reporter.digest(payload['payload']))
        raw.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        summary = json.loads((directory / 'summary.json').read_text())
        summary.update(raw_sha256=reporter.sha(raw), payload_sha256=case['sha256'])
        self.put(directory / 'summary.json', summary)
        (run / 'state.json').unlink()
        item = dict(run_dir=name, directory=str(directory), dataset_manifest=str(manifest), kind='diagnostic', label='same label')
        return run, task, item, case

    def test_explicit_protocol_workload_is_separate_from_formal_bindings(self):
        _, _, _, report = self.make_run()
        before = reporter.collect(self.root, report)
        _, _, item, case = self.diagnostic()
        report['measurements'] = [item]
        data = reporter.collect(self.root, report)
        self.assertEqual(data['measurement_bindings'], before['measurement_bindings'])
        self.assertEqual(len(data['events']), 2)
        event = next(e for e in data['events'].values() if e['kind'] == 'diagnostic')
        self.assertEqual(event['case'], case)
        self.assertEqual(event['protocol'], 'kseo_messages_v1')
        self.assertFalse(data['accepted'])
        self.assertEqual(data['dataset'], before['dataset'])

    def test_different_model_diagnostic_is_rejected(self):
        _, _, _, report = self.make_run()
        _, _, item, _ = self.diagnostic(model='foreign-model')
        report['measurements'] = [item]
        with self.assertRaisesRegex(ValueError, '不同模型'):
            reporter.collect(self.root, report)

    def test_missing_manifest_binding_is_rejected(self):
        _, _, _, report = self.make_run()
        run, task, item, _ = self.diagnostic()
        task['assets'] = {}
        self.put(run / 'task.json', task)
        report['measurements'] = [item]
        with self.assertRaisesRegex(ValueError, '冻结摘要'):
            reporter.collect(self.root, report)

    def test_unregistered_or_modified_manifest_is_rejected(self):
        _, _, _, report = self.make_run()
        _, _, item, _ = self.diagnostic()
        report['measurements'] = [item]
        manifest = Path(item['dataset_manifest'])
        manifest.write_text(manifest.read_text() + ' ')
        with self.assertRaisesRegex(ValueError, '已改变'):
            reporter.collect(self.root, report)
        self.put(self.root / 'unregistered.json', dict(cases=[]))
        item['dataset_manifest'] = str(self.root / 'unregistered.json')
        with self.assertRaisesRegex(ValueError, '未在任务中声明'):
            reporter.collect(self.root, report)

    def test_payload_drift_and_planned_denominator_are_rejected(self):
        _, _, _, report = self.make_run()
        run, _, item, case = self.diagnostic()
        report['measurements'] = [item]
        path = run / case['file']
        original = path.read_text()
        path.write_text(original + ' ')
        with self.assertRaisesRegex(ValueError, 'payload摘要'):
            reporter.collect(self.root, report)
        path.write_text(original)
        summary = json.loads((Path(item['directory']) / 'summary.json').read_text())
        summary.update(planned=3, passed=False)
        self.put(Path(item['directory']) / 'summary.json', summary)
        with self.assertRaisesRegex(ValueError, '分母'):
            reporter.collect(self.root, report)

    def test_raw_workload_protocol_and_source_cannot_be_relabelled(self):
        _, _, _, report = self.make_run()
        _, _, item, _ = self.diagnostic()
        report['measurements'] = [item]
        directory = Path(item['directory'])
        raw = directory / 'requests.jsonl'
        original = [json.loads(line) for line in raw.read_text().splitlines()]
        for field in ['workload_sha256', 'source_sha256', 'protocol', 'payload_sha256']:
            with self.subTest(field=field):
                rows = copy.deepcopy(original)
                rows[0][field] = 'forged'
                raw.write_text(''.join(json.dumps(row) + '\n' for row in rows))
                summary = json.loads((directory / 'summary.json').read_text())
                summary['raw_sha256'] = reporter.sha(raw)
                self.put(directory / 'summary.json', summary)
                with self.assertRaisesRegex(ValueError, '原始请求身份'):
                    reporter.collect(self.root, report)

    def test_one_case_cannot_mix_deployments(self):
        _, _, _, report = self.make_run()
        _, _, item, _ = self.diagnostic()
        report['measurements'] = [item]
        directory = Path(item['directory'])
        raw = directory / 'requests.jsonl'
        rows = [json.loads(line) for line in raw.read_text().splitlines()]
        rows[0]['deployment_id'] = 'foreign'
        raw.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        summary = json.loads((directory / 'summary.json').read_text())
        summary['raw_sha256'] = reporter.sha(raw)
        self.put(directory / 'summary.json', summary)
        with self.assertRaisesRegex(ValueError, '混合部署'):
            reporter.collect(self.root, report)

    def test_diagnostic_manifest_cannot_fill_stability(self):
        _, _, _, report = self.make_run()
        _, _, item, _ = self.diagnostic()
        item['kind'] = 'stability'
        report['measurements'] = [item]
        with self.assertRaisesRegex(ValueError, '只能登记为诊断'):
            reporter.collect(self.root, report)

    def test_formal_different_workloads_still_cannot_merge(self):
        _, _, _, report = self.make_run()
        run, task, _, _ = self.make_run(name='other-formal')
        dataset = Path(task['dataset_manifest'])
        data = json.loads(dataset.read_text())
        data['fixture_identity'] = 'different-workload'
        self.put(dataset, data)
        task['inputs']['workload_sha256'] = reporter.sha(dataset)
        self.put(run / 'task.json', task)
        report['sources'].append(dict(run_dir='other-formal', scopes=['benchmark']))
        with self.assertRaisesRegex(ValueError, '不同负载'):
            reporter.collect(self.root, report)

    def test_two_protocols_with_same_label_are_rendered_separately(self):
        _, _, _, report = self.make_run()
        _, _, first, _ = self.diagnostic()
        _, _, second, _ = self.diagnostic(name='completion-diagnostic', protocol='openai_completions_v1')
        report['measurements'] = [first, second]
        data = reporter.collect(self.root, report)
        doc, events = reporter.build(report, data, set(data['events']), reporter.EXPECTED_HEADERS)
        markdown, _ = doc.render()
        self.assertIn('kseo_messages_v1', markdown)
        self.assertIn('openai_completions_v1', markdown)
        diagnostic_figures = [name for name in doc.figures if name.startswith('diagnostic-')]
        self.assertEqual(len(diagnostic_figures), 4)
        self.assertEqual(len(set(diagnostic_figures)), 4)
        self.assertEqual(len(data['measurement_bindings']['benchmark']), 1)


if __name__ == '__main__':
    unittest.main()
