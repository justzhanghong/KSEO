"""Synthetic end-to-end HTTP loop deadline/trace identity checks, no GPU."""
from pathlib import Path
from http.server import ThreadingHTTPServer
import json,tempfile,threading,time,unittest
from test_serving_agentx_transport import Handler,FakeWorkload
from kseo.serving_agentx_point import execute,verify
class ToyWorkload(FakeWorkload):
 context_length=262144
 graphs=[dict(trace_ordinal=0,nodes=[dict(id='root:start',kind='root_start'),dict(id='q:0',kind='request',source_path=[0],input_tokens=2,original_output_budget=3),dict(id='root:done',kind='root_done')],edges=[dict(parent='root:start',child='q:0',lag_seconds=0),dict(parent='q:0',child='root:done',lag_seconds=0)],topological_order=['root:start','q:0','root:done'])]
class PointLoopTests(unittest.TestCase):
 def test_short_synthetic_loop_observes_window_no_late_posts_and_no_acceptance(self):
  server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.received=[];thread=threading.Thread(target=server.serve_forever);thread.start()
  try:
   with tempfile.TemporaryDirectory(dir=Path(__file__).parent)as tmp:
    out=Path(tmp)/'point';cfg=dict(mode='synthetic',case_id='cpu-fixture',duration_seconds=.2,concurrency=1,max_http_inflight=4,seed=1,model='ok',endpoint='http://127.0.0.1:'+str(server.server_port)+'/v1/completions',request_timeout_seconds=2)
    result=execute(cfg,out,ToyWorkload());window=json.loads((out/'window.json').read_text());rows=[json.loads(line)for line in(out/'requests.jsonl').read_text().splitlines()];self.assertGreater(len(rows),0);self.assertTrue(all(window['origin_monotonic']<=r['start_monotonic']<window['deadline_monotonic']for r in rows));self.assertTrue(all(r['status']=='success'and r['input_tokens']==2 and r['output_tokens']==3 for r in rows));self.assertEqual(len({r['id']for r in rows}),len(rows));self.assertEqual(result['kind'],'synthetic');self.assertFalse(result['measurement_verified']);self.assertFalse(result['model_acceptance']);self.assertEqual(result['status'],'COLLECTED');self.assertGreaterEqual(result['observed_window_close_monotonic'],window['deadline_monotonic'])
  finally:server.shutdown();server.server_close();thread.join()
 def test_measured_short_window_or_nonfinal_phase_rejected_before_output(self):
  for cfg in [dict(mode='measured',duration_seconds=20),dict(mode='measured',duration_seconds=1200,phase='optimization')]:
   with self.subTest(cfg=cfg),self.assertRaises((AssertionError,KeyError)):verify(cfg)
if __name__=='__main__':unittest.main(verbosity=2)
