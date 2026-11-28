"""CPU protocol fixtures; mocked physical checks confer no model/GPU credit."""
from pathlib import Path
import base64,copy,importlib.util,json,tempfile,unittest
from unittest.mock import patch
from kseo.util import digest,file_digest,read_json,write_json

ADAPTERS=Path(__file__).resolve().parents[1]/'examples/adapters'
def load(name):
    path=ADAPTERS/('serving_messages_boundary_'+name+'.py')
    spec=importlib.util.spec_from_file_location('boundary_fixture_'+name,path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module


class BoundaryAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.audit=load('audit');self.capture=load('capture')

    def asset(self,path):return dict(path=str(path),sha256=file_digest(path))
    def save(self,name,value):
        path=self.root/name;write_json(path,value);return path

    def fixture(self,*,budget=2,expected='success',http_status=200,typed_error=True):
        identity=dict(workflow='day0',parent_run_id='synthetic-parent',deployment_id='synthetic-CPU-fixture',source_sha256='fixture-only')
        identity_file=self.save('identity.json',identity);api=self.save('parent-api.json',dict(fixture=True))
        business=self.save('business.json',dict(standard=dict(context_tokens=8)))
        base='http://synthetic.invalid'
        reference=dict(files=dict(identity=self.asset(identity_file),parent_api_result=self.asset(api),business_contract=self.asset(business)),
                       endpoint=base+'/v1/messages',drain_policy=dict(targets={n:dict(url=base+'/'+n) for n in ('frontend_admission','model_admission')}))
        ref=self.save('reference.json',reference)
        previous=self.save('previous-audit.json',dict(role='evaluator',kind='measured',raw_evidence_valid=True,identity=identity))
        payload=dict(model='synthetic-fixture',max_tokens=budget,messages=[dict(role='user',content='fixture')])
        row=dict(request_id='fixture-source',payload=payload,payload_sha256=digest(payload),input_tokens=6,output_budget=budget,
                 source_profile=dict(session='fixture-session',replay_offset_seconds=0))
        row_path=self.save('frozen-row.json',row)
        case=dict(id='fixture-case',path=str(row_path),sha256=file_digest(row_path),input_tokens=6,output_budget=budget,expected=expected)
        config=dict(schema='native_messages_boundary_v2',mode='measured',context=8,cache_profile='vllm_prefix_creation_v1',identity=identity,
                    request_timeout_seconds=1800,cases=[case],files=dict(reference_contract=self.asset(ref),reference_audit=self.asset(previous),auditor=self.asset(Path(self.audit.__file__)),collector=self.asset(Path(self.capture.__file__))))
        definition=self.save('task.json',config);rawdir=self.root/'raw';rawdir.mkdir()
        write_json(rawdir/'config.json',config);write_json(rawdir/'row.json',row)
        binding=dict(parent_run_id='synthetic-parent',deployment_id='synthetic-CPU-fixture',api_result_sha256=file_digest(api),parent_process_live=True)
        write_json(rawdir/'parent_binding.json',binding)
        self.http(rawdir,'actual_count',dict(input_tokens=6),base+'/v1/messages/count_tokens',payload)
        write_json(rawdir/'clock.json',dict(origin_monotonic=10.,deadline_monotonic=13.,request_deadline_monotonic=1810.,drained_monotonic=13.))
        dispatch=dict(monotonic=10.,source_request_id=row['request_id'],source_session='fixture-session',transport_request_id='fixture-wire',wire_payload_sha256=digest({**payload,'stream':True}))
        write_json(rawdir/'dispatch.json',dispatch)
        raw=dict(request_id='fixture-wire',payload_sha256=digest(payload),planned_output_tokens=budget,start_monotonic=10.1,end_monotonic=12.,http_status=http_status)
        if http_status==200:
            events=[dict(type='message_start'),dict(type='content_block_start',index=0,content_block=dict(type='text',text='')),
                    dict(type='content_block_delta',index=0,delta=dict(type='text_delta',text='OK')),dict(type='content_block_stop',index=0),
                    dict(type='message_delta',delta=dict(stop_reason='max_tokens'),usage=dict(input_tokens=6,output_tokens=2,cache_creation_input_tokens=0,cache_read_input_tokens=0),
                         kseo_backend_usage=dict(prompt_tokens=6,completion_tokens=2,prompt_tokens_details=dict(cached_tokens=0,created_cache_tokens=0)),kseo_cache_profile='vllm_prefix_creation_v1'),
                    dict(type='message_stop')]
            raw['sse_lines']=[dict(line='data: '+json.dumps(v),receive_monotonic=10.2+i*.2) for i,v in enumerate(events)]
        else:
            body=json.dumps(dict(type='error',error=dict(type='invalid_request_error',code='context_length_exceeded' if typed_error else 'ordinary_bad_request',message='fixture'))).encode()
            import hashlib
            raw.update(http_error_body_base64=base64.b64encode(body).decode(),http_error_body_sha256=hashlib.sha256(body).hexdigest(),http_error_content_type='application/json')
        write_json(rawdir/'raw.json',raw)
        acquisitions=1 if expected=='success' else 0
        for name in ('frontend_admission','model_admission'):
            self.http(rawdir,name+'_before',dict(active_requests=0,reserved_tokens=0,acquired_total=10,released_total=10),base+'/'+name)
            self.http(rawdir,name+'_after',dict(active_requests=0,reserved_tokens=0,acquired_total=10+acquisitions,released_total=10+acquisitions),base+'/'+name)
        write_json(rawdir/'result.json',dict(config_sha256=file_digest(definition),identity=identity,case_id=case['id'],parent_binding=binding,
                   status='CAPTURED',generation_requests=1,initial_resource_verification=dict(synthetic_mock=True)))
        return definition,rawdir

    def http(self,root,name,value,url,payload=None):
        path=root/(name+'.body');path.write_text(json.dumps(value));write_json(root/(name+'.meta.json'),
            dict(url=url,payload_sha256=digest(payload) if payload is not None else None,http_status=200,body=path.name,body_sha256=file_digest(path)))

    def check(self,definition,root,**overrides):
        physical=dict(complete=True,oom=0,process_restarts=0,hangs=0,leaks=0)
        with patch.object(self.audit,'audit_initial',return_value=dict(synthetic_mock=True)),patch.object(self.audit,'native_accounting',return_value=overrides.get('native',dict(complete=True))),patch.object(self.audit,'resource_observation',return_value=overrides.get('resource',physical)):
            return self.audit.audit(definition,'fixture-case',root)

    def test_actual_sse_count_and_original_budget_contract_are_reconciled(self):
        definition,root=self.fixture();proof=self.check(definition,root)
        self.assertTrue(proof['passed']);self.assertEqual(proof['independent_protocol']['output_tokens'],2)
        self.assertEqual(proof['model_requests_sent_in_audit'],0)

    def test_typed_original_over_budget_rejection_passes_but_ordinary400_does_not(self):
        definition,root=self.fixture(budget=3,expected='context_rejected',http_status=400)
        self.assertTrue(self.check(definition,root)['passed'])
        raw=read_json(root/'raw.json');body=json.loads(base64.b64decode(raw['http_error_body_base64']));body['error']['code']='ordinary_bad_request'
        import hashlib
        encoded=json.dumps(body).encode();raw.update(http_error_body_base64=base64.b64encode(encoded).decode(),http_error_body_sha256=hashlib.sha256(encoded).hexdigest());write_json(root/'raw.json',raw)
        self.assertIn('original_budget_or_context_semantics',self.check(definition,root)['issues'])

    def test_silently_accepting_over_budget_cannot_pass_from_small_actual_output(self):
        definition,root=self.fixture(budget=3,expected='context_rejected')
        self.assertFalse(self.check(definition,root)['passed'])

    def test_actual_count_mismatch_and_changed_frozen_payload_are_rejected(self):
        definition,root=self.fixture();self.http(root,'actual_count',dict(input_tokens=5),'http://synthetic.invalid/v1/messages/count_tokens',read_json(root/'row.json')['payload'])
        self.assertIn('actual_token_count',self.check(definition,root)['issues'])
        row=read_json(self.root/'frozen-row.json');row['payload']['max_tokens']=1;write_json(self.root/'frozen-row.json',row)
        with self.assertRaises(AssertionError):self.check(definition,root)

    def test_missing_physical_accounting_or_admission_release_cannot_pass(self):
        definition,root=self.fixture()
        self.assertIn('resource_window',self.check(definition,root,resource=dict(complete=False,oom=None,process_restarts=None,hangs=None,leaks=None))['issues'])
        self.assertIn('native_counter_accounting',self.check(definition,root,native=dict(complete=False))['issues'])
        self.http(root,'frontend_admission_after',dict(active_requests=1,reserved_tokens=8,acquired_total=11,released_total=10),'http://synthetic.invalid/frontend_admission')
        self.assertIn('frontend_admission_reservation_release',self.check(definition,root)['issues'])

    def test_partial_capture_is_failed_instead_of_receiving_a_false_pass(self):
        definition,root=self.fixture();saved=read_json(root/'result.json');saved.update(status='CAPTURE_FAILED',generation_requests=0);write_json(root/'result.json',saved)
        self.assertEqual(self.check(definition,root)['issues'],['capture_incomplete'])

    def test_count_mismatch_stops_before_any_generation_post(self):
        definition,root=self.fixture();out=self.root/'new-capture'
        class Observer:
            def __init__(self,config,directory):self.directory=directory
            def start(self):self.directory.mkdir();return dict(synthetic_mock=True)
            def stop(self):return dict(synthetic_mock=True)
        reference=read_json(self.root/'reference.json');reference['observer']={};write_json(self.root/'reference.json',reference)
        config=read_json(definition);config['files']['reference_contract']=self.asset(self.root/'reference.json');write_json(definition,config)
        with patch('sys.argv',['capture','--config',str(definition),'--case','fixture-case','--out',str(out)]),patch.object(self.capture,'parent_binding',return_value=dict(synthetic_mock=True)),patch.object(self.capture,'MailboxObserver',Observer),patch.object(self.capture,'audit_initial',return_value=dict(synthetic_mock=True)),patch.object(self.capture,'capture_http',return_value=(dict(http_status=200),dict(input_tokens=5))),patch.object(self.capture,'measure_messages') as generation:
            with self.assertRaises(AssertionError):self.capture.main()
            generation.assert_not_called()
        result=read_json(out/'result.json');self.assertEqual(result['generation_requests'],0);self.assertEqual(result['status'],'CAPTURE_FAILED')


if __name__=='__main__':unittest.main()
