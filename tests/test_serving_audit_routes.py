"""路由证据的反例：分母、部署、协议和同ID辅助请求不能混淆。"""
import copy
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / 'tools/serving_audit_routes.py'
if not PATH.exists():
    PATH = ROOT / 'tools/serving_audit_routes_public_v1.py'
spec = importlib.util.spec_from_file_location('routing_auditor', PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class RouteAuditTests(unittest.TestCase):
    def fixtures(self):
        raw = [dict(request_id='r' + str(i), status='completed', http_status=200, deployment_id='owned') for i in range(3)]
        events = [dict(event='request', request_id='r' + str(i), path='/v1/completions', backend_id='a' if i < 2 else 'b',
                       http_status=200, error=None, route_reason='prefix_miss') for i in range(3)]
        return raw, events

    def audit(self, raw, events, **kwargs):
        return module.match_routes(raw, events, **{**dict(planned=3, deployment_id='owned', allowed_backends={'a', 'b'},
            protocol='openai_completions_v1'), **kwargs})

    def test_actual_backend_distribution(self):
        raw, events = self.fixtures()
        result = self.audit(raw, events)
        self.assertTrue(result['passed'])
        self.assertEqual(result['backend_request_counts'], {'a': 2, 'b': 1})
        self.assertEqual(result['joined_requests'], 3)

    def test_tokenization_and_other_client_ids_are_excluded(self):
        raw, events = self.fixtures()
        events += [{**events[0], 'path': '/tokenize'}, {**events[0], 'path': '/v1/messages/count_tokens'},
                   {**events[1], 'request_id': 'api-pressure-request'}]
        self.assertEqual(self.audit(raw, events)['joined_requests'], 3)

    def test_duplicate_inference_not_hidden(self):
        raw, events = self.fixtures()
        with self.assertRaises(ValueError):
            self.audit(raw, events + [copy.deepcopy(events[0])])

    def test_missing_gateway_footer_remains_pending(self):
        raw, events = self.fixtures()
        result = self.audit(raw, events[:-1])
        self.assertFalse(result['passed'])
        self.assertEqual(result['status'], 'PENDING_GATEWAY_LOG')
        self.assertEqual(result['missing_request_ids'], ['r2'])

    def test_unknown_backend_rejected(self):
        raw, events = self.fixtures()
        events[0]['backend_id'] = 'foreign'
        with self.assertRaises(ValueError):
            self.audit(raw, events)

    def test_other_deployment_rejected(self):
        raw, events = self.fixtures()
        raw[0]['deployment_id'] = 'other'
        with self.assertRaises(ValueError):
            self.audit(raw, events)

    def test_duplicate_client_ids_rejected(self):
        raw, events = self.fixtures()
        raw[0]['request_id'] = raw[1]['request_id']
        with self.assertRaises(ValueError):
            self.audit(raw, events)

    def test_zero_denominator_rejected(self):
        with self.assertRaises(ValueError):
            self.audit([], [], planned=0)

    def test_messages_cannot_inherit_completion_routes(self):
        raw, events = self.fixtures()
        self.assertFalse(self.audit(raw, events, protocol='kseo_messages_v1')['passed'])
        for event in events:
            event['path'] = '/v1/messages'
        self.assertTrue(self.audit(raw, events, protocol='kseo_messages_v1')['passed'])

    def test_proxy_error_cannot_be_reported_as_success(self):
        raw, events = self.fixtures()
        events[0]['error'] = 'client_disconnected'
        with self.assertRaises(ValueError):
            self.audit(raw, events)


if __name__ == '__main__':
    unittest.main()
