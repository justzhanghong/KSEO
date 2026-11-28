"""CPU synthetic HTTP/usage原件复算；历史和当前速度分账，不占用GPU。"""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import test_serving_search as search_fixture
from kseo.serving_measure import summarize
from kseo.serving_preserved_performance import benchmark_scope, audit_preserved_matrix
from kseo.util import KSEOError, digest, file_digest, read_json, write_json
from kseo.workflows.serving import ServingRunner


def asset(path):
    return dict(path=str(path.resolve()), sha256=file_digest(path))


class PreservedPerformanceTests(unittest.TestCase):
    def fixture(self, root):
        seed = root/'seed'
        seed.mkdir()
        _, seed_task, measured = search_fixture.SearchTests().fixture(seed)
        cases = []
        for original in read_json(Path(seed_task['dataset_manifest']))['cases']:
            for ratio in (0, .8, .95):
                case = {**original, 'id': original['id']+'-p'+str(ratio), 'shared_prefix_ratio': ratio,
                        'file': str(seed/original['file'])}
                cases.append(case)
        data = dict(cases=cases)
        manifest = root/'manifest.json'
        write_json(manifest, data)
        inputs = dict(model='synthetic', model_revision='a'*64, workload_sha256=file_digest(manifest),
                      source_sha256='b'*64, image='synthetic@sha256:'+'c'*64)
        original_root = root/'original'
        original_root.mkdir()
        original_task = dict(inputs=inputs, dataset_manifest=str(manifest), resources=dict(gpu_count=2))
        write_json(original_root/'task.json', original_task)
        trial = measured['candidates'][0]['trials'][0]
        records = {}
        for case in cases:
            directory = original_root/case['id']
            directory.mkdir()
            seed_dir = seed/trial['cases'][case['id'].split('-')[0]]['directory']
            rows = [json.loads(line) for line in (seed_dir/'requests.jsonl').read_text().splitlines()]
            for row in rows:
                row.update(run_id='old-synthetic', contract_sha256=digest(original_task))
            raw = directory/'requests.jsonl'
            raw.write_text(''.join(json.dumps(row)+'\n' for row in rows))
            summary = summarize(rows, case, gpu_count=2)
            summary['raw_sha256'] = file_digest(raw)
            write_json(directory/'summary.json', summary)
            for name in ('metrics-before', 'metrics-after'):
                for suffix in ('.prom', '.json'):
                    (directory/(name+suffix)).write_bytes((seed_dir/(name+suffix)).read_bytes())
            records[case['id']] = dict(source_run='original', run_id='old-synthetic', inputs=inputs,
                                       contract_sha256=digest(original_task), case_spec_sha256=digest(case),
                                       gpu_count=2, raw_directory=str(directory.relative_to(root)),
                                       raw_sha256=file_digest(raw), summary_sha256=file_digest(directory/'summary.json'),
                                       summary=summary)
        bundle = root/'bundle.json'
        write_json(bundle, dict(kind='measured', status='VALID_EXISTING_PERFORMANCE', model_revision=inputs['model_revision'],
                                workload_sha256=inputs['workload_sha256'], cases=records))
        scope = root/'scope.json'
        write_json(scope, dict(schema='serving_final_benchmark_scope_v1',
                               evidence_mode='historical_matrix_with_current_revalidation',
                               workload_sha256=inputs['workload_sha256'], historical_root=str(root),
                               historical_bundle=asset(bundle), source_tasks=dict(original=asset(original_root/'task.json')),
                               fresh_case_ids=[c['id'] for c in cases]))
        task = dict(workflow='best', execution_phase='full', final_handoff_asset='handoff',
                    final_benchmark_scope_asset='scope', inputs={**inputs, 'source_sha256': 'd'*64},
                    resources=dict(gpu_count=8), assets=dict(scope=asset(scope)))
        return task, data, scope

    def update_scope(self, task, path, update):
        value = read_json(path)
        update(value)
        write_json(path, value)
        task['assets']['scope'] = asset(path)

    def test_actual_raw_recomputation_retains_original_gpu_and_code_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            task, data, _ = self.fixture(Path(tmp))
            audited = audit_preserved_matrix(task, data)
            self.assertEqual(audited['historical_requests'], 12)
            self.assertFalse(audited['current_model_performance_accepted'])
            self.assertEqual(audited['inference_requests_in_this_step'], 0)
            self.assertEqual({row['statistics']['gpu_count'] for row in audited['historical_rows']}, {2})
            self.assertEqual({row['original_inputs']['source_sha256'] for row in audited['historical_rows']}, {'b'*64})
            self.assertEqual(task['resources']['gpu_count'], 8)

    def test_missing_128k_cache_ratio_or_duplicate_fresh_case_is_rejected(self):
        for mode in ('coverage', 'duplicate'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                task, data, scope = self.fixture(Path(tmp))
                def mutate(value):
                    if mode == 'coverage': value['fresh_case_ids'].pop()
                    else: value['fresh_case_ids'].append(value['fresh_case_ids'][0])
                self.update_scope(task, scope, mutate)
                with self.assertRaises(KSEOError): benchmark_scope(task, data)

    def test_no_explicit_scope_keeps_all_legal_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            task, data, _ = self.fixture(Path(tmp))
            task.pop('final_benchmark_scope_asset')
            data['cases'].append(dict(id='unsupported', capability='UNSUPPORTED'))
            ids, scope = benchmark_scope(task, data)
            self.assertEqual(set(ids), {c['id'] for c in data['cases'][:-1]})
            self.assertIsNone(scope)

    def test_unknown_original_source_and_changed_model_are_rejected(self):
        for mode in ('source', 'model'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                task, data, scope = self.fixture(Path(tmp))
                if mode == 'source': self.update_scope(task, scope, lambda value: value['source_tasks'].clear())
                else: task['inputs']['model_revision'] = '0'*64
                with self.assertRaises(KSEOError): audit_preserved_matrix(task, data)

    def test_new_bundle_cannot_replace_original_gpu_denominator(self):
        with tempfile.TemporaryDirectory() as tmp:
            task, data, scope = self.fixture(Path(tmp))
            bundle = Path(tmp)/'bundle.json'
            value = read_json(bundle)
            next(iter(value['cases'].values()))['gpu_count'] = 8
            write_json(bundle, value)
            self.update_scope(task, scope, lambda value: value.update(historical_bundle=asset(bundle)))
            with self.assertRaisesRegex(KSEOError, '原任务的实际GPU分母'):
                audit_preserved_matrix(task, data)

    def test_raw_tampering_and_original_task_drift_cannot_reuse_old_pass(self):
        for mode in ('raw', 'task'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                task, data, _ = self.fixture(root)
                target = root/'original'/'task.json' if mode == 'task' else next((root/'original').glob('*/requests.jsonl'))
                target.write_text(target.read_text()+'\n')
                with self.assertRaises(KSEOError): audit_preserved_matrix(task, data)

    def test_missing_handoff_and_day0_cannot_silently_reduce_current_matrix(self):
        for mode in ('day0', 'handoff'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                task, data, _ = self.fixture(Path(tmp))
                if mode == 'day0': task['workflow'] = 'day0'
                else: task.pop('final_handoff_asset')
                with self.assertRaises(KSEOError): benchmark_scope(task, data)

    def test_workflow_preserves_audit_separately_from_current_case_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task, data, _ = self.fixture(root)
            proof = audit_preserved_matrix(task, data)
            runner = object.__new__(ServingRunner)
            runner.root = root
            runner.config = {**task, 'source_dir': str(root)}
            runner.state = dict(case_results=dict(benchmark={}))
            runner.save = Mock()
            runner.event = Mock()
            def child(spec, directory, *args, **kwargs):
                self.assertIn('kseo.serving_preserved_performance', spec['command'])
                write_json(directory/'audit.json', proof)
            with patch('kseo.workflows.serving.execute', side_effect=child): runner._preserve_performance()
            self.assertEqual(runner.state['case_results'], dict(benchmark={}))
            self.assertEqual(runner.state['preserved_performance']['audit']['historical_cases'], 6)


if __name__ == '__main__':
    unittest.main()
