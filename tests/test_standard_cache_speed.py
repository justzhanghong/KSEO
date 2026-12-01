import copy
import json
from pathlib import Path
import tempfile
import unittest

from kseo import serving_business as b
from kseo.util import KSEOError, digest, file_digest


class StandardCacheSpeedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.contract = json.loads((Path(__file__).resolve().parents[1] /
                                    'examples/service-acceptance.json').read_text())
        self.identity = dict(deployment_id='synthetic-unit-test', model_revision='a'*64,
                             source_sha256='b'*64, image='test@sha256:'+'c'*64,
                             effective_config_sha256='d'*64, gpu_uuids=['GPU-test'])
        self.proof = self.root/'unit-fixture-proof'
        self.proof.write_text('Synthetic CPU fixture, no model validation credit')

    def record(self, path):
        return dict(path=path.name, sha256=file_digest(path))

    def fixture(self):
        cases = []
        for c in self.contract['standard_cache_speed']['concurrencies']:
            for ratio in [0, .8, .95]:
                rows = [dict(id=str(j), identity=self.identity, status='success',
                             start_seconds=(j//c)*8, end_seconds=(j//c+1)*8,
                             e2e_seconds=8, ttft_seconds=1, input_tokens=100000,
                             output_budget=768, output_tokens=768,
                             cache_read_tokens=int(100000*ratio), tokenizer_verified=True)
                        for j in range(3*c)]
                path = self.root/f'{c}-{ratio}.jsonl'
                path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
                cases.append(dict(concurrency=c, target_cache_hit_ratio=ratio,
                                  requests=self.record(path), evidence=[self.record(self.proof)],
                                  gateway_topology_verified=True,
                                  all_members_cache_reset_verified=True, warmup_excluded=True))
        return dict(role='evaluator', kind='measured', identity=copy.deepcopy(self.identity), cases=cases)

    def audit(self, receipt):
        path = self.root/'receipt.json'
        path.write_text(json.dumps(receipt))
        return b.audit_standard_cache(self.contract, self.record(path), self.root, self.identity)

    def mutate_rows(self, case, operation):
        path = self.root/case['requests']['path']
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        operation(rows)
        path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
        case['requests'] = self.record(path)

    def test_six_gateway_cases_use_783_and_1053_samples(self):
        result = self.audit(self.fixture())
        self.assertEqual(result['verdict'], '通过')
        self.assertEqual({c['statistics']['sent'] for c in result['cases']}, {783, 1053})
        self.assertFalse(result['replaces_900s_standard'])

    def test_missing_or_duplicate_cache_points_are_rejected(self):
        receipt = self.fixture()
        receipt['cases'].pop()
        with self.assertRaises(KSEOError): self.audit(receipt)
        receipt = self.fixture()
        receipt['cases'][-1] = copy.deepcopy(receipt['cases'][0])
        with self.assertRaises(KSEOError): self.audit(receipt)

    def test_zero_cache_is_exact_even_with_nonzero_block_tolerance(self):
        receipt = self.fixture()
        self.mutate_rows(receipt['cases'][0], lambda rows: rows[0].update(cache_read_tokens=1))
        self.assertEqual(self.audit(receipt)['verdict'], '证据不足')

    def test_per_request_hit_and_original_output_are_required(self):
        for mutation in [lambda rows: rows[0].update(cache_read_tokens=70000),
                         lambda rows: rows[0].update(output_tokens=256),
                         lambda rows: rows[0].update(output_budget=256),
                         lambda rows: rows.pop()]:
            receipt = self.fixture()
            self.mutate_rows(receipt['cases'][1], mutation)
            self.assertEqual(self.audit(receipt)['verdict'], '证据不足')

    def test_cannot_count_warmup_or_single_member_as_whole_gateway(self):
        for flag in ['warmup_excluded', 'gateway_topology_verified', 'all_members_cache_reset_verified']:
            receipt = self.fixture()
            receipt['cases'][0][flag] = False
            self.assertEqual(self.audit(receipt)['verdict'], '证据不足')

    def test_evidence_hash_and_identity_are_checked(self):
        receipt = self.fixture()
        receipt['identity']['deployment_id'] = 'foreign'
        with self.assertRaises(KSEOError): self.audit(receipt)
        receipt = self.fixture()
        receipt['cases'][0]['evidence'][0]['sha256'] = '0'*64
        with self.assertRaises(KSEOError): self.audit(receipt)

    def test_speed_coverage_and_slo_are_separate(self):
        receipt = self.fixture()
        def slow(rows):
            for r in rows:
                r.update(start_seconds=int(r['id'])//261*60, end_seconds=(int(r['id'])//261+1)*60,
                         e2e_seconds=60, ttft_seconds=15)
        self.mutate_rows(receipt['cases'][0], slow)
        result = self.audit(receipt)
        self.assertEqual(result['verdict'], '通过')
        self.assertFalse(result['cases'][0]['slo_passed'])

    def test_contract_omission_is_visible_in_business_audit(self):
        bundle = dict(schema='service_acceptance_evidence_v1', contract_sha256=digest(self.contract),
                      identity=self.identity, areas={})
        result = b.audit_bundle(self.contract, bundle, self.root, expected_identity=self.identity)
        self.assertEqual(result['areas']['standard_load']['cache_speed']['verdict'], '证据不足')
        self.assertEqual(result['production_verdict'], '证据不足')
        for changes in [dict(cache_hit_ratios=[0,.95]), dict(requests_per_concurrency=10),
                        dict(input_tokens=99885), dict(cache_hit_tolerance_tokens=100000)]:
            contract = copy.deepcopy(self.contract)
            contract['standard_cache_speed'].update(changes)
            with self.assertRaises(KSEOError): b.validate_contract(contract)


if __name__ == '__main__':
    unittest.main()
