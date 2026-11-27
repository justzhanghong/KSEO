"""Synthetic CPU HTTP tests for predeclared multi-engine cache validation."""
import copy,json,http.server,os,tempfile,threading,unittest
from pathlib import Path
from unittest.mock import patch
from kseo.serving_acceptance import Acceptance,audit_api
from kseo.serving_cache_probe import cache_engine_count,cache_phases
import test_serving_gateway_recovery as recovery_fixture

class CacheProbeTests(unittest.TestCase):
 def fixture(self,engines=2,declared=None):
  tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);root=Path(tmp.name);recovery_fixture.GatewayRecoveryTests().make_audit_fixture(root);fixture=root/'source.json';fixture.write_text(json.dumps(dict(messages=[dict(content='synthetic cache fixture')])));owner=self;self.seen=[];caches=[set() for _ in range(engines)];timing=['time_to_first_token_seconds_count','time_to_first_token_seconds_sum','inter_token_latency_seconds_count','inter_token_latency_seconds_sum']
  class Handler(http.server.BaseHTTPRequestHandler):
   def log_message(self,*args):pass
   def send(self,value,stream=False):
    body=value.encode() if isinstance(value,str) else json.dumps(value).encode();self.send_response(200);self.send_header('Content-Length',str(len(body)));self.send_header('Content-Type','text/event-stream' if stream else'application/json');self.end_headers();self.wfile.write(body)
   def do_GET(self):self.send('\n'.join('vllm:'+key+(' 2'if owner.seen else' 1')for key in timing))
   def do_POST(self):
    value=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
    if self.path=='/tokenize':self.send(dict(count=10));return
    assert self.path=='/v1/messages';text=json.dumps(value['messages'],sort_keys=True);rank=len(owner.seen)%engines;hit=5 if text in caches[rank] else 0;caches[rank].add(text);owner.seen.append((self.headers['X-Request-Id'],copy.deepcopy(value),rank,hit));usage=dict(input_tokens=10-hit,output_tokens=2,cache_read_input_tokens=hit,cache_creation_input_tokens=0)
    if value.get('stream'):
     rows=[dict(type='content_block_delta'),dict(type='message_delta',usage=usage,kseo_timing=dict(ttft=.001)),dict(type='message_stop')];self.send(''.join('data: '+json.dumps(row)+'\n\n' for row in rows),True)
    else:self.send(dict(type='message',content=[dict(type='text',text='synthetic')],stop_reason='end_turn',usage=usage))
  server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();self.addCleanup(thread.join);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
  config=dict(base_url='http://127.0.0.1:'+str(server.server_port),model='fixture',source_fixture=str(fixture),context_length=100,max_requests=2,max_reserved_tokens=100)
  if declared is not None:config['cache_engine_count']=declared
  with patch.dict(os.environ,clear=False):
   os.environ.pop('KSEO_IDENTITY_PATH',None);collector=Acceptance(config,root);collector.core()
  return root,collector
 def test_default_single_engine_keeps_original_three_nonstream_requests(self):
  root,c=self.fixture(1);self.assertEqual([x[3] for x in self.seen],[0,5,0,5]);self.assertFalse(list(c.raw.glob('warm-prime-*')));self.assertTrue(c.checks['cache_hit_control']['passed']);self.assertTrue(audit_api(root)['passed'])
 def test_two_engine_actual_http_second_misses_and_final_warm_hits(self):
  root,c=self.fixture(2,2);self.assertEqual([x[3] for x in self.seen],[0,0,5,0,5]);self.assertTrue(c.checks['cache_hit_control']['passed']);self.assertTrue(audit_api(root)['passed']);self.assertEqual(self.seen[0][1],self.seen[1][1]);self.assertEqual(self.seen[1][1],self.seen[2][1]);self.assertEqual(self.seen[0][1]['max_tokens'],32)
 def test_undeclared_second_engine_does_not_get_extra_probes_or_false_pass(self):
  root,c=self.fixture(2);self.assertEqual(len(self.seen),4);self.assertFalse(c.checks['cache_hit_control']['passed']);self.assertFalse(audit_api(root)['checks']['cache_hit_control'])
 def test_posthoc_topology_or_changed_priming_budget_rejected(self):
  root,c=self.fixture(2,2);p=root/'api_input_config.json';value=json.loads(p.read_text());value['cache_engine_count']=1;p.write_text(json.dumps(value));self.assertFalse(audit_api(root)['passed']);value['cache_engine_count']=2;p.write_text(json.dumps(value));p=c.raw/'warm-prime-1.request.json';value=json.loads(p.read_text());value['max_tokens']=1;p.write_text(json.dumps(value));self.assertFalse(audit_api(root)['passed'])
 def test_success_flag_cannot_mask_wrong_final_warm_usage(self):
  root,c=self.fixture(2,2);p=c.raw/'warm.response';value=json.loads(p.read_text());value['usage'].update(cache_read_input_tokens=0,input_tokens=10);p.write_text(json.dumps(value));self.assertFalse(audit_api(root)['checks']['cache_hit_control']);self.assertTrue(c.checks['cache_hit_control']['passed'])
 def test_invalid_engine_count_and_phase_names(self):
  self.assertEqual(cache_phases({}),('cold','warm'));self.assertEqual(cache_phases(dict(cache_engine_count=2)),('cold','warm-prime-1','warm'))
  for value in [True,0,-1,65,'2',2.0]:
   with self.assertRaises(ValueError):cache_engine_count(dict(cache_engine_count=value))
if __name__=='__main__':unittest.main(verbosity=2)
