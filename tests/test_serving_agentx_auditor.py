from pathlib import Path
import base64,copy,gzip,hashlib,http.server,importlib.util,json,os,sys,tempfile,threading,unittest
from kseo.serving_agentx_point import execute
from kseo import serving_agentx_auditor as a
def node(key,kind,**extra):return dict(id=key,kind=kind,**extra)
graph=dict(trace_ordinal=0,nodes=[node('root:start','root_start'),node('req','request',input_tokens=2,original_output_budget=2,source_path=[0]),node('wait','join'),node('root:done','root_done')],edges=[dict(parent='root:start',child='req',lag_seconds=0),dict(parent='req',child='wait',lag_seconds=.01),dict(parent='wait',child='root:done',lag_seconds=0)],topological_order=['root:start','req','wait','root:done'])
class Work:
 graphs=[graph];context_length=100
 def payload(self,work,model):return dict(model=model,prompt=[10,11],max_tokens=2,stream=True,stream_options=dict(include_usage=True),ignore_eos=True,temperature=0,seed=0)
class Expected:
 order=[0];graphs={0:graph}
 def check_payload(self,payload,meta,model):
  assert payload==Work().payload(None,model) and meta['expected_input_tokens']==meta['original_output_budget']==2
class Handler(http.server.BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_POST(self):
  body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));assert body['prompt']==[10,11]
  self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
  for item in [dict(choices=[dict(text='x',finish_reason=None)]),dict(choices=[dict(text='y',finish_reason='length')],usage=dict(prompt_tokens=2,completion_tokens=2,prompt_tokens_details=dict(cached_tokens=0)))]:self.wfile.write(b'data: '+json.dumps(item).encode()+b'\n\n')
  self.wfile.write(b'data: [DONE]\n\n');self.wfile.flush()
class AuditTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.temp=tempfile.TemporaryDirectory();cls.root=Path(cls.temp.name);cold=cls.root/'cold.json';cold.write_text(json.dumps(dict(ready_wall_time=0)))
  cls.http=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler);cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True);cls.thread.start()
  cls.config=dict(mode='synthetic',duration_seconds=.3,concurrency=4,max_http_inflight=16,seed=0,model='cpu-fixture',endpoint='http://127.0.0.1:'+str(cls.http.server_port)+'/v1/completions',request_timeout_seconds=3,case_id='cpu-point',gpu_count=1,cold_start_evidence=dict(path=str(cold),sha256=a.sha(cold)))
  cls.out=cls.root/'point';execute(cls.config,cls.out,Work())
 @classmethod
 def tearDownClass(cls):cls.http.shutdown();cls.http.server_close();cls.thread.join();cls.temp.cleanup()
 def test_actual_socket_raw_and_graph(self):
  result=a.audit_core(self.out,self.config,Expected());self.assertTrue(result['raw_evidence_valid']);self.assertFalse(result['measurement_verified']);self.assertGreater(result['statistics']['posted_requests'],0);self.assertEqual(result['statistics']['failures'],{})
 def test_success_label_cannot_hide_missing_done(self):
  directory=self.root/'tampered';__import__('shutil').copytree(self.out,directory)
  index=a.read(directory/'capture_index.json');item=index[0];raw=directory/item['path']/'response_lines.jsonl.gz';events=[json.loads(x) for x in gzip.decompress(raw.read_bytes()).decode().splitlines()];events=[e for e in events if b'[DONE]' not in base64.b64decode(e['line_base64'])];raw.write_bytes(gzip.compress(('\n'.join(json.dumps(e) for e in events)+'\n').encode()))
  meta_path=directory/item['path']/'meta.json';meta=a.read(meta_path);meta['response_lines_sha256']=a.sha(raw);meta_path.write_text(json.dumps(meta));item['meta_sha256']=a.sha(meta_path);(directory/'capture_index.json').write_text(json.dumps(index));recorded=a.rows(directory/'requests.jsonl');next(r for r in recorded if r['id']==item['record_id'])['raw']=item;(directory/'requests.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in recorded))
  with self.assertRaises(AssertionError):a.audit_core(directory,self.config,Expected())
 def test_early_dependent_dispatch_rejected(self):
  directory=self.root/'early';__import__('shutil').copytree(self.out,directory);events=a.rows(directory/'events.jsonl');event=next(e for e in events if e.get('node_id')=='wait');event['monotonic']-=10;(directory/'events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
  with self.assertRaises(AssertionError):a.audit_core(directory,self.config,Expected())
 def test_budget_mutation_rejected(self):
  directory=self.root/'budget';__import__('shutil').copytree(self.out,directory);index=a.read(directory/'capture_index.json');item=index[0];raw=directory/item['path']/'request.json.gz';wire=json.loads(gzip.decompress(raw.read_bytes()));wire['max_tokens']=1;encoded=json.dumps(wire).encode();raw.write_bytes(gzip.compress(encoded));p=directory/item['path']/'meta.json';meta=a.read(p);meta['request_file_sha256']=a.sha(raw);meta['request_wire_sha256']=hashlib.sha256(encoded).hexdigest();p.write_text(json.dumps(meta));item['meta_sha256']=a.sha(p);(directory/'capture_index.json').write_text(json.dumps(index))
  with self.assertRaises(AssertionError):a.audit_core(directory,self.config,Expected())
class PolicyTests(unittest.TestCase):
 def test_predeclared_code_and_module_manifest_cannot_be_changed(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);repo=Path(a.__file__).resolve().parents[2]
   names=['__init__','util','serving_measure','serving_cache_evaluator','serving_acceptance','serving_agentx_auditor']
   files={'src/kseo/'+name+'.py':a.sha(repo/'src/kseo'/(name+'.py')) for name in names}
   manifest=dict(root=str(repo),files=files,source_sha256=hashlib.sha256(json.dumps(files,sort_keys=True,separators=(',',':')).encode()).hexdigest())
   mp=root/'source_manifest.json';mp.write_text(json.dumps(manifest));policy=dict(schema='agentx_audit_policy_v2',phase='best_final_curve',duration_seconds=1200,minimum_concurrency=4,concurrency_grid=4,slo=dict(mean_ttft_seconds=10,mean_tpot_ms=50),max_resource_gap_seconds=15,max_wall_clock_offset_change_seconds=1,auditor_sha256=a.sha(Path(a.__file__)))
   pp=root/'policy.json';pp.write_text(json.dumps(policy));config=dict(assets=dict(audit_policy=dict(path=str(pp),sha256=a.sha(pp)),auditor_source=dict(path=a.__file__,sha256=a.sha(Path(a.__file__))),evaluator_source_manifest=dict(path=str(mp),sha256=a.sha(mp))))
   actual,_=a.audit_policy(config);self.assertEqual(actual['max_resource_gap_seconds'],15)
   policy['duration_seconds']=60;pp.write_text(json.dumps(policy));config['assets']['audit_policy']['sha256']=a.sha(pp)
   with self.assertRaises(AssertionError):a.audit_policy(config)
   policy['duration_seconds']=1200;pp.write_text(json.dumps(policy));config['assets']['audit_policy']['sha256']=a.sha(pp);manifest['files'].pop('src/kseo/serving_acceptance.py');mp.write_text(json.dumps(manifest));config['assets']['evaluator_source_manifest']['sha256']=a.sha(mp)
   with self.assertRaises(AssertionError):a.audit_policy(config)

if __name__=='__main__':unittest.main(verbosity=2)

class MeanLatencyTests(unittest.TestCase):
    def test_inclusive_means_with_late_completion_and_short_output(self):
        rows = [
            dict(status='success', start_monotonic=0, first_output_monotonic=0,
                 end_monotonic=0.1, input_tokens=8, output_tokens=2, cache_read_tokens=0),
            dict(status='success', start_monotonic=0, first_output_monotonic=20,
                 end_monotonic=20, input_tokens=8, output_tokens=401, cache_read_tokens=0),
        ]
        def score():
            return a.statistics(rows, dict(deadline_monotonic=10),
                                dict(concurrency=2, gpu_count=1, duration_seconds=10))
        value = score()
        self.assertEqual(value['window_completed_requests'], 1)
        self.assertEqual(value['mean_ttft_seconds'], 10)
        self.assertEqual(value['mean_tpot_ms'], 50)
        self.assertTrue(value['latency_slo_pass'])
        rows[0]['end_monotonic'] += 1e-8
        self.assertFalse(score()['latency_slo_pass'])
        rows[0]['end_monotonic'] = .1
        rows[1]['first_output_monotonic'] = rows[1]['end_monotonic'] = 20.00001
        self.assertFalse(score()['latency_slo_pass'])
        self.assertFalse(a.statistics([], dict(deadline_monotonic=10),
                                     dict(concurrency=2, gpu_count=1, duration_seconds=10))['latency_slo_pass'])
