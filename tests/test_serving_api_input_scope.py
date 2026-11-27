"""CPU synthetic HTTP / 原始材料审计；无模型/GPU实测信用。"""
import copy
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kseo.serving_acceptance import Acceptance, audit_api, audit_context_budget, audit_input_scope
from kseo.serving_execution_policy import validate_api_input_scope, validate_optimization_api_inputs
from kseo.serving_platform import Platform, validate_acceptance_targets
from kseo.util import KSEOError, file_digest
import test_serving_gateway_recovery as recovery_fixture
import test_serving_context_budget_http as http_fixture


def profile_fixture(root,n=99999):
    payload=root/'probe.gz'
    with gzip.open(payload,'wt') as stream:stream.write(json.dumps(dict(payload=dict(prompt=[7]*n)))+'\n')
    api=dict(input_scope='optimization',max_generation_input_tokens=100000,context_length=262144,
             load_probe_prefix_ids=[9],base_url='http://fixture',model='mock')
    for name in ('short','long'):
        api[name+'_payload_file']=str(payload);api[name+'_payload_sha256']=file_digest(payload)
    path=root/'api.json';path.write_text(json.dumps(api))
    profile=root/'platform.json';profile.write_text(json.dumps(dict(api_acceptance_config=str(path),frontend=dict(base_url=api['base_url']))))
    candidate=dict(id='baseline',platform_config=str(profile),platform_sha256=file_digest(profile))
    return api,dict(execution_phase='optimization',candidates=[candidate])


class APIInputScopeTests(unittest.TestCase):
    def test_prefix_counts_and_native_context_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            api,config=profile_fixture(Path(directory))
            validate_api_input_scope(api,'optimization');validate_optimization_api_inputs(config)
            self.assertEqual(api['context_length'],262144)
            api['load_probe_prefix_ids']=[9,10]
            with self.assertRaises(KSEOError):validate_api_input_scope(api,'optimization')

    def test_frozen_data_identity_and_scope_are_mandatory(self):
        with tempfile.TemporaryDirectory() as directory:
            api,_=profile_fixture(Path(directory),8)
            for key,value in [('input_scope','full'),('max_generation_input_tokens',99999),('long_payload_sha256','0'*64)]:
                with self.subTest(key=key),self.assertRaises(KSEOError):validate_api_input_scope({**api,key:value},'optimization')
            validate_api_input_scope(dict(context_length=262144),'full')
            with self.assertRaises(KSEOError):validate_api_input_scope(api,'full')

    def test_full_deployment_rejects_optimization_scope_before_stop_or_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            api,_=profile_fixture(Path(directory),8)
            platform=Platform.__new__(Platform);platform.task=dict(execution_phase='full')
            path=Path(directory)/'api.json'
            platform.config=dict(api_acceptance_config=str(path),frontend=dict(base_url=api['base_url']))
            platform.stop_all=Mock();platform.queue=Mock()
            with self.assertRaises(KSEOError):platform.deploy()
            platform.stop_all.assert_not_called();platform.queue.assert_not_called()
            with self.assertRaises(KSEOError):validate_acceptance_targets(platform.config,api,expected_input_scope='full')

    def make_raw(self,directory):
        put=recovery_fixture.GatewayRecoveryTests().make_audit_fixture(directory);raw=directory/'api_raw'
        contract=json.loads((directory/'api_contract.json').read_text())
        contract.update(input_scope='optimization',max_generation_input_tokens=100000,
                        native_input_boundary_deferred=True,context_length=262144)
        (directory/'api_contract.json').write_text(json.dumps(contract))
        (directory/'api_input_config.json').write_text(json.dumps(dict(input_scope='optimization',max_generation_input_tokens=100000,model='mock')))
        def request(name,path,payload):
            (raw/(name+'.request.json')).write_text(json.dumps(payload))
            meta=json.loads((raw/(name+'.meta.json')).read_text());meta['path']=path
            (raw/(name+'.meta.json')).write_text(json.dumps(meta))
        for name in ('cold','warm','control','stream','invalid-model'):
            payload=dict(model='wrong' if name=='invalid-model' else 'mock',max_tokens=2,messages=[dict(role='user',content=name)])
            request(name,'/v1/messages',payload)
            put(name+'-input-tokenize',dict(input_tokens=10))
            request(name+'-input-tokenize','/v1/messages/count_tokens',{**payload,'model':'mock'})
        for name in ('request-limit','token-limit'):
            payload=dict(model='mock',prompt=[9]*10,max_tokens=20,stream=True,stream_options=dict(include_usage=True))
            cohort=json.loads((raw/(name+'.response')).read_text());put(name,{**cohort,'payload':payload})
            request(name,'/v1/completions',payload)
        for name in ('context-full','context-over','context-exact-budget'):
            for suffix in ('.request.json','.meta.json','.response'):(raw/(name+suffix)).unlink()
        request('context-budget-over','/v1/completions',dict(prompt=[7]*10,max_tokens=262135))
        put('context-valid-budget',dict(usage=dict(prompt_tokens=10,completion_tokens=2),choices=[dict(finish_reason='length')]))
        request('context-valid-budget','/v1/completions',dict(prompt=[7]*10,max_tokens=2))
        return put

    def test_optimization_audit_covers_all_protocol_gates_without_claiming_native_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);self.make_raw(root)
            result=audit_api(root)
            self.assertTrue(result['passed']);self.assertTrue(result['input_scope_verified'])
            self.assertEqual(len(result['checks']),11);self.assertTrue(result['native_input_boundary_deferred'])
            self.assertFalse(audit_input_scope(root,expected_scope='full'))
            self.assertTrue(audit_context_budget(root/'api_raw',json.loads((root/'api_contract.json').read_text())))

    def test_independent_audit_rejects_hidden_long_or_mismatched_request(self):
        for mutation in ('cohort','control_count','tokenize_request','missing_count','unrecorded_boundary','scope','budget_clipping'):
            with self.subTest(mutation=mutation),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);put=self.make_raw(root);raw=root/'api_raw'
                if mutation=='cohort':
                    path=raw/'token-limit.request.json';payload=json.loads(path.read_text());payload['prompt']=[7]*100001;path.write_text(json.dumps(payload))
                elif mutation=='control_count':put('control-input-tokenize',dict(input_tokens=100001))
                elif mutation=='tokenize_request':
                    path=raw/'warm-input-tokenize.request.json';payload=json.loads(path.read_text());payload['messages'][0]['content']='different';path.write_text(json.dumps(payload))
                elif mutation=='missing_count':(raw/'stream-input-tokenize.response').unlink()
                elif mutation=='unrecorded_boundary':
                    put('context-extra',{});(raw/'context-extra.request.json').write_text(json.dumps(dict(prompt=[7]*100001,max_tokens=2)))
                elif mutation=='scope':
                    path=root/'api_input_config.json';payload=json.loads(path.read_text());payload['input_scope']='full';path.write_text(json.dumps(payload))
                else:put('context-budget-over',dict(usage=dict(prompt_tokens=10,completion_tokens=2)))
                self.assertFalse(audit_api(root)['passed'])


class APIInputScopeHTTPTests(unittest.TestCase):
    setUp=http_fixture.ContextBudgetHTTPTests.setUp
    serve=http_fixture.ContextBudgetHTTPTests.serve
    def collector(self):
        out=Path(self.tmp.name)/'capture';out.mkdir()
        return Acceptance(dict(base_url=f'http://127.0.0.1:{self.backend.server_port}',model='mock',
            input_scope='optimization',max_generation_input_tokens=100000,context_length=262144,
            max_requests=4,max_reserved_tokens=1048576),out)

    def test_real_http_guard_blocks_long_token_input_before_post(self):
        collector=self.collector()
        with self.assertRaisesRegex(ValueError,'未发送生成请求'):
            collector.call('long','/v1/completions',dict(model='mock',prompt=[7]*100001,max_tokens=2))
        self.assertEqual(self.backend.requests,[])

    def test_real_http_guard_uses_messages_count_endpoint_before_generation(self):
        collector=self.collector();payload=dict(model='mock',max_tokens=2,messages=[dict(role='user',content='hello')])
        meta,_=collector.call('short','/v1/messages',payload)
        self.assertEqual(meta['status'],200)
        self.assertEqual([p for p,_ in self.backend.requests],['/v1/messages/count_tokens','/v1/messages'])
        self.assertEqual(json.loads((collector.raw/'short-input-tokenize.response').read_text())['input_tokens'],5)
        self.assertEqual(json.loads((collector.raw/'short.request.json').read_text()),payload)



class OptimizationAPIAuditorTests(unittest.TestCase):
    def test_evaluator_reads_complete_inputs_without_using_producer(self):
        from kseo.serving_evaluator import audit_optimization_api_inputs
        for length,expected in ((99999,[]),(100000,['optimization_api_input:baseline'])):
            with self.subTest(length=length),tempfile.TemporaryDirectory() as directory:
                _,config=profile_fixture(Path(directory),length)
                with patch('kseo.serving_execution_policy.validate_api_input_scope') as producer:
                    self.assertEqual(audit_optimization_api_inputs(config),expected)
                    producer.assert_not_called()

    def test_long_api_fails_search_before_deployment(self):
        from kseo.serving_search import Search
        from test_execution_policy import ExecutionPolicyTests
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);config,case=ExecutionPolicyTests().validate(root)
            _,api_config=profile_fixture(root,100000)
            config.update(candidates=api_config['candidates'],representative_cases=[case['id']])
            search=Search.__new__(Search);search.config=config;search.data=dict(cases=[case]);search.dataset=root/'manifest.json';search.trial=Mock()
            with self.assertRaises(KSEOError):search.run()
            search.trial.assert_not_called()
