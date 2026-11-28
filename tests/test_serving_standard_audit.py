"""真实localhost协议原件；仅CPU，不能声称模型/最终部署通过。"""
import contextlib,gzip,io,json,threading,time,unittest
from pathlib import Path
from unittest import mock
from http.server import ThreadingHTTPServer
import test_serving_business_load as fixtures
from kseo import serving_business_load as load,serving_standard_audit as audit
from kseo import serving_replay_request_audit,serving_replay_audit,serving_messages_measure
from kseo.util import file_digest,write_json,KSEOError

class Handler(fixtures.Handler):
    def do_POST(self):
        p=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.received.append(self.headers.get('X-Request-Id'));self.server.budgets.append(p['max_tokens'])
        self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
        def e(v):self.wfile.write(('data: '+json.dumps(v)+'\n\n').encode());self.wfile.flush()
        e(dict(type='message_start'));e(dict(type='content_block_start',index=0,content_block=dict(type='text',text='')))
        time.sleep(.01);e(dict(type='content_block_delta',index=0,delta=dict(type='text_delta',text='abc')))
        e(dict(type='content_block_stop',index=0));e(dict(type='message_delta',delta=dict(stop_reason='max_tokens'),usage=dict(input_tokens=3,output_tokens=3,cache_read_input_tokens=2,cache_creation_input_tokens=0),kseo_backend_usage=dict(prompt_tokens=5,completion_tokens=3,prompt_tokens_details=dict(cached_tokens=2)),kseo_cache_profile='vllm_automatic_prefix_cache_v1'));e(dict(type='message_stop'))

class StandardAuditTests(unittest.TestCase):
    def fixture(self):
        f=fixtures.LoadTests('test_full_http_sse_duration_and_actual_token_statistics');f.setUp();self.addCleanup(f.doCleanups)
        f.rows=f.rows[:2]
        with gzip.open(f.root/'payloads.jsonl.gz','wt') as s:
            for row in f.rows:s.write(json.dumps(row)+'\n')
        m=json.loads((f.root/'manifest.json').read_text());m.update(requests=2,payload_sha256=file_digest(f.root/'payloads.jsonl.gz'));write_json(f.root/'manifest.json',m)
        f.config['files']['payloads']['sha256']=file_digest(f.root/'payloads.jsonl.gz');f.config['files']['payload_manifest']['sha256']=file_digest(f.root/'manifest.json')
        f.config.update(payload_reuse='cycle_original_pool_with_unique_ids_v1',standard_audit_profile='raw_protocol_process_window_v2',cache_profile='vllm_automatic_prefix_cache_v1')
        for key,module in [('whole_run_auditor_source',audit),('executor_source',load),('request_auditor_source',serving_replay_request_audit),('resource_router_source',serving_replay_audit)]:
            p=Path(module.__file__).resolve();f.config['files'][key]=dict(path=str(p),sha256=file_digest(p))
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.received=[];server.budgets=[]
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start();self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        f.config['endpoint']=f'http://127.0.0.1:{server.server_port}/v1/messages';f.config['metrics_urls']={}
        config=f.root/'config.json';write_json(config,f.config)
        with contextlib.redirect_stdout(io.StringIO()):result=load.run(config,f.root/'run')
        return f,config,result,server

    def test_actual_cycle_has_unique_transport_ids_and_original_budget_then_raw_audits(self):
        f,c,r,server=self.fixture();self.assertTrue(r['measurement_completed']);self.assertGreater(len(server.received),2)
        self.assertEqual(len(server.received),len(set(server.received)));self.assertTrue(all(n==3 for n in server.budgets))
        self.assertGreater(r['source_pool_cycles_used'],1)
        proof=audit.audit(c,f.root/'run',f.root/'independent')
        self.assertTrue(proof['raw_evidence_valid']);self.assertEqual(proof['actual_http_requests'],len(server.received));self.assertEqual(proof['independent_statistics']['counts'],dict(success=len(server.received)))
        self.assertEqual(proof['status'],'证据不足');self.assertIsNone(proof['resource_observation']['process_restarts'])
        self.assertFalse(proof['monitoring_covered']);self.assertFalse(proof['passed'])

    def test_capture_pass_labels_cannot_supply_missing_resources(self):
        f,c,_,server=self.fixture();p=f.root/'run/result.json';r=json.loads(p.read_text());r.update(passed=True,measurement_completed=True,production_verdict='通过',independent_statistics=dict(sent=999));write_json(p,r)
        proof=audit.audit(c,f.root/'run',f.root/'independent');self.assertEqual(proof['actual_http_requests'],len(server.received));self.assertEqual(proof['status'],'证据不足')

    def changed(self,f,change):
        t=f.root/'run/requests.jsonl';rows=[json.loads(x) for x in t.read_text().splitlines()];p=f.root/'run'/rows[0]['raw_file'];r=json.loads(p.read_text());change(r);write_json(p,r);rows[0]['raw_sha256']=file_digest(p);t.write_text(''.join(json.dumps(r)+'\n' for r in rows))

    def test_malformed_stream_stays_in_failure_denominator(self):
        f,c,_,server=self.fixture();self.changed(f,lambda r:r['sse_lines'][-1].update(line='data: {"type":"message_delta"}'))
        proof=audit.audit(c,f.root/'run',f.root/'independent');self.assertEqual(proof['actual_http_requests'],len(server.received));self.assertEqual(proof['independent_statistics']['counts']['other_error'],1);self.assertEqual(proof['status'],'不通过')

    def test_changed_source_output_budget_is_structural_failure(self):
        f,c,_,_=self.fixture();self.changed(f,lambda r:r.update(planned_output_tokens=2))
        with self.assertRaisesRegex(KSEOError,'预算'):audit.audit(c,f.root/'run',f.root/'independent')

    def test_actual_http_call_after_deadline_is_rejected_even_if_request_started_early(self):
        f,c,r,_=self.fixture();self.changed(f,lambda raw:raw.update(client_call_monotonic=r['deadline_monotonic']))
        with self.assertRaisesRegex(KSEOError,'截止'):audit.audit(c,f.root/'run',f.root/'independent')

    def test_expensive_request_preparation_cannot_start_http_after_deadline(self):
        row=dict(request_id='synthetic-deadline',payload=dict(model='mock',max_tokens=3,messages=[]))
        original=serving_messages_measure.urllib.request.Request
        def slow(*a,**kw):time.sleep(.04);return original(*a,**kw)
        with mock.patch.object(serving_messages_measure.urllib.request,'Request',side_effect=slow),mock.patch.object(serving_messages_measure.urllib.request,'urlopen') as post:
            r=serving_messages_measure.measure_messages(row,'http://127.0.0.1:1/v1/messages',deadline_monotonic=time.perf_counter()+.01)
        post.assert_not_called();self.assertTrue(r['dispatch_not_started']);self.assertNotIn('client_call_monotonic',r)

if __name__=='__main__':unittest.main()
