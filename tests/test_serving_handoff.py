"""CPU归档交接回归；HTTP原件来自明确标注的synthetic fixture，不启动模型。"""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import test_serving_search as search_fixture
from kseo.serving_evaluator import audit_search
from kseo.serving_handoff import checked, configuration_signature
from kseo.serving_search import Search
from kseo.serving_verification import worker_argv_digest
from kseo.util import KSEOError, digest, file_digest, read_json, write_json
from kseo.workflows.serving import ServingRunner


def asset(path):
    return dict(path=str(path.resolve()), sha256=file_digest(path))


class ArchivedReviewTests(unittest.TestCase):
    def fixture(self, root):
        original = root/'original'
        original.mkdir()
        config, task, result = search_fixture.SearchTests().fixture(original)
        config['require_post_measurement_review'] = True
        review = dict(kind='measured_review', identity=result['identity'],
                      measurements_sha256=digest(dict(identity=result['identity'], config_sha256=digest(config),
                                                       candidates=result['candidates'])),
                      decision='accept_cohort', unresolved_high_value=[],
                      rationale='CPU synthetic archive only', directions=['synthetic fixture'])
        path = root/'external-review.json'
        write_json(path, review)
        selection = root/'external-selection.json'
        write_json(selection, read_json(original/'search_selection.json'))
        evidence = dict(review=asset(path), selection=asset(selection))
        result['terminal_review'] = {**review, 'evidence': evidence['review']}
        return original, config, task, result, evidence

    def test_external_review_requires_explicit_sha_bound_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, config, task, result, evidence = self.fixture(Path(tmp))
            self.assertFalse(audit_search(root, config, task, result)['passed'])
            before = {str(p): file_digest(p) for p in root.rglob('*') if p.is_file()}
            audited = audit_search(root, config, task, result, archive_evidence=evidence)
            self.assertTrue(audited['passed'], audited['issues'])
            self.assertEqual(before, {str(p): file_digest(p) for p in root.rglob('*') if p.is_file()})

    def test_external_selection_does_not_bypass_raw_recomputation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, config, task, result, evidence = self.fixture(Path(tmp))
            target = root/result['candidates'][1]['trials'][0]['cases']['64k']['directory']/'requests.jsonl'
            rows = [json.loads(line) for line in target.read_text().splitlines()]
            rows[0]['output_tokens'] = 1
            target.write_text(''.join(json.dumps(r)+'\n' for r in rows))
            self.assertFalse(audit_search(root, config, task, result, archive_evidence=evidence)['passed'])

    def test_review_or_selection_changed_after_freeze_is_rejected(self):
        for key in ('review', 'selection'):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                root, config, task, result, evidence = self.fixture(Path(tmp))
                path = Path(evidence[key]['path'])
                path.write_text(path.read_text()+'\n')
                with self.assertRaisesRegex(ValueError, 'asset changed'):
                    audit_search(root, config, task, result, archive_evidence=evidence)

    def test_same_bytes_at_unbound_review_path_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, config, task, result, evidence = self.fixture(Path(tmp))
            clone = Path(tmp)/'clone.json'
            clone.write_bytes(Path(evidence['review']['path']).read_bytes())
            result['terminal_review']['evidence'] = asset(clone)
            result_audit = audit_search(root, config, task, result, archive_evidence=evidence)
            self.assertIn('post_measurement_review', result_audit['issues'])


class ConfigurationSignatureTests(unittest.TestCase):
    def profile(self, root, source, extra=None):
        root.mkdir(parents=True)
        group = root/'group.json'
        args = ['python3', '-m', 'vllm.entrypoints.openai.api_server', '--model', '/synthetic/model',
                '--tensor-parallel-size', '4', '--port', '28000'] + (extra or [])
        write_json(group, dict(components=[dict(name='vllm', argv=args,
                                                env=dict(PYTHONPATH=str(source/'src')))]))
        backend = ['python3', '-m', 'kseo.serving_group', '--config', str(group)]
        profile = root/'platform.json'
        write_json(profile, dict(resources=dict(gpu_count=8), backend=dict(argv=backend),
                                 frontend=dict(base_url='http://localhost:28001'),
                                 benchmark_cache_start=dict(mode='owned_volatile_group', storage='volatile_only',
                                                            group_sha256=file_digest(group),
                                                            backend_argv_sha256=worker_argv_digest(backend),
                                                            cache_components=dict(gpu=['vllm']))))
        task = dict(source_dir=str(source), search_contract=str(root/'dispatch.json'),
                    assets=dict(group=asset(group), platform=asset(profile)))
        return task, profile

    def test_new_roots_keep_deployment_parameters_but_not_performance_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, p1 = self.profile(root/'old', root/'source1')
            new, p2 = self.profile(root/'new', root/'source2')
            self.assertEqual(configuration_signature(old, p1), configuration_signature(new, p2))

    def test_native_parallel_flag_change_is_not_a_path_only_promotion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, p1 = self.profile(root/'old', root/'source1')
            new, p2 = self.profile(root/'new', root/'source2', ['--enable-expert-parallel'])
            self.assertNotEqual(configuration_signature(old, p1), configuration_signature(new, p2))

    def test_unfrozen_group_and_source_asset_drift_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            task, profile = self.profile(Path(tmp)/'profile', Path(tmp)/'source')
            task['assets'].pop('group')
            with self.assertRaisesRegex(KSEOError, '父合同冻结'):
                configuration_signature(task, profile)
            frozen = asset(profile)
            profile.write_text(profile.read_text()+'\n')
            with self.assertRaises(KSEOError): checked(frozen)


class FinalImportTests(unittest.TestCase):
    def runner(self, root):
        runner = object.__new__(ServingRunner)
        runner.root = root
        runner.config = dict(source_dir=str(root), inputs=dict(model_revision='m', workload_sha256='w'),
                             adapters={}, final_handoff_asset='handoff', baseline_bundle=str(root/'baseline.json'))
        write_json(root/'baseline.json', dict(status='COMPLETED', independent_audit=dict(passed=True),
                                              identity=dict(model_revision='m', workload_sha256='w')))
        runner.state = dict(results={}, case_results={})
        runner.save = Mock()
        runner.event = Mock()
        return runner

    def audit(self):
        return dict(kind='measured_evidence_reuse', role='evaluator', passed=True,
                    inference_requests_in_this_step=0, final_model_acceptance=False,
                    final_candidate_id='baseline', final_platform_config='/synthetic/profile.json',
                    final_platform_sha256='a'*64, original_candidate_id='native-choice',
                    source_identity=dict(run_id='old-synthetic'))

    def execute(self, proof):
        def child(spec, directory, *args, **kwargs):
            self.assertIn('kseo.serving_handoff', spec['command'])
            write_json(directory/'audit.json', proof)
        return child

    def test_import_never_launches_trials_or_injects_old_current_measurements(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = self.runner(Path(tmp))
            runner._adapter = Mock(side_effect=AssertionError('no search or deployment adapter'))
            with patch('kseo.workflows.serving.execute', side_effect=self.execute(self.audit())):
                self.assertTrue(runner._search())
            runner._adapter.assert_not_called()
            self.assertNotIn('search', runner.state['results'])
            self.assertEqual(runner.state['case_results'], {})
            self.assertEqual(runner.state['best']['original_candidate_id'], 'native-choice')
            self.assertEqual(read_json(runner.root/'search_selection.json')['candidate_id'], 'baseline')

    def test_child_cannot_claim_new_model_acceptance_or_inference_credit(self):
        for key, value in [('final_model_acceptance', True), ('inference_requests_in_this_step', 1),
                           ('role', 'developer'), ('kind', 'measured')]:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                runner = self.runner(Path(tmp))
                proof = {**self.audit(), key: value}
                with patch('kseo.workflows.serving.execute', side_effect=self.execute(proof)):
                    with self.assertRaises(KSEOError): runner._search()
                self.assertFalse((runner.root/'search_selection.json').exists())

    def test_existing_different_selection_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = self.runner(Path(tmp))
            path = runner.root/'search_selection.json'
            write_json(path, dict(candidate_id='different'))
            before = path.read_bytes()
            with patch('kseo.workflows.serving.execute', side_effect=self.execute(self.audit())):
                with self.assertRaisesRegex(KSEOError, '选择已经变化'): runner._search()
            self.assertEqual(path.read_bytes(), before)

    def test_final_dispatch_cannot_accidentally_start_search(self):
        search = object.__new__(Search)
        search.config = dict(execution_phase='final_validation')
        with self.assertRaisesRegex(KSEOError, '不重新发起搜索'): search.run()

    def test_normal_resume_refreshes_paused_search_instead_of_reusing_stale_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = self.runner(Path(tmp))
            runner.config.pop('final_handoff_asset')
            runner.config['adapters']['search'] = dict(command=['synthetic'])
            runner.state['results']['search'] = dict(paused=True, boundary='post_measurement_review')
            runner._adapter = Mock(return_value=dict(paused=True, boundary='controlled_pause'))
            self.assertFalse(runner._search())
            runner._adapter.assert_called_once_with('search')


if __name__ == '__main__':
    unittest.main()
