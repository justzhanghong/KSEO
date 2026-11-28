"""Actual localHTTP rejection evidence; CPU only, no model or capacity credit."""
from pathlib import Path
import http.server
import hashlib
import json
import tempfile
import threading
import unittest

import test_serving_agentx_auditor as fixture
from kseo import serving_agentx_auditor as auditor
from kseo.serving_agentx_point import execute
from kseo.serving_curve import next_concurrency


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert payload['prompt'] == [10, 11]
        with self.server.counter_lock:
            self.server.counter += 1
            count = self.server.counter
        if count % 2:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            for value in [dict(choices=[dict(text='x', finish_reason=None)]),
                          dict(choices=[dict(text='y', finish_reason='length')],
                               usage=dict(prompt_tokens=2, completion_tokens=2, prompt_tokens_details=dict(cached_tokens=0)))]:
                self.wfile.write(b'data: ' + json.dumps(value).encode() + b'\n\n')
            self.wfile.write(b'data: [DONE]\n\n')
            self.wfile.flush()
            return
        mode = self.server.mode
        value = dict(type='error', error=dict(type='rate_limit_error', message='admission capacity exceeded'),
                     request_id=self.headers['X-Request-Id'])
        status, mime = 429, 'application/json'
        if mode == 'wrong_id':
            value['request_id'] = 'not-the-original-request'
        elif mode == 'duplicate_id':
            value['error']['message'] = 'duplicate active request ID'
        elif mode == 'wrong_type':
            value['error']['type'] = 'api_error'
        elif mode == 'bad_mime':
            mime = 'text/plain'
        elif mode == 'server_error':
            status = 500
        body = b'not-json' if mode == 'bad_json' else json.dumps(value).encode()
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class AdmissionCurveTests(unittest.TestCase):
    def capture(self, mode='normal', policy='kseo_admission_429_v1'):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cold = root / 'cold.json'
            cold.write_text(json.dumps(dict(ready_wall_time=0)))
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            server.counter = 0
            server.counter_lock = threading.Lock()
            server.mode = mode
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                config = dict(mode='synthetic', duration_seconds=.2, concurrency=4, max_http_inflight=16,
                              seed=0, model='cpu-rejection-fixture', endpoint='http://127.0.0.1:' + str(server.server_port) + '/v1/completions',
                              request_timeout_seconds=3, case_id='cpu-only-point', gpu_count=1,
                              cold_start_evidence=dict(path=str(cold), sha256=auditor.sha(cold)))
                if policy is not None:
                    asset = root / 'policy.json'
                    asset.write_text(json.dumps(dict(normal_overload_policy=policy)))
                    config['assets'] = dict(audit_policy=dict(path=str(asset), sha256=auditor.sha(asset)))
                out = root / 'point'
                execute(config, out, fixture.Work())
                result = auditor.audit_core(out, config, fixture.Expected())
                self.assertFalse(result['measurement_verified'])
                self.assertGreater(result['statistics']['valid_requests'], 0)
                return result['statistics']
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def test_original_typed_admission_http_is_classified_and_denominator_unchanged(self):
        stats = self.capture()
        self.assertGreater(stats['failures']['http_429'], 0)
        self.assertEqual(stats['normal_overload_rejections'], stats['failures'])
        self.assertEqual(stats['technical_failures'], {})
        self.assertEqual(stats['posted_requests'], stats['valid_requests'] + stats['failures']['http_429'])
        self.assertLess(stats['success_rate'], 1)

    def test_legacy_policy_does_not_reclassify_any_rejection(self):
        stats = self.capture(policy=None)
        self.assertEqual(stats['failure_policy'], 'stop_on_any_error_v1')
        self.assertEqual(stats['normal_overload_rejections'], {})
        self.assertEqual(stats['technical_failures'], stats['failures'])

    def test_bad_error_body_id_mime_or_status_cannot_be_normal_overload(self):
        for mode in ('wrong_id', 'duplicate_id', 'wrong_type', 'bad_mime', 'bad_json', 'server_error'):
            with self.subTest(mode=mode):
                stats = self.capture(mode)
                self.assertEqual(stats['normal_overload_rejections'], {})
                self.assertEqual(stats['technical_failures'], stats['failures'])

    def test_verified_normal_rejection_is_a_failing_upper_point_then_refines_once(self):
        # Synthetic planner decisions only; these flags do not grantGPU credit.
        overloaded = dict(concurrency=64, latency_slo_pass=True, failures={'http_429': 2},
                          normal_overload_rejections={'http_429': 2}, technical_failures={},
                          failure_policy='kseo_admission_429_v1', measurement_verified=True)
        plan = next_concurrency([overloaded], initial_step=64)
        self.assertEqual(plan['next_concurrency'], 32)
        passing = dict(concurrency=32, latency_slo_pass=True, failures={}, measurement_verified=True)
        plan = next_concurrency([overloaded, passing], initial_step=64)
        self.assertEqual(plan['next_concurrency'], 48)
        self.assertEqual(plan['slo_bracket'], [32, 64])

    def test_unknown_or_inconsistent_classification_stops_scan(self):
        base = dict(concurrency=64, latency_slo_pass=True, failures={'http_429': 2},
                    normal_overload_rejections={'http_429': 2}, technical_failures={},
                    failure_policy='kseo_admission_429_v1', measurement_verified=True)
        variants = [dict(base, failure_policy='stop_on_any_error_v1'),
                    dict(base, normal_overload_rejections={'http_429': 3}),
                    dict(base, normal_overload_rejections={'http_429': True}),
                    dict(base, technical_failures={'http_429': 1}),
                    dict(base, measurement_verified=False)]
        for point in variants:
            with self.subTest(point=point):
                self.assertEqual(next_concurrency([point], initial_step=64)['status'], 'EVIDENCE_OR_TECHNICAL_FAILURE')

    def test_mixed_capacity_and_technical_failure_never_drives_refinement(self):
        point = dict(concurrency=64, latency_slo_pass=True, failures={'http_429': 2, 'http_500': 1},
                     normal_overload_rejections={'http_429': 2}, technical_failures={'http_500': 1},
                     failure_policy='kseo_admission_429_v1', measurement_verified=True)
        self.assertEqual(next_concurrency([point], initial_step=64)['status'], 'EVIDENCE_OR_TECHNICAL_FAILURE')

    def test_unknown_policy_rejected_by_pre_point_frozen_policy_validator(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = Path(auditor.__file__).resolve().parents[2]
            files = {'src/kseo/' + name + '.py': auditor.sha(repo / 'src/kseo' / (name + '.py'))
                     for name in ('__init__', 'util', 'serving_measure', 'serving_cache_evaluator', 'serving_acceptance', 'serving_agentx_auditor', 'serving_host_clock')}
            manifest = root / 'manifest.json'
            manifest.write_text(json.dumps(dict(root=str(repo), files=files,
                source_sha256=hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest())))
            policy = dict(schema='agentx_audit_policy_v2', phase='best_final_curve', duration_seconds=1200,
                          minimum_concurrency=4, concurrency_grid=4, slo=dict(p90_ttft_seconds=10, p90_tpot_ms=50),
                          max_resource_gap_seconds=15, max_wall_clock_offset_change_seconds=1,
                          auditor_sha256=auditor.sha(Path(auditor.__file__)), normal_overload_policy='kseo_admission_429_v1')
            policy['host_clock'] = dict(profile='owned_backend_http_date_v1', health_url='http://fixture/health',
                                       max_abs_offset_seconds=15, max_offset_change_seconds=2, max_uncertainty_seconds=3)
            platform = root / 'platform.json'
            platform.write_text(json.dumps(dict(backend=dict(health_url='http://fixture/health'))))
            asset = root / 'policy.json'
            asset.write_text(json.dumps(policy))
            config = dict(assets=dict(service_platform_config=dict(path=str(platform),sha256=auditor.sha(platform)),
                                     audit_policy=dict(path=str(asset), sha256=auditor.sha(asset)),
                                     auditor_source=dict(path=auditor.__file__, sha256=policy['auditor_sha256']),
                                     evaluator_source_manifest=dict(path=str(manifest), sha256=auditor.sha(manifest))))
            auditor.audit_policy(config)
            policy['normal_overload_policy'] = 'all429-are-capacity'
            asset.write_text(json.dumps(policy))
            config['assets']['audit_policy']['sha256'] = auditor.sha(asset)
            with self.assertRaises(AssertionError):
                auditor.audit_policy(config)


if __name__ == '__main__':
    unittest.main(verbosity=2)
