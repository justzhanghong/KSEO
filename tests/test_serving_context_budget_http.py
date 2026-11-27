"""本地HTTP合成后端；验证预算/错误契约，不访问模型或GPU。"""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from kseo.serving_api import Service
from kseo.serving_messages_measure import measure_messages


class Backend(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append((self.path, payload))
        prompt = payload.get('prompt')
        incoming = len(prompt) if isinstance(prompt, list) else 5
        if self.path == '/tokenize':
            result = dict(count=incoming)
        elif self.path == '/v1/messages/count_tokens':
            result = dict(input_tokens=incoming)
        else:
            n = payload['max_tokens']
            usage = dict(prompt_tokens=incoming, completion_tokens=n,
                         prompt_tokens_details=dict(cached_tokens=0))
            if self.path == '/v1/messages':
                result = dict(type='message', role='assistant', content=[dict(type='text', text='x' * n)],
                              stop_reason='max_tokens', usage=dict(input_tokens=incoming, output_tokens=n,
                              cache_read_input_tokens=0, cache_creation_input_tokens=0), kseo_backend_usage=usage)
            else:
                choice = dict(finish_reason='length')
                choice.update(text='x' * n) if self.path == '/v1/completions' else choice.update(message=dict(content='x' * n))
                result = dict(id='cpu-fixture', model='mock', choices=[choice], usage=usage)
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ContextBudgetHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.backend = ThreadingHTTPServer(('127.0.0.1', 0), Backend)
        self.backend.requests = []
        self.serve(self.backend)

    def serve(self, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def service(self, passthrough=False):
        config = dict(host='127.0.0.1', port=0, upstream=f'http://127.0.0.1:{self.backend.server_port}',
                      max_requests=4, max_reserved_tokens=48, context_length=12,
                      cache_usage_profile='vllm_automatic_prefix_cache_v1',
                      log=str(Path(self.tmp.name) / ('frontend.log' if passthrough else 'model.log')))
        if passthrough:
            config.update(service_role='admission_frontend', messages_passthrough=True)
        else:
            config.update(service_role='model_service', messages_model_profile='qwen3_5_native_v1')
        return self.serve(Service(config))

    def post(self, service, path, payload):
        request = urllib.request.Request(f'http://127.0.0.1:{service.server_port}' + path,
                                         data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, response.headers.get('Content-Type'), json.load(response)

    def test_messages_over_budget_is_rejected_before_generation_in_both_service_roles(self):
        for passthrough in (False, True):
            service = self.service(passthrough)
            for streaming in (False, True):
                payload = dict(model='mock', messages=[dict(role='user', content='hello')],
                               max_tokens=8, thinking=dict(type='enabled', budget_tokens=5), stream=streaming)
                code, content_type, body = self.post(service, '/v1/messages', payload)
                self.assertEqual((code, content_type), (400, 'application/json'))
                self.assertEqual(body['type'], 'error')
                self.assertEqual(body['error']['type'], 'invalid_request_error')
                self.assertEqual(body['error']['code'], 'context_length_exceeded')
                self.assertEqual(service.admission.snapshot()['acquired_total'], 0)
            self.assertTrue(all(path in ('/tokenize', '/v1/messages/count_tokens')
                                for path, _ in self.backend.requests))

    def test_exact_completions_boundary_keeps_original_budget_and_releases(self):
        service = self.service()
        code, _, body = self.post(service, '/v1/completions', dict(model='mock', prompt=[7] * 10, max_tokens=2))
        self.assertEqual(code, 200)
        self.assertEqual(body['usage']['completion_tokens'], 2)
        self.assertEqual(self.backend.requests[-1][1]['max_tokens'], 2)
        deadline = time.monotonic() + 1
        while service.admission.snapshot()['active_requests'] and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertEqual(service.admission.snapshot()['acquired_total'], 1)
        self.assertEqual(service.admission.snapshot()['released_total'], 1)

    def test_valid_messages_preserves_output_and_numeric_thinking_budget(self):
        for passthrough in (False, True):
            service = self.service(passthrough)
            code, _, _ = self.post(service, '/v1/messages', dict(model='mock', messages=[dict(role='user', content='hello')],
                                   max_tokens=7, thinking=dict(type='enabled', budget_tokens=5)))
            self.assertEqual(code, 200)
            forwarded = self.backend.requests[-1][1]
            self.assertEqual(forwarded['max_tokens'], 7)
            self.assertEqual(forwarded['thinking']['budget_tokens'] if passthrough else forwarded['thinking_token_budget'], 5)

    def test_stream_collector_preserves_actual_error_body_for_independent_reclassification(self):
        service = self.service()
        row = dict(request_id='cpu-over-budget', input_tokens=5, payload=dict(model='mock', max_tokens=8,
                   messages=[dict(role='user', content='hello')]))
        result = measure_messages(row, f'http://127.0.0.1:{service.server_port}/v1/messages', timeout=5)
        body = base64.b64decode(result['http_error_body_base64'], validate=True)
        self.assertEqual((result['status'], result['http_status']), ('failed', 400))
        self.assertEqual(result['http_error_body_sha256'], hashlib.sha256(body).hexdigest())
        self.assertEqual(json.loads(body)['error']['code'], 'context_length_exceeded')
        self.assertEqual(result['http_error_content_type'], 'application/json')
        self.assertIsNone(result['first_output_monotonic'])

    def test_unrelated_invalid_thinking_is_not_labeled_context_rejection(self):
        service = self.service()
        code, _, body = self.post(service, '/v1/messages', dict(model='mock', max_tokens=8,
                           messages=[dict(role='user', content='hello')], thinking=dict(type='disabled', budget_tokens=5)))
        self.assertEqual(code, 400)
        self.assertEqual(body['error']['type'], 'invalid_request_error')
        self.assertNotIn('code', body['error'])
        self.assertEqual(service.admission.snapshot()['acquired_total'], 0)


if __name__ == '__main__':
    unittest.main()
