"""真实localhost HTTP、手写synthetic数据证书；不分配GPU/不调用模型。"""
import copy
import hashlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from kseo import serving_replay_load as load,serving_replay_data_audit as da,serving_replay_index as index
from kseo import serving_replay_scheduler as scheduler,serving_replay_request_audit as audit,serving_messages_measure as collector,serving_messages as conversion
from kseo.util import KSEOError,file_digest
import test_replay_integrity as data_fixture


class ReplayLoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.received=[];received=self.received
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_):pass
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));received.append((body,self.headers.get('X-Request-Id')))
                i=int(body['messages'][0]['content'].split()[-1]);incoming=[6,7,6,3][i]
                if incoming+body['max_tokens']>262144:
                    raw=json.dumps(dict(type='error',error=dict(type='invalid_request_error',code='context_length_exceeded',message='actual synthetic original budget exceeds context'))).encode()
                    self.send_response(400);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
                cached=2 if i==1 else 0
                events=[dict(type='message_start'),dict(type='content_block_start',index=0,content_block=dict(type='text',text='')),
                    dict(type='content_block_delta',index=0,delta=dict(type='text_delta',text='xx')),dict(type='content_block_stop',index=0),
                    dict(type='message_delta',delta=dict(stop_reason='end_turn'),usage=dict(input_tokens=incoming-cached,output_tokens=2,cache_read_input_tokens=cached,cache_creation_input_tokens=0),
                        kseo_backend_usage=dict(prompt_tokens=incoming,completion_tokens=2,prompt_tokens_details=dict(cached_tokens=cached)),kseo_cache_profile='vllm_automatic_prefix_cache_v1'),dict(type='message_stop')]
                raw=''.join('data: '+json.dumps(e)+'\n\n' for e in events).encode();self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)

    def contract(self):
        manifest,source,rows,ids,source_rows=data_fixture.fixture(self.root)
        out=self.root/'index';index.build(manifest,source,out);binding,_=da.verify_index(manifest,source,out)
        proof=self.root/'per_request.jsonl'
        with proof.open('w') as stream:
            for row in rows:stream.write(json.dumps(dict(ordinal=row['ordinal'],request_id=row['request_id'],input_tokens=row['input_tokens'],output_budget=row['requested_output_budget'],payload_sha256=row['payload_sha256'],prompt_tokens_sha256=row['prompt_tokens_sha256'],lcp=row['actual_full_prompt_lcp_with_previous']))+'\n')
        cert=self.root/'dataset_audit.json';cert.write_text(json.dumps(dict(**binding,kind='synthetic_unit_fixture',passed=True,verified_requests=4,per_request_audit_sha256=file_digest(proof),independent_auditor_sha256=file_digest(Path(da.__file__)))))
        identity=self.root/'identity.json';identity.write_text(json.dumps(dict(workflow='day0',deployment_id='synthetic')))
        business=Path(__file__).resolve().parents[1]/'examples/service-acceptance.json'
        paths=dict(identity=identity,business_contract=business,dataset_manifest=manifest,source_manifest=source,index=out/'requests.sqlite',index_receipt=out/'index_receipt.json',dataset_audit=cert,per_request_audit=proof,
            executor_source=Path(load.__file__),scheduler_source=Path(scheduler.__file__),collector_source=Path(collector.__file__),request_auditor_source=Path(audit.__file__),data_auditor_source=Path(da.__file__),messages_conversion_source=Path(conversion.__file__))
        config=dict(schema='service_replay_load_v1',mode='synthetic',workflow='day0',concurrency=2,duration_seconds=1.8,request_timeout_seconds=3,gpu_count=1,endpoint=f'http://127.0.0.1:{self.server.server_port}/v1/messages',files={name:dict(path=str(path.resolve()),sha256=file_digest(path)) for name,path in paths.items()})
        path=self.root/'task.json';path.write_text(json.dumps(config));return path,config,rows

    def test_end_to_end_retains_original_payloads_full_plan_and_raw_error(self):
        path,config,rows=self.contract();out=self.root/'run';result=load.run(path,out)
        self.assertTrue(result['execution_completed']);self.assertTrue(result['coverage_complete']);self.assertEqual(result['completed_raw_requests'],4)
        self.assertEqual(result['production_verdict'],'证据不足');self.assertEqual((out/'unsent.jsonl').read_text(),'')
        self.assertEqual(len(self.received),4);self.assertEqual(len({transport for _,transport in self.received}),4)
        for original,(payload,transport) in zip(rows,self.received):
            self.assertEqual(payload,{**original['payload'],'stream':True});self.assertNotEqual(transport,original['request_id'])
        terminals=[json.loads(line) for line in (out/'terminal.jsonl').read_text().splitlines()]
        events=[json.loads(line) for line in (out/'events.jsonl').read_text().splitlines()];attempts={e['ordinal']:e for e in events if e['kind']=='http_attempt'}
        clock=json.loads((out/'schedule.json').read_text());statuses=[]
        for terminal in terminals:
            raw_path=out/terminal['raw_file'];self.assertEqual(file_digest(raw_path),terminal['raw_sha256']);raw=json.loads(raw_path.read_text())
            statuses.append(audit.audit_request(rows[terminal['ordinal']],raw,attempts[terminal['ordinal']],origin=clock['origin_monotonic'],deadline=clock['deadline_monotonic'],context=262144,cache_profile='vllm_automatic_prefix_cache_v1')['status'])
        self.assertEqual(statuses,['success','success','context_rejected','success'])
        self.assertEqual(clock['completion_reason'],'all_requests_completed')
        self.assertLess(clock['observed_window_end_monotonic'],clock['deadline_monotonic'])
        with self.assertRaises(FileExistsError):load.run(path,out)

    def test_frozen_file_drift_prevents_all_http(self):
        path,config,_=self.contract();Path(config['files']['identity']['path']).write_text('{}')
        with self.assertRaises(KSEOError):load.run(path,self.root/'run')
        self.assertFalse(self.received);self.assertFalse((self.root/'run').exists())

    def test_synthetic_certificate_is_not_real_model_qualification(self):
        _,config,_=self.contract();config.update(mode='measured',concurrency=52,duration_seconds=10800)
        with self.assertRaisesRegex(KSEOError,'synthetic fixture'):load.verify(config)
        self.assertFalse(self.received)

    def test_proof_coverage_cannot_be_shrunk_even_with_pass_flag(self):
        _,config,_=self.contract();proof=Path(config['files']['per_request_audit']['path']);proof.write_text(proof.read_text().splitlines()[0]+'\n')
        config['files']['per_request_audit']['sha256']=file_digest(proof);cert=Path(config['files']['dataset_audit']['path']);value=json.loads(cert.read_text());value['per_request_audit_sha256']=file_digest(proof);cert.write_text(json.dumps(value));config['files']['dataset_audit']['sha256']=file_digest(cert)
        with self.assertRaisesRegex(KSEOError,'缺请求'):load.verify(config)

    def test_binding_releases_all_index_handles_when_token_proof_is_wrong(self):
        import sqlite3
        _,config,_=self.contract();proof=Path(config['files']['per_request_audit']['path'])
        lines=[json.loads(line) for line in proof.read_text().splitlines()];lines[0]['input_tokens']+=1
        proof.write_text(''.join(json.dumps(row)+'\n' for row in lines))
        config['files']['per_request_audit']['sha256']=file_digest(proof)
        cert=Path(config['files']['dataset_audit']['path']);value=json.loads(cert.read_text());value['per_request_audit_sha256']=file_digest(proof);cert.write_text(json.dumps(value))
        config['files']['dataset_audit']['sha256']=file_digest(cert)
        opened=[];original=sqlite3.connect
        def connect(*args,**kwargs):
            db=original(*args,**kwargs);opened.append(db);return db
        try:
            with patch('sqlite3.connect',side_effect=connect):
                with self.assertRaisesRegex(KSEOError,'逐请求token证明'):load.data_binding(config)
            self.assertGreaterEqual(len(opened),2)
            for db in opened:
                with self.assertRaises(sqlite3.ProgrammingError):db.execute('SELECT 1')
        finally:
            for db in opened:db.close()

    def test_actual_collector_deadline_checks_before_http_operation(self):
        row=dict(request_id='synthetic',input_tokens=6,payload=dict(model='mock',max_tokens=2,messages=[dict(role='user',content='fixture 0')]))
        result=collector.measure_messages(row,f'http://127.0.0.1:{self.server.server_port}/v1/messages',deadline_monotonic=time.perf_counter()-1)
        self.assertTrue(result['dispatch_not_started']);self.assertEqual(result['status'],'not_dispatched');self.assertFalse(self.received)

    def test_scheduler_deadline_not_sent_is_accounted_without_local_failure(self):
        events=[]
        result=scheduler.run([dict(ordinal=0,request_id='r0',session='s',scheduled_seconds=0)],concurrency=1,duration_seconds=.03,
            load_payload=lambda row:row,post=lambda *args:dict(dispatch_not_started=True,raw_not_sent=dict(path='raw-not-sent',sha256='a'*64)),emit_event=events.append,emit_result=lambda row:self.fail('not sent must have no terminal HTTP record'))
        self.assertTrue(result['load_window_completed']);self.assertEqual(result['attempted'],0);self.assertEqual(len(result['unsent']),1)
        self.assertEqual(events[-1]['kind'],'http_not_dispatched');self.assertEqual(result['errors'],[])


class SourceSelectionTests(unittest.TestCase):
    def fixture(self):
        root=Path(__file__).resolve().parents[1];source=json.loads((root/'data/business-replay-v3/manifest.json').read_text());path=root/'data/business-replay-v3/selected_hours.json'
        config=dict(files=dict(source_selection=dict(path=str(path),sha256=file_digest(path)),source_manifest=dict(path=str(root/'data/business-replay-v3/manifest.json'))))
        return config,source
    def test_full_353hour_ranking_selects_same_eight_and_exact_46848_arrivals(self):
        config,source=self.fixture();proof=load.verify_source_selection(config,source,46848)
        self.assertEqual((proof['workdays'],proof['ranked_hours'],proof['selected_hours']),(15,353,8))
    def test_same_sized_but_wrong_peak_set_or_workdays_is_rejected(self):
        config,source=self.fixture()
        for change in ('workdays','top_eight','total'):
            with self.subTest(change=change),tempfile.TemporaryDirectory() as directory:
                selection=json.loads(Path(config['files']['source_selection']['path']).read_text())
                if change=='workdays':selection['workdays'][-1]=selection['workdays'][0]
                elif change=='top_eight':selection['selected_eight'][-1]=selection['hour_ranking'][8]
                else:selection['total_request_documents']-=1
                path=Path(directory)/'selection.json';path.write_text(json.dumps(selection));other=copy.deepcopy(config);other['files']['source_selection']['path']=str(path);altered=copy.deepcopy(source);altered['source_selection_sha256']=file_digest(path)
                with self.assertRaises(KSEOError):load.verify_source_selection(other,altered,46848)


class ParentBindingTests(unittest.TestCase):
    def fixture(self,root,workflow='day0'):
        from kseo.util import digest
        inputs=dict(model_revision='a'*64,source_sha256='b'*64,image='synthetic@sha256:'+'c'*64)
        runtime=dict(deployment_id='cpu-parent',image=inputs['image'],gpu_uuids=['host:GPU-cpu'],effective_config_sha256='d'*64,active_gpu_count=1,endpoint='http://fixture/v1/completions',candidate_id='chosen',platform_config_sha256='e'*64)
        task=dict(workflow=workflow,execution_phase='full',inputs=inputs)
        state=dict(run_id='parent-run',contract_hash=digest(task),results=dict(deploy=dict(runtime=runtime)))
        proc=dict(pid=os.getpid(),start_ticks=Path('/proc',str(os.getpid()),'stat').read_text().rsplit(')',1)[1].split()[19])
        identity=dict(**inputs,**{k:runtime[k] for k in ('deployment_id','gpu_uuids','effective_config_sha256')},workflow=workflow,parent_run_id='parent-run')
        api_dir=root/'api';api_dir.mkdir();(api_dir/'result.json').write_text(json.dumps(dict(kind='measured',passed=True,identity=dict(run_id='parent-run',**inputs))))
        (api_dir/'api_contract.json').write_text(json.dumps(dict(input_scope='full',context_budget_policy='reject_without_clipping_v1',context_length=262144)))
        selection=dict(candidate_id='chosen',platform_sha256='e'*64)
        paths={}
        for name,value in [('parent_task',task),('parent_state_snapshot',state),('parent_process_snapshot',proc),('search_selection',selection)]:
            p=root/(name+'.json');p.write_text(json.dumps(value));paths[name]=p
        proof=root/'api_evidence_manifest.json';proof.write_text(json.dumps(dict(files={p.name:file_digest(p) for p in api_dir.iterdir()})));paths['api_evidence_manifest']=proof
        paths['parent_api_result']=api_dir/'result.json';paths['business_contract']=Path(__file__).resolve().parents[1]/'examples/service-acceptance.json'
        config=dict(workflow=workflow,endpoint='http://fixture/v1/messages',gpu_count=1,parent_process=proc,api_directory=str(api_dir),files={k:dict(path=str(p),sha256=file_digest(p)) for k,p in paths.items()},parent_binding=dict(task_hash_method='canonical_sha256',task_hash_path=['contract_hash'],runtime_path=['results','deploy','runtime'],run_id_path=['run_id']))
        return config,identity

    def test_live_parent_and_matching_selected_best_are_bound(self):
        for workflow in ('day0','best'):
            with self.subTest(workflow=workflow),tempfile.TemporaryDirectory() as t:
                config,identity=self.fixture(Path(t),workflow)
                with patch('kseo.serving_acceptance.audit_api',return_value=dict(passed=True)):
                    result=load.parent_binding(config,identity)
                self.assertEqual(result['deployment_id'],'cpu-parent')

    def test_wrong_identity_or_process_or_api_scope_or_selected_config_is_rejected(self):
        for mutation in ('process','runtime','scope','best_selected'):
            with self.subTest(mutation=mutation),tempfile.TemporaryDirectory() as t:
                config,identity=self.fixture(Path(t),'best' if mutation=='best_selected' else 'day0')
                if mutation=='process':config['parent_process']={**config['parent_process'],'start_ticks':'1'}
                elif mutation=='runtime':identity['effective_config_sha256']='f'*64
                elif mutation=='scope':
                    p=Path(config['api_directory'])/'api_contract.json';value=json.loads(p.read_text());value['input_scope']='optimization';p.write_text(json.dumps(value))
                    proof=Path(config['files']['api_evidence_manifest']['path']);value=json.loads(proof.read_text());value['files'][p.name]=file_digest(p);proof.write_text(json.dumps(value))
                else:
                    p=Path(config['files']['search_selection']['path']);p.write_text(json.dumps(dict(candidate_id='another',platform_sha256='e'*64)))
                with patch('kseo.serving_acceptance.audit_api',return_value=dict(passed=True)):
                    with self.assertRaises(KSEOError):load.parent_binding(config,identity)


class ProtocolInventoryTests(unittest.TestCase):
    """CPU metadata only; no real model request or GPU validation."""
    fixture=ParentBindingTests.fixture
    def test_private_claude_config_is_excluded_without_dropping_protocol_files(self):
        with tempfile.TemporaryDirectory() as t:
            config,identity=self.fixture(Path(t));api=Path(config['api_directory'])
            private=api/'clients/cache/cold/config';private.mkdir(parents=True)
            (private/'.claude.json').write_text('CPU private settings')
            scratch=private.parent/'tmp';scratch.mkdir();(scratch/'scratch').write_text('CPU tmp')
            wire=private.parent/'wire-response.bin';wire.write_text('CPU protocol response')
            proof=Path(config['files']['api_evidence_manifest']['path'])
            files={str(p.relative_to(api)):file_digest(p) for p in load.api_evidence_files(api)}
            self.assertIn('clients/cache/cold/wire-response.bin',files)
            self.assertFalse(any('/config/' in n or '/tmp/' in n for n in files))
            proof.write_text(json.dumps(dict(files=files)));private.chmod(0);scratch.chmod(0)
            try:
                with patch('kseo.serving_acceptance.audit_api',return_value=dict(passed=True)):
                    self.assertTrue(load.parent_binding(config,identity)['parent_process_live'])
            finally:private.chmod(0o700);scratch.chmod(0o700)

    def test_wire_tamper_or_undeclared_protocol_file_fails_before_parent_api_audit(self):
        for mode in ('changed','additional'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as t:
                config,identity=self.fixture(Path(t));api=Path(config['api_directory'])
                if mode=='changed':(api/'result.json').write_text((api/'result.json').read_text()+' ')
                else:(api/'new-wire-response.bin').write_text('undeclared protocol data')
                with patch('kseo.serving_acceptance.audit_api') as audit:
                    with self.assertRaisesRegex(KSEOError,'SHA|覆盖'):load.parent_binding(config,identity)
                    audit.assert_not_called()

    def test_private_exclusion_cannot_hide_protocol_symlink_or_generic_config(self):
        with tempfile.TemporaryDirectory() as t:
            api=Path(t)/'api';(api/'config').mkdir(parents=True)
            generic=api/'config/response.bin';generic.write_text('protocol data')
            self.assertIn(generic,load.api_evidence_files(api))
            (api/'link').symlink_to(generic)
            with self.assertRaisesRegex(KSEOError,'符号链接'):load.api_evidence_files(api)

if __name__=='__main__':unittest.main()
