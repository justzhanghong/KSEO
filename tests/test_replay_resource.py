"""资源/排空协议的CPU回归：fake proc与真实localhost只读HTTP。"""
import base64,gzip,hashlib,importlib.util,json,tempfile,threading,time,unittest
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from kseo import serving_replay_drain as drain,serving_replay_resource_audit as resource
from kseo.util import KSEOError

class DrainTests(unittest.TestCase):
    def test_balance_and_required_native_values_not_fabricated(self):
        value=dict(active_requests=0,reserved_tokens=0,acquired_total=2,released_total=1)
        self.assertFalse(drain.values(json.dumps(value),'admission')['idle'])
        with self.assertRaises(ValueError):drain.values('vllm:num_requests_running 0','prometheus')
        with self.assertRaises(ValueError):drain.values('vllm:num_requests_running NaN\nvllm:num_requests_waiting 0','prometheus')

    def fixture(self,root,held=False):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                if self.path=='/admission':body=json.dumps(dict(active_requests=int(held),reserved_tokens=int(held),acquired_total=1,released_total=0 if held else 1)).encode()
                else:body=b'vllm:num_requests_running 0\nvllm:num_requests_waiting 0\n'
                self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start();self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        base=f'http://127.0.0.1:{server.server_port}'
        policy=dict(schema='replay_drain_policy_v1',quiet_seconds=.03,max_wait_seconds=.09,sample_interval_seconds=.01,targets=dict(admission=dict(url=base+'/admission',type='admission'),native=dict(url=base+'/metrics',type='prometheus')))
        drain.validate(policy,dict(mode='synthetic',endpoint=base+'/v1/messages',metrics_urls=dict(native=base+'/metrics')))
        directory=root/'drain';capture=drain.capture(policy,directory)
        return policy,directory,capture

    def test_real_read_only_http_and_independent_recomputation_ignore_summary_flag(self):
        with tempfile.TemporaryDirectory() as t:
            policy,out,capture=self.fixture(Path(t));p=out/'capture.json';p.write_text(json.dumps(dict(passed=False,continuous_idle_seconds=-100)))
            result=drain.audit(policy,out,not_before=capture['start_monotonic'])
            self.assertTrue(result['complete']);self.assertEqual(result['request_resource_leaks'],0)
            self.assertGreaterEqual(result['continuous_idle_seconds'],.03)

    def test_held_request_is_not_called_released_and_missing_proof_is_unknown(self):
        with tempfile.TemporaryDirectory() as t:
            policy,out,capture=self.fixture(Path(t),held=True);result=drain.audit(policy,out,not_before=capture['start_monotonic'])
            self.assertFalse(result['complete']);self.assertEqual(result['request_resource_leaks'],1)
            missing=drain.audit(policy,Path(t)/'missing',not_before=0)
            self.assertIsNone(missing['request_resource_leaks'])

    def test_changed_body_is_detected_without_rebinding_the_raw_sha(self):
        with tempfile.TemporaryDirectory() as t:
            policy,out,capture=self.fixture(Path(t));next(out.glob('*.body')).write_bytes(b'{}')
            with self.assertRaisesRegex(KSEOError,'SHA'):drain.audit(policy,out,not_before=capture['start_monotonic'])


    def test_processing_time_does_not_count_as_observed_quiet_window(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        clock=[0.0]
        original=drain.values
        def parse(text,kind):
            value=original(text,kind);clock[0]+=.02;return value
        def sleep(seconds):clock[0]+=seconds
        class Response:
            status=200
            def __init__(self,url):self.url=url
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self):
                if self.url.endswith('/admission'):return json.dumps(dict(active_requests=0,reserved_tokens=0,acquired_total=0,released_total=0)).encode()
                return b'vllm:num_requests_running 0\nvllm:num_requests_waiting 0\n'
        policy=dict(schema='replay_drain_policy_v1',quiet_seconds=.03,max_wait_seconds=.09,sample_interval_seconds=.01,targets=dict(admission=dict(url='http://fixture/admission',type='admission'),native=dict(url='http://fixture/metrics',type='prometheus')))
        with tempfile.TemporaryDirectory() as temporary:
            out=Path(temporary)/'drain'
            with patch.object(drain,'time',SimpleNamespace(perf_counter=lambda:clock[0],sleep=sleep)),patch.object(drain,'values',side_effect=parse),patch.object(drain.urllib.request,'urlopen',side_effect=lambda url,**kw:Response(url)):
                captured=drain.capture(policy,out)
            result=drain.audit(policy,out,not_before=0)
            self.assertTrue(result['complete']);self.assertGreaterEqual(result['samples'],2)
            self.assertEqual(captured['continuous_idle_seconds'],result['continuous_idle_seconds'])

class ProcessRawTests(unittest.TestCase):
    def record(self):
        fields=['S','1','7']+['0']*16+['100']+['0']*5
        cmd=b'python\0synthetic\0';sha=hashlib.sha256(cmd).hexdigest()
        return dict(pid=7,present=True,state='S',ppid=1,pgid=7,start_ticks='100',cmdline_sha256=sha,rss_bytes=2048,rss_anon_bytes=1024,vm_size_bytes=4096,threads=2,fd_count=2,
            stat_raw='7 (synthetic process) '+' '.join(fields),status_raw='VmRSS:\t2 kB\nRssAnon:\t1 kB\nVmSize:\t4 kB\nThreads:\t2',cmdline_base64=base64.b64encode(cmd).decode(),fd_names=['1','2'])

    def test_kernel_fields_are_recomputed_and_forged_columns_rejected(self):
        row=self.record();self.assertEqual(resource.process_value(row)['rss_bytes'],2048)
        for key in ('rss_bytes','start_ticks','fd_count','cmdline_sha256'):
            other=dict(row);other[key]='forged'
            with self.subTest(key=key),self.assertRaises(KSEOError):resource.process_value(other)
        self.assertIsNone(resource.process_value(dict(pid=7,present=False)))

    def test_sampler_uses_fake_proc_and_injected_queries_without_gpu(self):
        adapter=Path(__file__).resolve().parents[1]/'examples/adapters/serving_observe_replay.py'
        if not adapter.exists():adapter=Path(__file__).with_name('serving_observe_replay.py')
        spec=importlib.util.spec_from_file_location('resource_sampler_fixture',adapter);sampler=importlib.util.module_from_spec(spec);spec.loader.exec_module(sampler)
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);p=root/'7';p.mkdir();row=self.record();(p/'stat').write_text(row['stat_raw']);(p/'status').write_text(row['status_raw']);(p/'cmdline').write_bytes(base64.b64decode(row['cmdline_base64']));(p/'fd').mkdir()
            for name in row['fd_names']:(p/'fd'/name).touch()
            def query(argv):return dict(returncode=0,stdout='GPU-fixture, 7, 8, synthetic\n' if 'compute-apps' in argv[1] else 'GPU-fixture, 8, 0, 10\n',stderr='')
            def health(url):
                now=time.monotonic();return dict(url=url,http_status=200,start_monotonic=now,end_monotonic=now)
            sample=sampler.sample(dict(processes=[dict(pid=7)],gpu_uuids=['GPU-fixture'],health_endpoints=[dict(id='synthetic',url='http://synthetic')]),proc_root=root,run_query=query,read_health=health)
            self.assertEqual(sample['gpu_devices'][0]['memory_used_mib'],8)
            self.assertEqual(resource.process_value(sample['processes'][0])['start_ticks'],'100')

class NativeProgressTests(unittest.TestCase):
    def sample(self,stamp,prompt=10,output=20,active=1):
        body=(f'vllm:prompt_tokens_total {prompt}\nvllm:generation_tokens_total {output}\nvllm:num_requests_running {active}\nvllm:num_requests_waiting 0\n').encode()
        return dict(end_monotonic=stamp,http_status=200,body_gzip_base64=base64.b64encode(gzip.compress(body)).decode(),body_sha256=hashlib.sha256(body).hexdigest())
    def test_health_200_does_not_hide_active_native_stall_and_idle_does_not_stall(self):
        state={};self.assertFalse(resource.progress_step(state,self.sample(0),180)['stalled'])
        self.assertTrue(resource.progress_step(state,self.sample(181),180)['stalled'])
        self.assertFalse(resource.progress_step(state,self.sample(200,output=21),180)['stalled'])
        self.assertFalse(resource.progress_step(state,self.sample(400,output=21,active=0),180)['stalled'])
        self.assertFalse(resource.progress_step(state,self.sample(601,output=21),180)['stalled'])
        self.assertTrue(resource.progress_step(state,self.sample(801,prompt=0,output=0),180)['counter_reset'])
    def test_missing_or_corrupted_progress_is_unknown_or_rejected(self):
        state={};self.assertFalse(resource.progress_step(state,dict(http_status=503,end_monotonic=1),180)['known'])
        row=self.sample(1);row['body_sha256']='0'*64
        with self.assertRaises(KSEOError):resource.progress_value(row)

class ActualTimeoutTests(unittest.TestCase):
    def test_local_http_timeout_is_collected_and_independently_classified(self):
        from kseo.serving_messages_measure import measure_messages
        from kseo.serving_replay_request_audit import audit_request,value_sha
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']));time.sleep(.1)
                try:self.send_response(200);self.end_headers();self.wfile.write(b'late')
                except (BrokenPipeError,ConnectionResetError):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start();self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        payload=dict(model='synthetic',max_tokens=2,messages=[dict(role='user',content='timeout fixture')]);row=dict(request_id='source',input_tokens=10,payload=payload,source_profile=dict(session='s',replay_offset_seconds=0))
        before=time.perf_counter();raw=measure_messages({**row,'request_id':'transport'},f'http://127.0.0.1:{server.server_port}/v1/messages',timeout=.02)
        dispatch=dict(monotonic=before,source_request_id='source',source_session='s',transport_request_id='transport',wire_payload_sha256=value_sha({**payload,'stream':True}))
        checked=audit_request(row,raw,dispatch,origin=before,deadline=before+2,context=32,cache_profile='vllm_automatic_prefix_cache_v1')
        self.assertEqual(checked['status'],'timeout');self.assertIsNone(checked['output_tokens'])

if __name__=='__main__':unittest.main()
