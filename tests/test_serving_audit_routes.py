"""路由证据的反例：分母、部署、协议和同ID辅助请求不能混淆。"""
import copy
import importlib.util
import json
import tempfile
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


class DeploymentReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = (Path(self.tmp.name) / 'run').resolve()
        self.trial = self.root / 'steps/search/group-0-config'
        self.trial.mkdir(parents=True)
        self.identity = dict(run_id='owned-run', contract_sha256='a' * 64)
        self.runtime = dict(deployment_id='chosen', image='image@sha256:' + 'b' * 64,
                            gpu_uuids=['owned-gpu'], effective_config_sha256='c' * 64)

    def receipt(self, phase, *, runtime=None, identity=None):
        runtime = copy.deepcopy(self.runtime if runtime is None else runtime)
        identity = copy.deepcopy(self.identity if identity is None else identity)
        folder = self.trial / phase
        folder.mkdir(exist_ok=True)
        path = folder / 'result.json'
        path.write_text(json.dumps(dict(kind='measured', passed=True, runtime=runtime, identity=identity)))
        log = folder / ('deployment-' + runtime['deployment_id']) / 'gateway/logs/gateway_requests.jsonl'
        log.parent.mkdir(parents=True)
        log.write_text('{}\n')
        return path, log

    def locate(self):
        return module.gateway_log_for_deployment(self.root, self.trial, self.runtime, self.identity)

    def test_direct_deploy_receipt_is_selected(self):
        receipt, log = self.receipt('deploy')
        selected, binding = self.locate()
        self.assertEqual(selected, log)
        self.assertEqual(binding['phase'], 'deploy')
        self.assertEqual(binding['result_sha256'], module.sha(receipt))

    def test_oracle_reset_selects_new_deployment(self):
        self.receipt('deploy', runtime={**self.runtime, 'deployment_id': 'oracle-only'})
        receipt, log = self.receipt('benchmark_deploy')
        selected, binding = self.locate()
        self.assertEqual(selected, log)
        self.assertEqual(binding['phase'], 'benchmark_deploy')

    def test_runtime_mismatch_is_rejected(self):
        self.receipt('deploy', runtime={**self.runtime, 'image': 'another-image'})
        with self.assertRaises(ValueError):
            self.locate()

    def test_run_identity_mismatch_is_rejected(self):
        self.receipt('deploy', identity={**self.identity, 'run_id': 'foreign-run'})
        with self.assertRaises(ValueError):
            self.locate()

    def test_no_matching_deployment_is_rejected(self):
        self.receipt('deploy', runtime={**self.runtime, 'deployment_id': 'oracle-only'})
        with self.assertRaises(ValueError):
            self.locate()

    def test_duplicate_matching_receipts_are_rejected(self):
        self.receipt('deploy')
        self.receipt('benchmark_deploy')
        with self.assertRaises(ValueError):
            self.locate()

    def test_failed_lifecycle_receipt_is_rejected(self):
        path, _ = self.receipt('deploy')
        value = json.loads(path.read_text())
        value['passed'] = False
        path.write_text(json.dumps(value))
        with self.assertRaises(ValueError):
            self.locate()

    def test_gateway_symlink_escape_is_rejected(self):
        _, log = self.receipt('deploy')
        foreign = Path(self.tmp.name) / 'foreign.log'
        foreign.write_text('{}\n')
        log.unlink()
        log.symlink_to(foreign)
        with self.assertRaises(ValueError):
            self.locate()

    def test_receipt_symlink_escape_is_rejected(self):
        path, _ = self.receipt('deploy')
        foreign = Path(self.tmp.name) / 'foreign.json'
        foreign.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(foreign)
        with self.assertRaises(ValueError):
            self.locate()

    def test_unsafe_deployment_identifier_is_rejected(self):
        self.runtime['deployment_id'] = '../foreign'
        with self.assertRaises(ValueError):
            self.locate()


if __name__ == '__main__':
    unittest.main()
