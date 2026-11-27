import gzip,json,tempfile,unittest
from pathlib import Path
from kseo.serving_execution_policy import validate_representatives
from kseo.util import KSEOError,file_digest

class ExecutionPolicyTests(unittest.TestCase):
    def validate(self,root,n=98314,declared=None):
        p=root/'payload.gz'
        with gzip.open(p,'wt') as f:
            f.write(json.dumps(dict(input_tokens=n if declared is None else declared,payload=dict(prompt=[1]*n)))+'\n')
        case=dict(id='96k',body_tokens=98304,capability='SUPPORTED',requests=1,file=p.name,sha256=file_digest(p))
        config=dict(execution_phase='optimization',max_input_tokens=100000,final_selection=dict(case_id='96k'))
        return config,case
    def test_actual_full_input_including_template_is_bounded(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);cfg,case=self.validate(root)
            validate_representatives(cfg,[case],root)
            cfg,case=self.validate(root,100000);validate_representatives(cfg,[case],root)
            cfg,case=self.validate(root,100001)
            with self.assertRaises(KSEOError):validate_representatives(cfg,[case],root)
    def test_body_or_declared_length_cannot_hide_long_payload(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);cfg,case=self.validate(root,100001,98304)
            with self.assertRaises(KSEOError):validate_representatives(cfg,[case],root)
    def test_selection_must_use_measured_optimization_case(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);cfg,case=self.validate(root);cfg['final_selection']['case_id']='128k'
            with self.assertRaises(KSEOError):validate_representatives(cfg,[case],root)
    def test_legacy_contract_keeps_original_coverage(self):
        with self.assertRaises(KSEOError):validate_representatives({},[dict(capability='SUPPORTED',body_tokens=65536)],Path('.'))
        validate_representatives({},[dict(capability='SUPPORTED',body_tokens=n) for n in [65536,131072]],Path('.'))


class OptimizationOracleScopeTests(unittest.TestCase):
    def fixture(self, root, lengths=(65551, 98314)):
        cfg, case = ExecutionPolicyTests.validate(self, root)
        rows = [dict(request_id='probe-' + str(i), body_tokens=1,
                     payload=dict(prompt=[7] * n, max_tokens=1)) for i, n in enumerate(lengths)]
        dataset = root / 'oracle.jsonl.gz'
        with gzip.open(dataset, 'wt') as stream:
            for row in rows:
                stream.write(json.dumps(row) + '\n')
        contract = dict(dataset=str(dataset), dataset_sha256=file_digest(dataset),
                        samples=len(rows), cold_warm_responses=2 * len(rows))
        path = root / 'oracle-contract.json'
        path.write_text(json.dumps(contract))
        cfg['candidates'] = [dict(id='baseline', oracle=dict(argv=['external-evaluator']),
                                  oracle_contract=str(path), oracle_contract_sha256=file_digest(path))]
        from test_serving_api_input_scope import profile_fixture
        _, api_config = profile_fixture(root, 32)
        cfg['candidates'][0].update({key: api_config['candidates'][0][key] for key in ('platform_config','platform_sha256')})
        return cfg, case, dataset, contract, path

    def test_short_performance_and_short_oracle_are_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, case, *_ = self.fixture(root, (65551, 100000))
            validate_representatives(cfg, [case], root)

    def test_short_performance_cannot_hide_long_oracle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, case, *_ = self.fixture(root, (100001,))
            with self.assertRaisesRegex(KSEOError, 'oracle实际完整输入'):
                validate_representatives(cfg, [case], root)

    def test_long_oracle_is_rejected_before_any_trial(self):
        from unittest.mock import Mock
        from kseo.serving_search import Search
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, case, *_ = self.fixture(root, (131087,))
            cfg['representative_cases'] = [case['id']]
            search = Search.__new__(Search)
            search.config, search.data, search.dataset = cfg, dict(cases=[case]), root / 'manifest.json'
            search.trial = Mock()
            with self.assertRaisesRegex(KSEOError, 'oracle实际完整输入'):
                search.run()
            search.trial.assert_not_called()

    def test_oracle_dataset_and_contract_hashes_are_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, case, dataset, contract, path = self.fixture(root, (64,))
            dataset.write_bytes(b'changed')
            with self.assertRaisesRegex(KSEOError, 'oracle负载摘要'):
                validate_representatives(cfg, [case], root)
            path.write_text(json.dumps({**contract, 'samples': 99}))
            with self.assertRaisesRegex(KSEOError, 'oracle合同'):
                validate_representatives(cfg, [case], root)

    def test_oracle_sample_coverage_is_frozen(self):
        for lengths, samples, responses in [((), 0, 0), ((64,), 2, 4), ((64,), 1, 3)]:
            with self.subTest(lengths=lengths), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                cfg, case, _, contract, path = self.fixture(root, lengths)
                path.write_text(json.dumps({**contract, 'samples': samples, 'cold_warm_responses': responses}))
                cfg['candidates'][0]['oracle_contract_sha256'] = file_digest(path)
                with self.assertRaisesRegex(KSEOError, 'oracle样本数'):
                    validate_representatives(cfg, [case], root)

    def test_invalid_or_duplicate_oracle_payloads_are_rejected(self):
        for tokens, identifiers in [([True], ['a']), ([-1], ['a']), (['7'], ['a']), ([7], ['a', 'a'])]:
            with self.subTest(tokens=tokens, identifiers=identifiers), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                cfg, case, dataset, contract, path = self.fixture(root, (1,))
                with gzip.open(dataset, 'wt') as stream:
                    for key in identifiers:
                        stream.write(json.dumps(dict(request_id=key, payload=dict(prompt=tokens))) + '\n')
                contract.update(dataset_sha256=file_digest(dataset), samples=len(identifiers),
                                cold_warm_responses=2 * len(identifiers))
                path.write_text(json.dumps(contract))
                cfg['candidates'][0]['oracle_contract_sha256'] = file_digest(path)
                with self.assertRaises(KSEOError):
                    validate_representatives(cfg, [case], root)

    def test_legacy_history_keeps_its_original_long_oracle_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg, *_ = self.fixture(root, (131087,))
            cfg.pop('execution_phase')
            validate_representatives(cfg, [dict(capability='SUPPORTED', body_tokens=n)
                                           for n in (65536, 131072)], root)

    def test_independent_auditor_rejects_long_oracle_without_search_check(self):
        from unittest.mock import patch
        from kseo.serving_evaluator import audit_optimization_oracle_inputs
        for length in (65551, 100000, 100001):
            with self.subTest(length=length), tempfile.TemporaryDirectory() as directory:
                cfg, *_ = self.fixture(Path(directory), (length,))
                with patch('kseo.serving_execution_policy.validate_optimization_oracles') as search_check:
                    issues = audit_optimization_oracle_inputs(cfg)
                    search_check.assert_not_called()
                self.assertEqual(issues, [] if length <= 100000 else ['optimization_oracle_input:baseline'])

    def test_independent_auditor_checks_data_identity_and_keeps_legacy_scope(self):
        from kseo.serving_evaluator import audit_optimization_oracle_inputs
        with tempfile.TemporaryDirectory() as directory:
            cfg, _, dataset, _, _ = self.fixture(Path(directory), (64,))
            dataset.write_bytes(b'drift')
            self.assertEqual(audit_optimization_oracle_inputs(cfg), ['optimization_oracle_input:baseline'])
            cfg['execution_phase'] = 'legacy_full'
            self.assertEqual(audit_optimization_oracle_inputs(cfg), [])
