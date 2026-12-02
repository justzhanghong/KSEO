import copy
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from kseo import serving_business as b
from kseo.util import KSEOError, digest, file_digest

class BusinessAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        example=Path(__file__).resolve().parents[1]/'examples/service-acceptance.json'
        self.contract=json.loads(example.read_text())
        self.identity=dict(deployment_id='owned-model',model_revision='a'*64,source_sha256='b'*64,
            image='example@sha256:'+'c'*64,effective_config_sha256='d'*64,gpu_uuids=['GPU-owned'])
    def raw(self, rows):
        path=self.root/'requests.jsonl';path.write_text(''.join(json.dumps(x)+'\n' for x in rows));return path
    def row(self, **extra):
        return dict(id='one',status='success',start_seconds=0,end_seconds=8,e2e_seconds=8,
            ttft_seconds=1,input_tokens=100000,output_tokens=768,cache_read_tokens=50000,tokenizer_verified=True,**extra)
    def bundle(self):
        return dict(schema='service_acceptance_evidence_v1',contract_sha256=digest(self.contract),identity=self.identity,areas={})
    def test_missing_all_evidence_is_insufficient_and_does_not_approve(self):
        result=b.audit_bundle(self.contract,self.bundle(),self.root)
        self.assertEqual(result['production_verdict'],'证据不足')
        self.assertEqual(len(result['areas']),11)
        self.assertTrue(result['technical_acceptance_unchanged'])
    def test_foreign_deployment_cannot_supply_current_workflow_business_evidence(self):
        expected=copy.deepcopy(self.identity);expected['deployment_id']='another-service'
        with self.assertRaises(KSEOError):b.audit_bundle(self.contract,self.bundle(),self.root,expected_identity=expected)
        result=b.audit_bundle(self.contract,self.bundle(),self.root,expected_identity=self.identity)
        self.assertTrue(result['parent_deployment_identity_verified'])
        self.assertEqual(result['production_verdict'],'证据不足')
    def test_per_request_identity_must_match_parent_service(self):
        row=self.row();row['identity']={**self.identity,'deployment_id':'another-service'}
        with self.assertRaises(KSEOError):b.requests_summary(self.raw([row]),self.contract,expected_identity=self.identity)
    def test_contract_rejects_missing_requirements_and_impossible_context(self):
        for mutate in [lambda c:c['required_areas'].pop(),lambda c:c['protocol_cases'].pop(),
                       lambda c:c['standard'].update(context_tokens=100000),lambda c:c.update(percentiles_are_gates=True)]:
            c=copy.deepcopy(self.contract);mutate(c)
            with self.assertRaises(KSEOError):b.validate_contract(c)
    def test_exact_standard_tokens_and_request_tpot(self):
        result=b.requests_summary(self.raw([self.row()]),self.contract,standard=True)
        self.assertTrue(result['thresholds_passed']);self.assertEqual(result['fixed_length_success'],1)
        self.assertAlmostEqual(result['statistics']['tpot_ms']['mean'],7000/767)
        self.assertEqual(result['cache_hit_ratio_total'],.5)
        row=self.row();row['output_tokens']=256
        result=b.requests_summary(self.raw([row]),self.contract,standard=True)
        self.assertFalse(result['thresholds_passed'])
    def test_cancel_and_timeout_remain_in_denominator(self):
        bad=dict(id='two',status='timeout',start_seconds=1,end_seconds=10)
        result=b.requests_summary(self.raw([self.row(),bad]),self.contract)
        self.assertEqual(result['denominator'],2);self.assertEqual(result['success_rate'],.5)
        self.assertEqual(result['peak_inflight'],2)
        self.assertEqual(result['input_buckets'][3]['ttft_p90'],None)
    def test_reference_only_ttft_requires_an_actual_cold_c261_standard_case(self):
        self.contract['standard']['concurrency'] = 261
        rows = [{**self.row(), 'id': str(i), 'ttft_seconds': 12, 'e2e_seconds': 20,
                 'end_seconds': 20, 'cache_read_tokens': 0} for i in range(261)]
        def summarize(rows, **options):
            return b.requests_summary(self.raw(rows), self.contract, standard=True, **options)
        self.assertFalse(summarize(rows)['thresholds_passed'])
        self.contract['thresholds']['cold_c261_ttft_reference_only'] = True
        cold = summarize(rows)
        self.assertTrue(cold['thresholds_passed'])
        self.assertFalse(cold['ttft_mean_enforced'])
        self.assertFalse(cold['ttft_mean_meets_reference'])
        self.assertEqual(cold['statistics']['ttft_seconds']['mean'], 12)
        self.assertFalse(summarize(rows[:-1])['thresholds_passed'])
        c351 = [{**rows[0], 'id': str(i)} for i in range(351)]
        self.assertFalse(summarize(c351, target_concurrency=351)['thresholds_passed'])
        self.assertFalse(summarize(rows, target_concurrency=351)['thresholds_passed'])
        self.assertFalse(summarize([{**rows[0], 'cache_read_tokens': 1}, *rows[1:]])['thresholds_passed'])
        slow = [{**row, 'end_seconds': 52, 'e2e_seconds': 52} for row in rows]
        self.assertFalse(summarize(slow)['thresholds_passed'])
        self.contract['thresholds']['cold_c261_tpot_reference_only'] = True
        cold_slow = summarize(slow)
        self.assertTrue(cold_slow['thresholds_passed'])
        self.assertFalse(cold_slow['tpot_mean_enforced'])
        self.assertFalse(cold_slow['tpot_mean_meets_reference'])
        self.assertGreater(cold_slow['statistics']['tpot_ms']['mean'], 50)
        self.assertFalse(summarize(slow, target_concurrency=351)['thresholds_passed'])
        self.assertFalse(summarize([{**slow[0], 'cache_read_tokens': 1}, *slow[1:]])['thresholds_passed'])
        timeout = {**slow[0], 'status': 'timeout'}
        self.assertFalse(summarize([timeout, *slow[1:]])['thresholds_passed'])
        self.contract['standard']['input_tokens'] = 99999
        other_shape = [{**row, 'input_tokens': 99999} for row in slow]
        self.assertTrue(summarize(other_shape)['tpot_mean_enforced'])
        self.assertFalse(summarize(other_shape)['thresholds_passed'])
    def test_only_proven_context_rejection_may_be_excluded(self):
        reject=dict(id='two',status='context_rejected',start_seconds=0,end_seconds=.1,http_status=400,
                    input_tokens=262144,output_budget=768,tokenizer_verified=True)
        body=json.dumps(dict(type='error',error=dict(type='invalid_request_error',code='context_length_exceeded',message='original budget too large'))).encode()
        reject.update(http_error_body_base64=base64.b64encode(body).decode(),http_error_body_sha256=hashlib.sha256(body).hexdigest(),http_error_content_type='application/json')
        result=b.requests_summary(self.raw([self.row(),reject]),self.contract)
        self.assertEqual(result['success_rate_all'],.5);self.assertEqual(result['success_rate'],1)
        reject['input_tokens']=100
        with self.assertRaises(KSEOError):b.requests_summary(self.raw([reject]),self.contract)
    def test_quantiles_and_short_output_exclusion(self):
        row=self.row();row['output_tokens']=1
        result=b.requests_summary(self.raw([row]),self.contract)
        self.assertIsNone(result['statistics']['tpot_ms']['mean'])
        self.assertEqual(result['tpot_excluded_short_output'],1)
        self.assertEqual(b.distribution([1,3])['p90'],2.8)
    def test_touching_request_boundaries_do_not_inflate_concurrency(self):
        first=self.row();second=self.row();second.update(id='two',start_seconds=8,end_seconds=16)
        self.assertEqual(b.requests_summary(self.raw([first,second]),self.contract)['peak_inflight'],1)
    def test_artifact_hash_and_identity_are_independent_gates(self):
        path=self.root/'receipt.json';path.write_text(json.dumps(dict(role='developer',kind='measured',identity=self.identity,status='通过')))
        bundle=self.bundle();bundle['areas']['deployment']=dict(path=path.name,sha256=file_digest(path))
        with self.assertRaises(KSEOError):b.audit_bundle(self.contract,bundle,self.root)
        bundle['areas']['deployment']['sha256']='0'*64
        with self.assertRaises(KSEOError):b.audit_bundle(self.contract,bundle,self.root)
        with self.assertRaises(KSEOError):b.artifact(self.root,dict(path='../outside',sha256='0'*64))
    def test_incomplete_protocol_cannot_be_marked_passed(self):
        proof=self.root/'proof';proof.write_text('native evidence')
        receipt=dict(role='evaluator',kind='measured',identity=self.identity,status='通过',
                     evidence=[dict(path='proof',sha256=file_digest(proof))],cases={'messages_sse':'通过'})
        path=self.root/'receipt.json';path.write_text(json.dumps(receipt))
        bundle=self.bundle();bundle['areas']['protocol']=dict(path=path.name,sha256=file_digest(path))
        with self.assertRaises(KSEOError):b.audit_bundle(self.contract,bundle,self.root)
    def test_runtime_contract_must_bind_business_adapter_and_frozen_asset(self):
        import importlib.util
        spec=importlib.util.spec_from_file_location('contract_fixture',Path(__file__).with_name('test_serving_workflow.py'))
        mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
        c=mod.ServingContractTests().contract();c['business_contract_asset']='business'
        from kseo.workflows.serving import validate_contract
        with self.assertRaises(KSEOError):validate_contract(c)
        p=self.root/'contract.json';p.write_text(json.dumps(self.contract))
        c['assets']['business']=dict(path=str(p),sha256=file_digest(p))
        c['adapters']['business_acceptance']=copy.deepcopy(c['adapters']['api'])
        with self.assertRaises(KSEOError):validate_contract(c)
        c['adapters']['launch_conclusion_tests']=copy.deepcopy(c['adapters']['api'])
        validate_contract(c)

if __name__=='__main__':unittest.main()
