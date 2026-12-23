"""Real CPU sockets against a synthetic protocol fixture, never a model/GPU."""
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import base64,gzip,hashlib,importlib.util,json,tempfile,threading,time,unittest
S=Path(__file__).resolve().parent
from kseo import serving_agentx_transport as m

STREAM_STALL_SECONDS = 2.0
STREAM_TIMEOUT_SECONDS = 0.5

class FakeWorkload:
 def payload(self,work,model):return dict(model=model,prompt=[11,12],max_tokens=work['node']['original_output_budget'],stream=True,stream_options=dict(include_usage=True),ignore_eos=True,temperature=0,seed=0)
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_POST(self):
  body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));self.server.received.append(body);mode=body['model']
  if mode=='429':
   raw=json.dumps(dict(type='error',error=dict(type='rate_limit_error',message='admission capacity exceeded'),request_id=self.headers['X-Request-Id'])).encode();self.send_response(429);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
  self.send_response(200);self.send_header('Content-Type','text/plain'if mode=='bad-mime'else'text/event-stream');self.end_headers()
  try:
   self.wfile.write(b'data: {"choices":[{"text":"A","finish_reason":null}]}\n\n');self.wfile.flush()
   if mode=='slow':time.sleep(STREAM_STALL_SECONDS)
   if mode=='error':self.wfile.write(b'data: {"error":{"message":"real fixture error"}}\n\n');return
   usage=dict(prompt_tokens=2,completion_tokens=True if mode=='bool' else body['max_tokens'],prompt_tokens_details=dict(cached_tokens=0));event=dict(choices=[dict(text='BC',finish_reason='length')],usage=usage);self.wfile.write(('data: '+json.dumps(event)+'\n\ndata: [DONE]\n\n').encode());self.wfile.flush()
  except (BrokenPipeError,ConnectionResetError):pass
class TransportTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);cls.server.received=[];cls.thread=threading.Thread(target=cls.server.serve_forever);cls.thread.start()
 @classmethod
 def tearDownClass(cls):cls.server.shutdown();cls.server.server_close();cls.thread.join()
 def capture(self,root,mode='ok',deadline=None,timeout=3,budget=3):
  now=time.monotonic();work=dict(handle='tree0/q:0',instance_id='tree0',node_id='q:0',trace_ordinal=0,node=dict(source_path=[0],input_tokens=2,original_output_budget=budget),ready_monotonic=now,submitted_monotonic=now,deadline_monotonic=now+3 if deadline is None else deadline)
  return m.capture(work,FakeWorkload(),dict(mode='synthetic',model=mode,endpoint='http://127.0.0.1:'+str(self.server.server_port)+'/v1/completions',request_timeout_seconds=timeout),root)
 def test_raw_wire_budget_usage_timing_and_multitoken_events(self):
  with tempfile.TemporaryDirectory(dir=S) as tmp:
   root=Path(tmp)/'case';r=self.capture(root);self.assertEqual(r['status'],'success');self.assertTrue(r['posted']);self.assertEqual(r['output_tokens'],3);self.assertEqual(r['output_events'],2);self.assertLessEqual(r['start_monotonic'],r['first_output_monotonic']);self.assertLessEqual(r['first_output_monotonic'],r['end_monotonic']);wire=gzip.decompress((root/'request.json.gz').read_bytes());self.assertEqual(hashlib.sha256(wire).hexdigest(),r['request_wire_sha256']);self.assertEqual(json.loads(wire)['max_tokens'],3);self.assertTrue(json.loads(wire)['ignore_eos']);lines=[json.loads(ln)for ln in gzip.decompress((root/'response_lines.jsonl.gz').read_bytes()).splitlines()];self.assertTrue(any(b'[DONE]'in base64.b64decode(x['line_base64'])for x in lines))
 def test_window_expired_never_calls_http_server(self):
  before=len(self.server.received)
  with tempfile.TemporaryDirectory(dir=S)as tmp:
   r=self.capture(Path(tmp)/'case',deadline=time.monotonic()-1);self.assertFalse(r['posted']);self.assertTrue(r['dispatch_not_started'])
  self.assertEqual(len(self.server.received),before)
 def test_actual_http429_is_error_with_original_body_not_success(self):
  with tempfile.TemporaryDirectory(dir=S)as tmp:
   root=Path(tmp)/'case';r=self.capture(root,'429');self.assertEqual(r['status'],'http_429');self.assertIsNone(r['first_output_monotonic']);body=gzip.decompress((root/'error_body.bin.gz').read_bytes());self.assertEqual(json.loads(body)['error']['type'],'rate_limit_error');self.assertEqual(hashlib.sha256(body).hexdigest(),r['error_body_sha256'])
 def test_invalid_mime_stream_error_and_boolean_usage_cannot_pass(self):
  for mode in ['bad-mime','error','bool']:
   with self.subTest(mode=mode),tempfile.TemporaryDirectory(dir=S)as tmp:
    r=self.capture(Path(tmp)/'case',mode);self.assertEqual(r['status'],'transport_or_protocol_error');self.assertIsNotNone(r['exception'])
 def test_total_request_timeout_interrupts_generated_stream(self):
  with tempfile.TemporaryDirectory(dir=S)as tmp:
   r=self.capture(Path(tmp)/'case','slow',timeout=STREAM_TIMEOUT_SECONDS)
   self.assertEqual(r['status'],'timeout')
   self.assertIsNotNone(r['first_output_monotonic'])
   self.assertLess(r['end_monotonic']-r['start_monotonic'],STREAM_STALL_SECONDS)
if __name__=='__main__':unittest.main(verbosity=2)
