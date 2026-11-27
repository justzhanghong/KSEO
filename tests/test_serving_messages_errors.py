"""Real CPU HTTP fault fixtures, with no model processes or GPU requests."""
import json,tempfile,threading,unittest,urllib.error,urllib.request
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from kseo.serving_api import Service


class FaultBackend(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_POST(self):
        data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        mode=self.server.mode
        if self.path in ('/tokenize','/v1/messages/count_tokens'):
            if mode=='tokenizer-500':status=500;body=dict(error=dict(type='InternalServerError',message='CPU tokenizer fault'))
            else:
                status=200;body=dict(input_tokens=10) if self.path.startswith('/v1/') else dict(count=True if mode=='invalid-count' else 10)
            self.send_response(status);self.end_headers();self.wfile.write(json.dumps(body).encode());return
        if mode=='sse-error':
            self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
            first=dict(id='cpu-response',model=data['model'],choices=[dict(delta=dict(content='hello'),finish_reason=None)])
            self.wfile.write(('data: '+json.dumps(first)+'\n\n'+'data: '+json.dumps(dict(error=dict(type='InternalServerError',message='CPU stream fault')))+'\n\n').encode());return
        status=429 if mode=='anthropic' else 500 if mode in ('html-500','tokenizer-500','invalid-count') else int(mode)
        if mode=='html-500':raw=b'<html>CPU fixture fault</html>'
        elif mode=='anthropic':raw=b'{"type":"error","error":{"type":"rate_limit_error","message":"CPU original","details":{"error_code":"fixture"}},"request_id":"original-model-id"}'
        else:raw=json.dumps(dict(error=dict(type='OpenAIError',message='CPU upstream fault',code=status))).encode()
        self.server.last_error=raw
        self.send_response(status);self.send_header('Content-Type','text/html' if mode=='html-500' else 'application/json');self.send_header('Retry-After','3');self.send_header('X-Should-Retry','false');self.end_headers();self.wfile.write(raw)


class MessagesErrorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.backend=ThreadingHTTPServer(('127.0.0.1',0),FaultBackend);self.backend.mode='500'
        self.backend.daemon_threads=False
        threading.Thread(target=self.backend.serve_forever,daemon=True).start()
        common=dict(cache_usage_profile='vllm_automatic_prefix_cache_v1',host='127.0.0.1',port=0,context_length=64,max_requests=2,max_reserved_tokens=128)
        self.model=Service(dict(common,service_role='model_service',messages_model_profile='qwen3_5_native_v1',served_model='cpu-model',upstream='http://127.0.0.1:'+str(self.backend.server_port),log=str(self.root/'model.jsonl')))
        self.model.daemon_threads=False
        threading.Thread(target=self.model.serve_forever,daemon=True).start()
        self.front=Service(dict(common,service_role='admission_frontend',messages_passthrough=True,upstream='http://127.0.0.1:'+str(self.model.server_port),log=str(self.root/'front.jsonl')))
        self.front.daemon_threads=False
        threading.Thread(target=self.front.serve_forever,daemon=True).start()

    def tearDown(self):
        for server in [self.front,self.model,self.backend]:server.shutdown();server.server_close()
        for server in [self.front,self.model]:
            state=server.admission.snapshot();self.assertEqual(state['active_requests'],0);self.assertEqual(state['acquired_total'],state['released_total'])
        self.temp.cleanup()

    def post(self,service,*,stream=False,path='/v1/messages',payload=None,key='cpu-error-request'):
        if payload is None:payload=dict(model='cpu-model',max_tokens=2,stream=stream,messages=[dict(role='user',content='hello')])
        request=urllib.request.Request('http://127.0.0.1:'+str(service.server_port)+path,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json','X-Request-Id':key})
        try:response=urllib.request.urlopen(request,timeout=3)
        except urllib.error.HTTPError as exc:response=exc
        with response:return response.status,response.read(),dict(response.headers)

    def test_model_errors_and_tokenizer_failures_keep_status_and_anthropic_shape(self):
        for mode,status,kind in [('400',400,'invalid_request_error'),('429',429,'rate_limit_error'),('500',500,'api_error'),('504',504,'timeout_error'),('html-500',500,'api_error'),('tokenizer-500',500,'api_error')]:
            self.backend.mode=mode
            for target in [self.model,self.front]:
                for stream in [False,True]:
                    with self.subTest(mode=mode,front=target is self.front,stream=stream):
                        actual,raw,headers=self.post(target,stream=stream);body=json.loads(raw)
                        self.assertEqual(actual,status);self.assertEqual(body['type'],'error');self.assertEqual(body['error']['type'],kind);self.assertTrue(body['error']['message']);self.assertEqual(body['request_id'],'cpu-error-request')
                        if mode!='tokenizer-500':self.assertEqual(headers['Retry-After'],'3');self.assertEqual(headers['X-Should-Retry'],'false')

    def test_frontend_keeps_original_model_error_bytes_and_headers(self):
        self.backend.mode='anthropic';self.front.config['upstream']='http://127.0.0.1:'+str(self.backend.server_port)
        for stream in [False,True]:
            status,raw,headers=self.post(self.front,stream=stream)
            self.assertEqual(status,429);self.assertEqual(raw,self.backend.last_error);self.assertEqual(json.loads(raw)['request_id'],'original-model-id');self.assertEqual(headers['Retry-After'],'3')

    def test_stream_fault_is_forwarded_once_and_never_becomes_message_stop(self):
        self.backend.mode='sse-error'
        for target in [self.model,self.front]:
            status,raw,_=self.post(target,stream=True);self.assertEqual(status,200)
            self.assertEqual(raw.count(b'event: error\n'),1);self.assertNotIn(b'event: message_stop',raw)
            events=[json.loads(line[5:]) for line in raw.decode().splitlines() if line.startswith('data:')]
            errors=[event for event in events if event['type']=='error'];self.assertEqual(len(errors),1);self.assertEqual(errors[0]['error']['type'],'api_error');self.assertEqual(errors[0]['request_id'],'cpu-error-request')

    def test_openai_endpoint_keeps_backend_error_body(self):
        self.backend.mode='500'
        status,raw,_=self.post(self.model,path='/v1/completions',payload=dict(model='cpu-model',prompt=[1]*10,max_tokens=2))
        self.assertEqual(status,500);self.assertEqual(raw,self.backend.last_error);self.assertNotIn('type',json.loads(raw))

    def test_invalid_tokenizer_count_is_bad_gateway_before_admission(self):
        self.backend.mode='invalid-count'
        for target in [self.model,self.front]:
            status,raw,_=self.post(target);self.assertEqual(status,502);self.assertEqual(json.loads(raw)['error']['type'],'api_error')
        self.assertEqual(self.model.admission.snapshot()['acquired_total'],0);self.assertEqual(self.front.admission.snapshot()['acquired_total'],0)

    def test_tokenizer_connection_failure_keeps_502_through_frontend(self):
        self.model.config['upstream']='http://127.0.0.1:1'
        for target in [self.model,self.front]:
            status,raw,_=self.post(target);body=json.loads(raw);self.assertEqual(status,502);self.assertEqual(body['error']['type'],'api_error');self.assertEqual(body['request_id'],'cpu-error-request')

    def test_count_tokens_failure_keeps_500_through_frontend(self):
        self.backend.mode='tokenizer-500'
        for target in [self.model,self.front]:
            status,raw,_=self.post(target,path='/v1/messages/count_tokens');self.assertEqual(status,500);self.assertEqual(json.loads(raw)['error']['type'],'api_error')


if __name__=='__main__':unittest.main()
