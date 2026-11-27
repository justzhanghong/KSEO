"""CPU-only synthetic HTTP protocol checks; never a model validation result."""
import json,threading,unittest,urllib.request,urllib.error,tempfile
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from kseo.serving_api import Service

class Backend(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        text='vllm:time_to_first_token_seconds_count 1\nvllm:inter_token_latency_seconds_count 1\nvllm:num_requests_running 0\nvllm:num_requests_waiting 0\n';self.send_response(200);self.end_headers();self.wfile.write(text.encode())
    def do_POST(self):
        data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.last_payload=data
        if self.path=='/tokenize':result=dict(count=10)
        else:
            usage=dict(prompt_tokens=10,completion_tokens=2,prompt_tokens_details=dict(cached_tokens=6))
            if hasattr(self.server,'created_tokens'):usage['prompt_tokens_details']['created_cache_tokens']=self.server.created_tokens
            result=dict(id='synthetic-response',model='synthetic',choices=[dict(message=dict(content='done',reasoning_content='why'),finish_reason='length')],usage=usage)
            if data.get('stream'):
                self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
                for delta in [dict(reasoning_content='why'),dict(content='done')]:
                    self.wfile.write(('data: '+json.dumps(dict(id='synthetic-response',model='synthetic',choices=[dict(delta=delta,finish_reason=None)]))+'\n\n').encode())
                self.wfile.write(('data: '+json.dumps(dict(id='synthetic-response',model='synthetic',choices=[dict(delta={},finish_reason='length')],usage=usage))+'\n\ndata: [DONE]\n\n').encode());return
        self.send_response(200);self.end_headers();self.wfile.write(json.dumps(result).encode())

class HTTPIntegration(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.backend=ThreadingHTTPServer(('127.0.0.1',0),Backend);threading.Thread(target=self.backend.serve_forever,daemon=True).start()
        self.service=Service(dict(cache_usage_profile='vllm_automatic_prefix_cache_v1',host='127.0.0.1',port=0,upstream='http://127.0.0.1:'+str(self.backend.server_port),context_length=12,max_requests=2,max_reserved_tokens=24,log=str(Path(self.temp.name)/'requests.jsonl')));threading.Thread(target=self.service.serve_forever,daemon=True).start();self.url='http://127.0.0.1:'+str(self.service.server_port)
    def tearDown(self):
        self.service.shutdown();self.service.server_close();self.backend.shutdown();self.backend.server_close();self.temp.cleanup()
    def request(self,path,payload=None):
        req=urllib.request.Request(self.url+path,data=json.dumps(payload).encode() if payload is not None else None,headers={'Content-Type':'application/json'})
        try:r=urllib.request.urlopen(req,timeout=3)
        except urllib.error.HTTPError as e:r=e
        with r:return r.status,r.read()
    def test_actual_http_messages_stream_metrics_and_reservation(self):
        status,body=self.request('/v1/messages',dict(model='synthetic',max_tokens=2,messages=[dict(role='user',content='text')]))
        self.assertEqual(status,200);self.assertEqual(json.loads(body)['usage'],dict(input_tokens=4,output_tokens=2,cache_creation_input_tokens=0,cache_read_input_tokens=6))
        status,body=self.request('/v1/messages',dict(model='synthetic',max_tokens=2,stream=True,messages=[dict(role='user',content='text')]))
        self.assertEqual(status,200);self.assertIn(b'"thinking_delta"',body);self.assertIn(b'"cache_read_input_tokens": 6',body);self.assertIn(b'event: message_stop',body)
        self.assertEqual(self.request('/metrics'),self.request('/v1/metrics'))
        admission=json.loads(self.request('/admission')[1]);self.assertEqual(admission['active_requests'],0);self.assertEqual(admission['acquired_total'],admission['released_total'])
        events=[json.loads(line) for line in (Path(self.temp.name)/'requests.jsonl').read_text().splitlines()]
        self.assertEqual((events[0]['requested_output_tokens'],events[0]['effective_output_tokens']),(2,2));self.assertEqual(events[0]['reservation_order'],'tokenize,validate_budget,reserve,upstream')
        status,body=self.request('/v1/messages',dict(model='synthetic',max_tokens=30,messages=[dict(role='user',content='text')]))
        self.assertEqual(status,400);self.assertEqual(json.loads(body)['error']['code'],'context_length_exceeded')
        self.assertEqual(self.service.admission.snapshot()['acquired_total'],admission['acquired_total'])
    def test_real_http_rejects_context_before_reservation(self):
        status,_=self.request('/v1/completions',dict(model='synthetic',prompt=[1]*12,max_tokens=1));self.assertEqual(status,400);self.assertEqual(self.service.admission.snapshot()['acquired_total'],0)
        self.service.config['upstream']='http://127.0.0.1:1'
        self.assertEqual(self.request('/metrics')[0],502);self.assertEqual(self.request('/v1/metrics')[0],502)
    def test_native_creation_stream_nonstream_and_unknown_passthrough(self):
        self.service.config['cache_usage_profile']='vllm_prefix_creation_v1';self.backend.created_tokens=3
        for stream in (False,True):
            status,body=self.request('/v1/messages',dict(model='synthetic',max_tokens=2,stream=stream,messages=[dict(role='user',content='text')]))
            self.assertEqual(status,200)
            answer=next(json.loads(line[5:]) for line in body.decode().splitlines() if line.startswith('data:') and json.loads(line[5:]).get('type')=='message_delta') if stream else json.loads(body)
            self.assertEqual(answer['usage'],dict(input_tokens=1,output_tokens=2,cache_creation_input_tokens=3,cache_read_input_tokens=6));self.assertEqual(answer['kseo_backend_usage']['prompt_tokens_details']['created_cache_tokens'],3)
        self.backend.created_tokens=None
        self.assertEqual(self.request('/v1/messages',dict(model='synthetic',max_tokens=2,messages=[dict(role='user',content='text')]))[0],400)
        status,body=self.request('/v1/completions',dict(model='synthetic',max_tokens=2,prompt=[1]*10));self.assertEqual(status,200);self.assertIsNone(json.loads(body)['usage']['prompt_tokens_details']['created_cache_tokens'])
    def test_native_profile_image_tool_result_and_actual_count_endpoint(self):
        self.service.config.update(messages_model_profile='qwen3_5_native_v1',service_role='model_service',served_model='synthetic')
        image=dict(type='image',source=dict(type='base64',media_type='image/png',data='eA=='))
        payload=dict(model='synthetic',max_tokens=2,messages=[dict(role='user',content=[dict(type='tool_result',tool_use_id='read',content=[image])])],thinking=dict(type='adaptive'))
        status,body=self.request('/v1/messages?beta=true',payload)
        self.assertEqual(status,200)
        sent=self.backend.last_payload
        self.assertEqual(sent['messages'][0]['role'],'tool')
        self.assertEqual(sent['messages'][0]['content'][0]['image_url']['url'],'data:image/png;base64,eA==')
        self.assertTrue(sent['chat_template_kwargs']['enable_thinking'])
        self.assertEqual(json.loads(self.request('/v1/messages/count_tokens',payload)[1]),dict(input_tokens=10))
        self.assertEqual(self.request('/v1/messages/count_tokens',dict(payload,model='wrong'))[0],404)
    def test_admission_frontend_does_not_convert_native_messages(self):
        from unittest.mock import patch
        from kseo.serving_api import messages_to_chat
        self.service.config.update(messages_model_profile='qwen3_5_native_v1',service_role='model_service')
        front=Service(dict(cache_usage_profile='vllm_automatic_prefix_cache_v1',messages_passthrough=True,
            service_role='admission_frontend',host='127.0.0.1',port=0,upstream=self.url,context_length=12,
            max_requests=2,max_reserved_tokens=24,log=str(Path(self.temp.name)/'front.jsonl')))
        threading.Thread(target=front.serve_forever,daemon=True).start();previous=self.url;self.url='http://127.0.0.1:'+str(front.server_port)
        try:
            payload=dict(model='synthetic',max_tokens=2,thinking=dict(type='adaptive'),messages=[dict(role='user',content='text')])
            with patch('kseo.serving_api.messages_to_chat',wraps=messages_to_chat) as converter:
                for stream in [False,True]:
                    status,body=self.request('/v1/messages?beta=true',dict(payload,stream=stream))
                    self.assertEqual(status,200)
                    if stream:self.assertIn(b'event: message_stop',body)
                    else:self.assertEqual(json.loads(body)['type'],'message')
                self.assertEqual(len(converter.call_args_list),4)
                self.assertTrue(all(call.args[1]=='qwen3_5_native_v1' for call in converter.call_args_list))
            self.assertEqual(front.admission.snapshot()['active_requests'],0)
            self.assertEqual(front.admission.snapshot()['acquired_total'],2)
        finally:
            self.url=previous;front.shutdown();front.server_close()
    def test_protocol_conversion_cannot_be_assigned_to_admission_frontend(self):
        with self.assertRaises(ValueError):
            Service(dict(cache_usage_profile='vllm_automatic_prefix_cache_v1',messages_model_profile='qwen3_5_native_v1',service_role='admission_frontend'))
    def test_metrics_collection_can_use_model_sources_without_gateway_changes(self):
        self.service.config['metrics_backends']={'model-a':{'metrics_url':'http://127.0.0.1:'+str(self.backend.server_port)+'/metrics'}}
        a=self.request('/metrics');b=self.request('/v1/metrics')
        self.assertEqual(a,b);self.assertEqual(a[0],200)
        self.assertIn(b'kseo_backend="model-a"',a[1])

    def test_metrics_registry_tracks_dynamic_failure_and_recovery_read_only(self):
        class Registry(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                self.server.paths.append(self.path)
                self.send_response(200);self.end_headers()
                self.wfile.write(json.dumps(self.server.payload).encode())
        registry=ThreadingHTTPServer(('127.0.0.1',0),Registry)
        registry.paths=[]
        source={'metrics_url':'http://127.0.0.1:'+str(self.backend.server_port)+'/metrics'}
        registry.payload={'backends':{'real-model':source}}
        threading.Thread(target=registry.serve_forever,daemon=True).start()
        self.service.config.update(metrics_registry_url='http://127.0.0.1:'+str(registry.server_port)+'/gateway/backends',
                                   metrics_backends={'stale':source})
        try:
            self.assertIn(b'kseo_backend="real-model"',self.request('/metrics')[1])
            registry.payload['backends']['failed-model']={'metrics_url':'http://127.0.0.1:1/metrics','state':'unhealthy'}
            for path in ['/metrics','/v1/metrics']:self.assertEqual(self.request(path)[0],502)
            del registry.payload['backends']['failed-model']
            for path in ['/metrics','/v1/metrics']:self.assertEqual(self.request(path)[0],200)
            for malformed in [{}, {'backends':{}}, {'backends':{'x':{}}}, {'backends':{'x':{'metrics_url':'file:///unknown'}}}]:
                registry.payload=malformed
                self.assertEqual(self.request('/metrics')[0],502)
            self.assertTrue(registry.paths)
            self.assertEqual(set(registry.paths),{'/gateway/backends'})
        finally:
            registry.shutdown();registry.server_close()

if __name__=='__main__':unittest.main()
