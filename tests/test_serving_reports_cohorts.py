"""CPU synthetic fixtures：独立搜索身份链与正式验收隔离，不发模型请求。"""
import copy
import json
from pathlib import Path
import shutil
import unittest
import test_serving_reports as fixtures
import test_serving_reports_protocol as protocol_fixtures

reporter = fixtures.reporter


class SearchCohortReportTests(unittest.TestCase):
    put = fixtures.PortableReportTests.put
    measurement = fixtures.PortableReportTests.measurement
    make_run = fixtures.PortableReportTests.make_run
    config = fixtures.PortableReportTests.config
    diagnostic = protocol_fixtures.ProtocolDiagnosticReportTests.diagnostic

    def setUp(self):
        fixtures.PortableReportTests.setUp(self)
        run, task, _, self.report = self.make_run()
        task['workflow'] = self.report['workflow'] = 'best'
        self.put(run / 'task.json', task)

    def cohort(self, name='cohort', protocol='kseo_messages_v1', model='model-revision', legacy_manifest=False):
        run, task, item, case = self.diagnostic(name=name, protocol=protocol, model=model)
        trial_dir = run / 'steps/search/group-0-baseline'
        directory = trial_dir / 'benchmark' / case['id']
        directory.parent.mkdir(parents=True)
        shutil.move(str(run / 'steps/benchmark/case'), str(directory))
        profile_path, search_path = run / 'profile.json', run / 'search.json'
        self.put(profile_path, dict(resources=dict(gpu_count=2, keys=['gpu-a', 'gpu-b'])))
        search = dict(repeat_groups=3, representative_cases=[case['id']], candidates=[dict(id='baseline',
            platform_config=str(profile_path), platform_sha256=reporter.sha(profile_path))])
        self.put(search_path, search)
        manifest = Path(item['dataset_manifest'])
        if legacy_manifest:
            manifest_data = reporter.read(manifest)
            manifest_data['protocol'] = 'OpenAI Completions, explicit actual chat-template token prompt'
            del manifest_data['cases'][0]['protocol']
            self.put(manifest, manifest_data)
            task['assets']['protocol-manifest']['sha256'] = reporter.sha(manifest)
        task.update(workflow='best', purpose='formal', acceptance_profile='serving_v1',
            dataset_manifest=str(manifest), search_contract=str(search_path), resources=dict(keys=['gpu-a', 'gpu-b']))
        task['inputs'].update(workload_sha256=reporter.sha(manifest), image='fixture-image')
        task['assets']['search'] = dict(path=str(search_path), sha256=reporter.sha(search_path))
        self.put(run / 'task.json', task)
        contract = reporter.digest(task)
        state = dict(workflow='best', run_id=name + '-run', contract_sha256=contract,
            status='REVIEW_REQUIRED', owned_services_cleaned=True)
        self.put(run / 'state.json', state)
        identity = dict(run_id=state['run_id'], workflow='best', contract_sha256=contract, **task['inputs'])
        runtime = dict(deployment_id=name + '-deployment', image='fixture-image', active_gpu_count=2,
            gpu_uuids=['gpu-a', 'gpu-b'], effective_config_sha256='c' * 64)
        self.put(trial_dir / 'benchmark_deploy/result.json', dict(kind='measured', identity=identity, runtime=runtime))
        raw = directory / 'requests.jsonl'
        rows = [json.loads(line) for line in raw.read_text().splitlines()]
        for row in rows:
            for field in ['source_sha256', 'model_revision', 'workload_sha256']:
                row.pop(field)
            row.update(run_id=state['run_id'], contract_sha256=contract, trial_id=trial_dir.name,
                candidate_id='baseline', group=0, deployment_id=runtime['deployment_id'])
        raw.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        summary = reporter.read(directory / 'summary.json')
        summary['raw_sha256'] = reporter.sha(raw)
        self.put(directory / 'summary.json', summary)
        trial = dict(candidate_id='baseline', group=0, directory=str(trial_dir.relative_to(run)),
            status='COMPLETED', cleaned=True, deployment=runtime,
            cases={case['id']: dict(directory=str(directory.relative_to(run)), summary=summary)})
        self.put(run / 'search_state.json', dict(trials=[trial]))
        spec = dict(run_dir=name, label='same label', task_sha256=reporter.sha(run / 'task.json'))
        return run, task, spec, trial

    def collect(self, *specs):
        return reporter.collect(self.root, {**self.report, 'search_cohorts': list(specs)})

    def rewrite_raw(self, run, trial, mutate):
        record = next(iter(trial['cases'].values()))
        directory = run / record['directory']
        raw = directory / 'requests.jsonl'
        rows = [json.loads(line) for line in raw.read_text().splitlines()]
        mutate(rows)
        raw.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        record['summary']['raw_sha256'] = reporter.sha(raw)
        self.put(directory / 'summary.json', record['summary'])
        self.put(run / 'search_state.json', dict(trials=[trial]))

    def test_inherited_identity_accepts_existing_raw_and_preserves_final_bindings(self):
        before = self.collect()
        _, _, spec, _ = self.cohort()
        data = self.collect(spec)
        self.assertEqual(data['measurement_bindings'], before['measurement_bindings'])
        self.assertEqual(data['api_binding_sha256'], before['api_binding_sha256'])
        self.assertEqual(data['dataset'], before['dataset'])
        self.assertEqual(data['states'], before['states'])
        self.assertFalse(data['accepted'])
        self.assertEqual(len(data['events']), 2)
        event = next(e for e in data['events'].values() if e['kind'] == 'search')
        self.assertEqual(event['protocol'], 'kseo_messages_v1')
        self.assertEqual(event['search_cohort_id'], data['search_cohorts'][0]['id'])

    def test_task_file_and_state_contract_drift_are_rejected(self):
        run, _, spec, _ = self.cohort()
        original = (run / 'task.json').read_bytes()
        (run / 'task.json').write_bytes(original + b' ')
        with self.assertRaisesRegex(ValueError, '任务文件摘要'):
            self.collect(spec)
        (run / 'task.json').write_bytes(original)
        state = reporter.read(run / 'state.json')
        state['contract_sha256'] = 'forged'
        self.put(run / 'state.json', state)
        with self.assertRaisesRegex(ValueError, 'state'):
            self.collect(spec)

    def test_different_model_is_rejected(self):
        _, _, spec, _ = self.cohort(model='foreign-model')
        with self.assertRaisesRegex(ValueError, '不同模型'):
            self.collect(spec)

    def test_nonmeasured_or_nonformal_cohort_is_rejected(self):
        run, task, spec, _ = self.cohort()
        for field, value in [('mode', 'replay'), ('mode', 'synthetic'), ('purpose', 'diagnostic'), ('workflow', 'day0')]:
            with self.subTest(field=field, value=value):
                changed = {**task, field: value}
                self.put(run / 'task.json', changed)
                spec['task_sha256'] = reporter.sha(run / 'task.json')
                with self.assertRaises(ValueError):
                    self.collect(spec)

    def test_frozen_manifest_search_profile_and_payload_drift_are_rejected(self):
        run, task, spec, _ = self.cohort()
        case = reporter.read(Path(task['dataset_manifest']))['cases'][0]
        paths = [Path(task['dataset_manifest']), Path(task['search_contract']), run / 'profile.json', run / case['file']]
        for path in paths:
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.write_bytes(original + b' ')
                with self.assertRaisesRegex(ValueError, '摘要'):
                    self.collect(spec)
                path.write_bytes(original)

    def test_each_raw_identity_field_and_optional_direct_identity_is_checked(self):
        run, _, spec, trial = self.cohort()
        original = copy.deepcopy(trial)
        record = next(iter(trial['cases'].values()))
        raw = run / record['directory'] / 'requests.jsonl'
        raw_bytes = raw.read_bytes()
        for field in ['run_id', 'contract_sha256', 'trial_id', 'candidate_id', 'group', 'deployment_id',
                      'source_sha256', 'model_revision', 'workload_sha256', 'protocol', 'payload_sha256']:
            with self.subTest(field=field):
                raw.write_bytes(raw_bytes)
                trial = copy.deepcopy(original)
                self.rewrite_raw(run, trial, lambda rows: rows[0].update({field: 'forged'}))
                with self.assertRaisesRegex(ValueError, '身份链'):
                    self.collect(spec)

    def test_missing_messages_protocol_is_rejected(self):
        run, _, spec, trial = self.cohort()
        self.rewrite_raw(run, trial, lambda rows: rows[0].pop('protocol'))
        with self.assertRaisesRegex(ValueError, '身份链'):
            self.collect(spec)

    def test_legacy_completions_without_raw_protocol_is_supported(self):
        run, _, spec, trial = self.cohort(protocol='openai_completions_v1', legacy_manifest=True)
        self.rewrite_raw(run, trial, lambda rows: [row.pop('protocol') for row in rows])
        event = next(e for e in self.collect(spec)['events'].values() if e['kind'] == 'search')
        self.assertEqual(event['protocol'], 'openai_completions_v1')

    def test_deployment_receipt_must_match_actual_timing_runtime(self):
        run, _, spec, trial = self.cohort()
        path = run / trial['directory'] / 'benchmark_deploy/result.json'
        receipt = reporter.read(path)
        receipt['identity']['run_id'] = 'foreign'
        self.put(path, receipt)
        with self.assertRaisesRegex(ValueError, '唯一同部署'):
            self.collect(spec)

    def test_duplicate_timing_receipt_is_rejected(self):
        run, _, spec, trial = self.cohort()
        path = run / trial['directory']
        self.put(path / 'deploy/result.json', reporter.read(path / 'benchmark_deploy/result.json'))
        with self.assertRaisesRegex(ValueError, '唯一同部署'):
            self.collect(spec)

    def test_gpu_runtime_drift_is_rejected(self):
        run, _, spec, trial = self.cohort()
        trial['deployment']['gpu_uuids'] = ['foreign-a', 'foreign-b']
        self.put(run / 'search_state.json', dict(trials=[trial]))
        with self.assertRaisesRegex(ValueError, 'GPU'):
            self.collect(spec)

    def test_foreign_case_directory_is_rejected(self):
        run, _, spec, trial = self.cohort()
        next(iter(trial['cases'].values()))['directory'] = str(self.root / 'run/steps/benchmark/case')
        self.put(run / 'search_state.json', dict(trials=[trial]))
        with self.assertRaisesRegex(ValueError, '实际运行目录'):
            self.collect(spec)

    def test_duplicate_trials_or_cohorts_are_rejected(self):
        run, _, spec, trial = self.cohort()
        self.put(run / 'search_state.json', dict(trials=[trial, trial]))
        with self.assertRaisesRegex(ValueError, '重复候选'):
            self.collect(spec)
        self.put(run / 'search_state.json', dict(trials=[trial]))
        with self.assertRaisesRegex(ValueError, '重复登记'):
            self.collect(spec, spec)

    def test_two_same_label_workloads_have_independent_tables_and_curves(self):
        _, _, first, _ = self.cohort()
        _, _, second, _ = self.cohort(name='second')
        data = self.collect(first, second)
        doc, _ = reporter.build(self.report, data, set(data['events']), reporter.EXPECTED_HEADERS)
        self.assertEqual(len(doc.figures), 6)
        self.assertEqual(len(data['events']), 3)
        self.assertEqual(len({c['id'] for c in data['search_cohorts']}), 2)
        self.assertEqual(len(data['measurement_bindings']['benchmark']), 1)

    def test_failed_trial_without_cases_remains_metadata_and_not_model_pass(self):
        run, _, spec, trial = self.cohort()
        failed = dict(candidate_id='baseline', group=1, directory='steps/search/group-1-baseline',
            status='FAILED', cleaned=True, cases={}, error='fixture deployment failure')
        self.put(run / 'search_state.json', dict(trials=[trial, failed]))
        data = self.collect(spec)
        self.assertEqual(data['search_cohorts'][0]['trials'][1]['errors'], 'fixture deployment failure')
        self.assertFalse(data['accepted'])
        self.assertEqual(len(data['events']), 2)

    def test_cached_payload_is_rehashed_before_reuse(self):
        run, task, spec, _ = self.cohort()
        self.collect(spec)
        case = reporter.read(Path(task['dataset_manifest']))['cases'][0]
        path = run / case['file']
        path.write_text(path.read_text() + ' ')
        with self.assertRaisesRegex(ValueError, 'payload摘要'):
            self.collect(spec)

    def test_day0_report_cannot_register_search_cohort(self):
        _, _, spec, _ = self.cohort()
        with self.assertRaisesRegex(ValueError, '仅适用于Best'):
            reporter.collect(self.root, {**self.report, 'workflow': 'day0', 'sources': [], 'search_cohorts': [spec]})

    def test_source_search_and_cohort_cannot_double_count_same_run(self):
        _, _, spec, _ = self.cohort()
        report = {**self.report, 'sources': [dict(run_dir=spec['run_dir'], scopes=['search'])],
                  'search_cohorts': [spec]}
        with self.assertRaisesRegex(ValueError, '重复登记'):
            reporter.collect(self.root, report)

    def test_unknown_candidate_is_rejected(self):
        run, _, spec, trial = self.cohort()
        trial['candidate_id'] = 'foreign'
        self.put(run / 'search_state.json', dict(trials=[trial]))
        with self.assertRaisesRegex(ValueError, '未知'):
            self.collect(spec)

    def test_cohort_metadata_and_original_speed_headers_are_exported(self):
        _, _, spec, _ = self.cohort()
        report = {**self.report, 'search_cohorts': [spec]}
        data = reporter.collect(self.root, report)
        result = reporter.generate(self.config(report), [data], set(data['events']), ['fixture'])
        evidence = reporter.read(self.root / result[0]['generation'] / 'evidence.json')
        self.assertEqual(evidence['search_cohorts'], data['search_cohorts'])
        text = (self.root / 'reports/day0.md').read_text()
        for headers in reporter.EXPECTED_HEADERS:
            self.assertIn('| ' + ' | '.join(headers) + ' |', text)
        self.assertIn('4.1 指标与响应要求', text)
        self.assertIn('4.2 前缀目标0%', text)


if __name__ == '__main__':
    unittest.main()
