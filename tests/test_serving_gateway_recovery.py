"""取消负载后的阶段隔离回归；所有输入都是 CPU synthetic fixture。"""
import copy
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kseo.serving_acceptance import Acceptance, audit_api, gateway_recovered


def snapshot():
    return {'backends': {'instance': dict(state='healthy', cooldown_until=90,
                                         inflight=0, running=0.0, waiting=0.0)}}


class GatewayRecoveryTests(unittest.TestCase):
    def test_every_registered_backend_must_be_healthy_idle_and_outside_cooldown(self):
        ready = snapshot()
        self.assertTrue(gateway_recovered(ready, 100))
        ready['backends']['second'] = dict(ready['backends']['instance'])
        for field, value in [('state', 'recovering'), ('cooldown_until', 101),
                             ('inflight', 1), ('running', 1), ('waiting', 1)]:
            bad = copy.deepcopy(ready)
            bad['backends']['second'][field] = value
            self.assertFalse(gateway_recovered(bad, 100), field)

    def test_missing_unknown_and_nonfinite_values_cannot_prove_recovery(self):
        for bad in [None, [], {}, {'backends': {}}, {'backends': []}, {'backends': {'a': None}}]:
            self.assertFalse(gateway_recovered(bad, 100))
        for field in ['cooldown_until', 'inflight', 'running', 'waiting']:
            for value in [None, '0', False, float('nan'), float('inf')]:
                bad = snapshot()
                bad['backends']['instance'][field] = value
                self.assertFalse(gateway_recovered(bad, 100), (field, value))
            bad = snapshot()
            del bad['backends']['instance'][field]
            self.assertFalse(gateway_recovered(bad, 100), field)
        for wall in [None, False, '100', float('nan'), float('inf')]:
            self.assertFalse(gateway_recovered(snapshot(), wall))

    def make_collector(self, directory):
        collector = Acceptance.__new__(Acceptance)
        collector.config = dict(gateway_admin_url='http://unused.invalid',
                                gateway_recovery_timeout_seconds=10)
        collector.raw = Path(directory)
        return collector

    def test_wait_records_each_observation_and_only_returns_after_real_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            collector = self.make_collector(directory)
            unhealthy = snapshot()
            unhealthy['backends']['instance']['state'] = 'unhealthy'
            responses = [(503, b'busy'), (200, json.dumps(unhealthy).encode()),
                         (200, json.dumps(snapshot()).encode())]
            def call(name, path, **kwargs):
                self.assertEqual(path, '/gateway/backends')
                self.assertEqual(kwargs['base'], collector.config['gateway_admin_url'])
                status, body = responses.pop(0)
                meta = dict(status=status, wall_time=100)
                (collector.raw / (name + '.response')).write_bytes(body)
                (collector.raw / (name + '.meta.json')).write_text(json.dumps(meta))
                return meta, body
            collector.call = call
            with patch('kseo.serving_acceptance.time.sleep'):
                result = collector.wait_gateway_recovery('recovery')
            self.assertEqual(result['polls'], 3)
            self.assertEqual(len(list(collector.raw.glob('recovery-*.response'))), 3)
            self.assertTrue(gateway_recovered(json.loads((collector.raw / 'recovery.response').read_bytes()), 100))

    def test_timeout_preserves_last_failure_and_does_not_declare_success(self):
        with tempfile.TemporaryDirectory() as directory:
            collector = self.make_collector(directory)
            collector.call = Mock(return_value=(dict(status=503, wall_time=100), b'busy'))
            with patch('kseo.serving_acceptance.time.monotonic', side_effect=[0, 11]):
                with self.assertRaisesRegex(ValueError, '不执行下一语义case'):
                    collector.wait_gateway_recovery('failed')
            self.assertEqual((collector.raw / 'failed.response').read_bytes(), b'busy')
            self.assertEqual(json.loads((collector.raw / 'failed.meta.json').read_text())['status'], 503)
            self.assertEqual(collector.call.call_count, 1)

    def test_invalid_observation_timeout_does_not_issue_requests(self):
        with tempfile.TemporaryDirectory() as directory:
            collector = self.make_collector(directory)
            collector.call = Mock()
            for value in [0, -1, float('nan'), float('inf')]:
                collector.config['gateway_recovery_timeout_seconds'] = value
                with self.assertRaises(ValueError):
                    collector.wait_gateway_recovery('invalid')
            collector.call.assert_not_called()

    def test_no_next_cohort_or_context_case_when_original_gateway_has_not_recovered(self):
        with tempfile.TemporaryDirectory() as directory:
            collector = self.make_collector(directory)
            payload_file = Path(directory) / 'payload.jsonl.gz'
            with gzip.open(payload_file, 'wt') as stream:
                stream.write(json.dumps(dict(payload=dict(prompt=[1, 2]))) + '\n')
            collector.config.update(short_payload_file=str(payload_file), long_payload_file=str(payload_file),
                                    load_probe_prefix_ids=[3], max_requests=2, context_length=100)
            collector.cancelled_cohort = Mock(return_value=([], []))
            collector.drain = Mock(return_value=({}, {}))
            collector.call = Mock()
            collector.wait_gateway_recovery = Mock(side_effect=ValueError('not recovered'))
            with self.assertRaisesRegex(ValueError, 'not recovered'):
                collector.full()
            self.assertEqual(collector.cancelled_cohort.call_count, 1)
            self.assertEqual(collector.cancelled_cohort.call_args.args[0], 'request-limit')
            collector.call.assert_not_called()

    def make_audit_fixture(self, directory):
        """最小完整 HTTP 原始记录；绝不作为模型实测。"""
        raw = directory / 'api_raw'
        raw.mkdir()
        contract = dict(cache_profile='vllm_automatic_prefix_cache_v1', context_length=100,
                        context_budget_policy='reject_without_clipping_v1',
                        max_requests=2, max_reserved_tokens=100, gateway_recovery_required=True)
        (directory / 'api_contract.json').write_text(json.dumps(contract))
        def put(name, value, status=200):
            body = value.encode() if isinstance(value, str) else json.dumps(value).encode()
            (raw / (name + '.response')).write_bytes(body)
            (raw / (name + '.meta.json')).write_text(json.dumps(dict(status=status, wall_time=100,
                path='/v1/completions' if name.startswith('context-') else '/admission', content_type='application/json')))
        timing = ['time_to_first_token_seconds_count', 'time_to_first_token_seconds_sum',
                  'inter_token_latency_seconds_count', 'inter_token_latency_seconds_sum']
        idle = '\n'.join('vllm:' + name + ' 1' for name in timing)
        for name in ['idle-metrics', 'idle-v1metrics']:
            put(name, idle)
        put('after-core-metrics', idle.replace(' 1', ' 2'))
        def usage(read):
            return dict(input_tokens=10-read, output_tokens=2,
                        cache_creation_input_tokens=0, cache_read_input_tokens=read)
        for name, read in [('cold', 0), ('warm', 5), ('control', 0)]:
            put(name, dict(type='message', content=[dict(type='text', text='ok')], stop_reason='end_turn', usage=usage(read)))
        stream = [dict(type='content_block_delta'), dict(type='message_delta', usage=usage(5), kseo_timing=dict(ttft=1)), dict(type='message_stop')]
        put('stream', ''.join('data: ' + json.dumps(event) + '\n\n' for event in stream))
        put('cache-tokenize', dict(count=10))
        for name in ['request-limit', 'token-limit']:
            put(name, dict(requests=[dict(status=200), dict(status=429)], samples=[dict(
                metrics={'vllm:num_requests_running': 1, 'vllm:num_requests_waiting': 1},
                admission=dict(active_requests=1, reserved_tokens=10))]))
        for name in ['after-request-limit-metrics', 'after-token-limit-metrics']:
            put(name, 'vllm:num_requests_running 0\nvllm:num_requests_waiting 0\n')
        put('after-token-limit-admission', dict(active_requests=0, reserved_tokens=0, acquired_total=2, released_total=2))
        for name in ['before-context-admission', 'after-context-reject-admission']:
            put(name, dict(acquired_total=2, active_requests=0, reserved_tokens=0))
        for name, incoming, budget in [('context-full',100,1),('context-over',101,1),
                                      ('context-budget-over',98,64),('context-exact-budget',98,2)]:
            (raw / (name+'.request.json')).write_text(json.dumps(dict(prompt=[7]*incoming,max_tokens=budget)))
            if name=='context-exact-budget':
                put(name, dict(usage=dict(prompt_tokens=98, completion_tokens=2),choices=[dict(finish_reason='length')]))
            else:
                put(name, dict(type='error',error=dict(type='invalid_request_error',code='context_length_exceeded',message='requested output budget exceeds context')),400)
        put('after-context-exact-admission',dict(acquired_total=3,released_total=3,active_requests=0,reserved_tokens=0))
        for name in ['fault-register', 'fault-recovery']:
            put(name, {})
        for name in ['fault-metrics', 'fault-v1metrics']:
            put(name, {}, 502)
        put('invalid-model', {}, 404)
        for name in ['after-request-recovery', 'after-token-recovery']:
            put(name, snapshot())
        return put

    def test_independent_auditor_rejects_cooldown_even_if_developer_claims_pass(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            put = self.make_audit_fixture(directory)
            self.assertTrue(audit_api(directory)['passed'])
            (directory / 'result.json').write_text(json.dumps(dict(passed=True)))
            unhealthy = snapshot()
            unhealthy['backends']['instance']['cooldown_until'] = 200
            put('after-token-recovery', unhealthy)
            result = audit_api(directory)
            self.assertFalse(result['passed'])
            self.assertFalse(result['checks']['cancel_release'])
            self.assertTrue(result['checks']['context_budget'])

    def test_original_requested_budget_cannot_be_reduced_to_force_acceptance(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            put = self.make_audit_fixture(directory)
            put('context-budget-over', dict(usage=dict(prompt_tokens=98, completion_tokens=2)))
            self.assertFalse(audit_api(directory)['checks']['context_budget'])

    def test_independent_context_audit_rejects_changed_request_or_normal_400(self):
        for mutation in ['smaller_budget','unrelated_error','wrong_boundary','reservation_leak']:
            with self.subTest(mutation=mutation),tempfile.TemporaryDirectory() as name:
                directory=Path(name);put=self.make_audit_fixture(directory)
                if mutation=='smaller_budget':
                    p=directory/'api_raw/context-budget-over.request.json';request=json.loads(p.read_text());request['max_tokens']=2;p.write_text(json.dumps(request))
                elif mutation=='unrelated_error':
                    put('context-budget-over',dict(type='error',error=dict(type='invalid_request_error',message='invalid thinking')),400)
                elif mutation=='wrong_boundary':
                    put('context-exact-budget',dict(usage=dict(prompt_tokens=98,completion_tokens=1),choices=[dict(finish_reason='length')]))
                else:
                    put('after-context-reject-admission',dict(acquired_total=3,active_requests=0,reserved_tokens=0))
                self.assertFalse(audit_api(directory)['checks']['context_budget'])


if __name__ == '__main__':
    unittest.main()
