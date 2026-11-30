import contextlib
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

R=Path(__file__).resolve().parents[1]
from kseo import serving_business_load as load
from kseo.util import KSEOError, file_digest, write_json

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_GET(self):
        self.send_response(200);self.end_headers();self.wfile.write(b'# native counter fixture\n')
    def do_POST(self):
        payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.received.append(self.headers.get('X-Request-Id'))
        assert payload['stream'] is True and payload['max_tokens']==3
        self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
        def event(value):self.wfile.write(('data: '+json.dumps(value)+'\n\n').encode());self.wfile.flush()
        event(dict(type='message_start'))
        time.sleep(.015)
        event(dict(type='content_block_delta',delta=dict(type='text_delta',text='a')))
        time.sleep(.015)
        event(dict(type='content_block_delta',delta=dict(type='text_delta',text='bc')))
        event(dict(type='message_delta',delta=dict(stop_reason='max_tokens'),
            usage=dict(input_tokens=5,output_tokens=3,cache_read_input_tokens=2),
            kseo_backend_usage=dict(prompt_tokens=5,completion_tokens=3,prompt_tokens_details=dict(cached_tokens=2))))
        event(dict(type='message_stop'))

class LoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.identity=dict(deployment_id='CPU-only-http-fixture',model_revision='a'*64,source_sha256='b'*64,
            image='mock@sha256:'+'c'*64,effective_config_sha256='d'*64,gpu_uuids=['synthetic-GPU'])
        self.business=json.loads((R/'examples/service-acceptance.json').read_text())
        self.business['standard'].update(context_tokens=32,input_tokens=5,output_tokens=3,concurrency=2,steady_seconds=1)
        self.business['standard_cache_speed'].update(
            input_tokens=5, output_tokens=3,
            concurrencies=[2, self.business['replay']['concurrency']], cache_hit_tolerance_tokens=0)
        write_json(self.root/'business.json',self.business);write_json(self.root/'identity.json',self.identity)
        self.rows=[dict(request_id=f'fixture-{i}',input_tokens=5,tokenizer_verified=True,prompt_tokens_sha256=str(i).zfill(64),
                       payload=dict(model='mock',max_tokens=3,messages=[dict(role='user',content='CPU fixture')])) for i in range(200)]
        with gzip.open(self.root/'payloads.jsonl.gz','wt') as stream:
            for row in self.rows:stream.write(json.dumps(row)+'\n')
        manifest=dict(tokenizer_verified=True,input_tokens=5,output_tokens=3,requests=len(self.rows),payload_sha256=file_digest(self.root/'payloads.jsonl.gz'))
        write_json(self.root/'manifest.json',manifest)
        self.config=dict(schema='service_duration_load_v1',mode='synthetic',concurrency=2,duration_seconds=1,
            request_timeout_seconds=5,gpu_count=1,endpoint='http://127.0.0.1:1/v1/messages',
            files={name:dict(path=str(self.root/file),sha256=file_digest(self.root/file)) for name,file in [
                ('identity','identity.json'),('business_contract','business.json'),('payload_manifest','manifest.json'),('payloads','payloads.jsonl.gz')]})
    def test_full_http_sse_duration_and_actual_token_statistics(self):
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.received=[];thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        self.config['endpoint']=f'http://127.0.0.1:{server.server_port}/v1/messages'
        self.config['metrics_urls']={'native':f'http://127.0.0.1:{server.server_port}/metrics'}
        write_json(self.root/'config.json',self.config)
        with contextlib.redirect_stdout(io.StringIO()):result=load.run(self.root/'config.json',self.root/'out')
        self.assertEqual(result['kind'],'synthetic');self.assertTrue(result['measurement_completed'])
        # CPU fixture throughput depends on host load. Verify real dispatch and
        # one-to-one accounting instead of imposing a synthetic TPS threshold.
        self.assertGreater(result['requests'],0);self.assertLessEqual(result['requests'],len(self.rows))
        self.assertEqual(result['requests'],len(server.received));self.assertNotIn(None,server.received)
        self.assertEqual(len(set(server.received)),len(server.received))
        stats=result['independent_statistics'];self.assertEqual(stats['peak_inflight'],2)
        self.assertGreaterEqual(result['finished_monotonic']-result['origin_monotonic'],1)
        self.assertEqual(stats['fixed_length_success'],result['requests']);self.assertEqual(stats['cache_hit_ratio_total'],.4)
        self.assertEqual(stats['statistics']['tpot_ms']['n'],result['requests'])
        raw=json.loads(next((self.root/'out/raw').glob('*.json')).read_text())
        self.assertEqual(raw['output_tokens'],3);self.assertEqual(len(raw['output_events']),2)
        self.assertTrue(result['metrics_before'] and result['metrics_after'])
        with self.assertRaises(FileExistsError):load.run(self.root/'config.json',self.root/'out')
    def test_measured_mode_requires_live_parent_and_real_observer(self):
        self.config.update(mode='measured',parent_process=dict(pid=999999999,start_ticks='0'))
        with self.assertRaises(KSEOError):load.verify(self.config)
    def test_payload_mutation_is_rejected_before_model_requests(self):
        with (self.root/'payloads.jsonl.gz').open('ab') as stream:stream.write(b'changed')
        with self.assertRaises(KSEOError):load.verify(self.config)
    def test_normalization_does_not_hide_backend_input_mismatch(self):
        row=self.rows[0];record=dict(status='completed',http_status=200,input_tokens=6,output_tokens=3,
            cache_read_tokens=0,start_monotonic=10,end_monotonic=12,first_output_monotonic=11,
            payload_sha256='e'*64,finish_reason='max_tokens',output_events=[11,12])
        result=load.normalized(row,record,self.identity,9,'raw/one.json','f'*64)
        self.assertEqual(result['status'],'other_error');self.assertFalse(result['backend_input_matches_payload'])
        self.assertEqual(result['input_tokens'],6);self.assertEqual(result['start_seconds'],1)
    def test_timeout_and_rate_limit_are_classified_without_retry(self):
        row=self.rows[0];record=dict(status='failed',http_status=429,start_monotonic=1,end_monotonic=2,
            first_output_monotonic=None,payload_sha256='e'*64,error_type='HTTPError')
        self.assertEqual(load.normalized(row,record,self.identity,0,'raw/one.json','f'*64)['status'],'http_429')
        record.update(http_status=None,error_type='TimeoutError')
        self.assertEqual(load.normalized(row,record,self.identity,0,'raw/one.json','f'*64)['status'],'timeout')
    def test_foreign_observer_owner_is_rejected(self):
        box=self.root/'mailbox';box.mkdir();write_json(box/'worker.json',dict(owner='other'))
        with self.assertRaises(KSEOError):load.MailboxObserver(dict(mailbox=str(box),owner='ours'),self.root/'observation')

if __name__=='__main__':unittest.main()
