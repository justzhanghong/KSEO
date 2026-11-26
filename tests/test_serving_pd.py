import json,tempfile,threading,unittest,urllib.request
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from kseo.serving_pd import merge_usage,Service
from kseo.serving_acceptance import audit_backend_usage
class PDTests(unittest.TestCase):
 def test_transfer_is_not_user_cache_saving_and_unknown_is_rejected(self):
  p=dict(prompt_tokens=99,completion_tokens=1,prompt_tokens_details=dict(cached_tokens=20));d=dict(prompt_tokens=100,completion_tokens=256,prompt_tokens_details=dict(cached_tokens=99));value=merge_usage(d,p);self.assertEqual(value['prompt_tokens_details']['cached_tokens'],20);self.assertEqual(value['kseo_pd_usage']['decode']['prompt_tokens_details']['cached_tokens'],99);self.assertEqual(d['prompt_tokens_details']['cached_tokens'],99)
  p['prompt_tokens_details']['cached_tokens']=None
  with self.assertRaises(ValueError):merge_usage(d,p)
 def test_creation_counts_p_once_and_only_adds_a_disjoint_d_tail(self):
  for incoming,p_created,d_created,expected in [(100,60,1,60),(99,59,1,60)]:
   p=dict(prompt_tokens=incoming,completion_tokens=1,prompt_tokens_details=dict(cached_tokens=20,created_cache_tokens=p_created));d=dict(prompt_tokens=100,completion_tokens=5,prompt_tokens_details=dict(cached_tokens=99,created_cache_tokens=d_created));native=merge_usage(d,p)
   self.assertEqual(native['prompt_tokens_details']['created_cache_tokens'],expected)
   answer=dict(usage=dict(input_tokens=20,output_tokens=5,cache_creation_input_tokens=60,cache_read_input_tokens=20),kseo_backend_usage=native,kseo_cache_profile='vllm_prefix_creation_v1');self.assertTrue(audit_backend_usage(answer,'vllm_prefix_creation_v1',True))
   native['prompt_tokens_details']['cached_tokens']=99;self.assertFalse(audit_backend_usage(answer,'vllm_prefix_creation_v1',True))
 def test_stream_and_nonstream_use_real_prefill_cache_and_descriptors(self):
  requests=[]
  class Backend(BaseHTTPRequestHandler):
   def log_message(self,*args):pass
   def do_POST(self):
    body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));requests.append(body)
    producer=body.get('kv_transfer_params',{}).get('do_remote_decode');usage=dict(prompt_tokens=100,completion_tokens=1 if producer else 256,prompt_tokens_details=dict(cached_tokens=0 if producer else 99))
    if body.get('stream'):
     self.send_response(200);self.end_headers();self.wfile.write(('data: '+json.dumps(dict(choices=[dict(text='synthetic',finish_reason='length')],usage=usage))+'\n\ndata: [DONE]\n\n').encode())
    else:
     value=dict(choices=[dict(text='synthetic',finish_reason='length')],usage=usage)
     if producer:value['kv_transfer_params']=dict(do_remote_prefill=True,remote_block_ids=[[1]],remote_engine_id='synthetic')
     raw=json.dumps(value).encode();self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
  with tempfile.TemporaryDirectory() as temp:
   backend=ThreadingHTTPServer(('127.0.0.1',0),Backend);bthread=threading.Thread(target=backend.serve_forever,daemon=True);bthread.start();url='http://127.0.0.1:'+str(backend.server_port)
   bridge=Service(('127.0.0.1',0),dict(prefill=url,decode=url,log=str(Path(temp)/'pd.jsonl')));thread=threading.Thread(target=bridge.serve_forever,daemon=True);thread.start()
   try:
    for stream in [False,True]:
     payload=dict(model='synthetic',prompt=[1]*100,max_tokens=256,min_tokens=256,stream=stream,stream_options=dict(include_usage=True));req=urllib.request.Request('http://127.0.0.1:'+str(bridge.server_port)+'/v1/completions',data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
     with urllib.request.urlopen(req,timeout=3) as response:raw=response.read().decode()
     value=json.loads(next(line[5:] for line in raw.splitlines() if line.startswith('data: {'))) if stream else json.loads(raw)
     self.assertEqual(value['usage']['prompt_tokens_details']['cached_tokens'],0)
    self.assertEqual(len(requests),4);self.assertEqual(requests[0]['min_tokens'],0);self.assertNotIn('stream_options',requests[0]);self.assertTrue(requests[1]['kv_transfer_params']['do_remote_prefill'])
   finally:bridge.shutdown();bridge.server_close();backend.shutdown();backend.server_close()
if __name__=='__main__':unittest.main()
