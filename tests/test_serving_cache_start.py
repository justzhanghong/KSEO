import copy
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from kseo.serving_cache_evaluator import audit_cache_start, audit_point_requests
from kseo.serving_cache_start import group_policy, restart_point
from kseo.serving_verification import worker_argv_digest
from kseo.util import KSEOError
from kseo.workflows.serving import validate_contract


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ColdPointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runtime = dict(deployment_id='deployment', image='image', effective_config_sha256='a' * 64,
                            gpu_uuids=['host:gpu'], active_gpu_count=1)
        adapter = dict(class_name='MooncakeMPAdapter', adapter_params=dict(setup=dict(master_server_addr='127.0.0.1:1234')))
        self.group = dict(components=[
            dict(name='model', argv=['python', '-m', 'vllm.entrypoints.openai.api_server', '--model', 'weights']),
            dict(name='lmcache', argv=['python', '-m', 'lmcache.cli.main', 'server', '--l2-adapter', json.dumps(adapter)]),
            dict(name='master', argv=['/bin/mooncake_master'], ready_tcp=['127.0.0.1', 1234])])
        self.path = self.root / 'group-source.json'
        self.path.write_text(json.dumps(self.group))
        argv = ['python', '-m', 'kseo.serving_group', '--config', str(self.path)]
        self.policy = dict(mode='owned_volatile_group', storage='volatile_only', group_sha256=sha(self.path),
                           backend_argv_sha256=worker_argv_digest(argv),
                           cache_components=dict(gpu=['model'], lmcache_l1=['lmcache'], mooncake_l2=['master']))
        self.profile = dict(backend=dict(argv=argv), benchmark_cache_start=self.policy)
        self.directory = self.root / 'cold'
        self.directory.mkdir()
        (self.directory / 'group.json').write_bytes(self.path.read_bytes())
        status = dict(owner='owner', host='host', argv_sha256=self.policy['backend_argv_sha256'])
        (self.directory / 'previous-status.json').write_text(json.dumps(dict(status, status='RUNNING', pid=10, start_ticks='10', started_at=1)))
        (self.directory / 'old-status.json').write_text(json.dumps(dict(status, status='COMPLETED', pid=10,
            start_ticks='10', started_at=1, cancel_requested_at=1.5, exit_code=0, finished_at=2)))
        (self.directory / 'new-status.json').write_text(json.dumps(dict(status, status='RUNNING', pid=20,
            start_ticks='20', started_at=3)))
        (self.directory / 'backend.log').write_text('\n'.join(json.dumps(dict(event='component_started',
            name=name, pid=100 + i)) for i, name in enumerate(['model', 'lmcache', 'master'])))
        metrics = '\n'.join(name + '{engine="0"} 0' for name in [
            'vllm:num_requests_running', 'vllm:num_requests_waiting', 'vllm:generation_tokens_total',
            'vllm:time_to_first_token_seconds_count', 'vllm:inter_token_latency_seconds_count'])
        (self.directory / 'cold-metrics.prom').write_text(metrics)
        (self.directory / 'cold-metrics.json').write_text(json.dumps(dict(http_status=200,
            sha256=sha(self.directory / 'cold-metrics.prom'), wall_end=5)))
        self.manifest = dict(schema='owned_volatile_backend_restart_v1', case_id='c1', epoch='b' * 32,
            runtime=self.runtime, policy=self.policy, previous_model_command='old', model_command='new',
            previous_process=dict(pid=10, start_ticks='10'))
        self.rebind()

    def rebind(self):
        self.manifest['files'] = {p.name: sha(p) for p in self.directory.iterdir() if p.name != 'manifest.json'}
        (self.directory / 'manifest.json').write_text(json.dumps(self.manifest))

    def audit(self, case='c1'):
        return audit_cache_start(self.directory, case_id=case, runtime=self.runtime, policy=self.policy)

    def test_full_owned_group_and_zero_counters_pass(self):
        group_policy(self.profile)
        self.assertEqual(self.audit()['all_backend_components_restarted'], 3)

    def cancelled_status(self, **changes):
        path = self.directory / 'old-status.json'
        value = json.loads(path.read_text()); value.update(changes)
        path.write_text(json.dumps(value)); self.rebind()

    def test_owned_cancel_nonzero_exit_is_accepted_with_full_intent_chain(self):
        self.cancelled_status(status='FAILED', exit_code=1)
        self.assertTrue(self.audit()['passed'])

    def test_failed_without_worker_cancel_time_is_rejected(self):
        self.cancelled_status(status='FAILED', exit_code=1, cancel_requested_at=None)
        with self.assertRaisesRegex(KSEOError, '主动取消'): self.audit()

    def test_cancel_after_exit_is_rejected(self):
        self.cancelled_status(cancel_requested_at=2.5)
        with self.assertRaisesRegex(KSEOError, '主动取消'): self.audit()

    def test_preexisting_failure_is_not_relabelled_as_owned_reset(self):
        path = self.directory / 'previous-status.json'
        value = json.loads(path.read_text()); value['status'] = 'FAILED'
        path.write_text(json.dumps(value)); self.rebind()
        with self.assertRaisesRegex(KSEOError, '主动取消'): self.audit()

    def test_cancel_evidence_from_another_process_is_rejected(self):
        path = self.directory / 'previous-status.json'
        value = json.loads(path.read_text()); value['pid'] = 11
        path.write_text(json.dumps(value)); self.rebind()
        with self.assertRaisesRegex(KSEOError, '主动取消'): self.audit()

    def check_positional_model(self, argv):
        self.group['components'][0]['argv'] = argv
        self.path.write_text(json.dumps(self.group))
        (self.directory / 'group.json').write_bytes(self.path.read_bytes())
        self.policy['group_sha256'] = sha(self.path)
        self.manifest['policy'] = self.policy; self.rebind()
        group_policy(self.profile)
        self.assertEqual(self.audit()['cache_components']['gpu'], ['model'])

    def test_module_cli_serve_positional_model_is_gpu_component(self):
        self.check_positional_model(['python', '-m', 'vllm.entrypoints.cli.main', 'serve', 'weights'])

    def test_executable_cli_serve_positional_model_is_gpu_component(self):
        self.check_positional_model(['/runtime/bin/vllm', 'serve', 'weights'])

    def test_omitting_external_pool_is_rejected_even_when_gpu_is_zero(self):
        self.policy['cache_components'].pop('mooncake_l2')
        self.manifest['policy'] = self.policy
        self.rebind()
        with self.assertRaises(KSEOError): group_policy(self.profile)
        with self.assertRaisesRegex(KSEOError, '每个GPU和外部KV层'): self.audit()

    def test_foreign_master_cannot_be_cleared_as_owned(self):
        self.group['components'][2]['ready_tcp'][1] = 9999
        self.path.write_text(json.dumps(self.group)); self.policy['group_sha256'] = sha(self.path)
        with self.assertRaisesRegex(KSEOError, '不属于'): group_policy(self.profile)

    def test_stale_process_identity_is_rejected(self):
        p = self.directory / 'new-status.json'; value = json.loads(p.read_text())
        value.update(pid=10, start_ticks='10'); p.write_text(json.dumps(value)); self.rebind()
        with self.assertRaisesRegex(KSEOError, '后端身份'): self.audit()

    def test_same_configuration_is_required(self):
        p = self.directory / 'new-status.json'; value = json.loads(p.read_text())
        value['argv_sha256'] = 'f' * 64; p.write_text(json.dumps(value)); self.rebind()
        with self.assertRaises(KSEOError): self.audit()

    def test_warm_counter_is_rejected_even_with_rebound_hashes(self):
        p = self.directory / 'cold-metrics.prom'; p.write_text(p.read_text().replace(' 0', ' 1', 1))
        metadata = self.directory / 'cold-metrics.json'; value = json.loads(metadata.read_text())
        value['sha256'] = sha(p); metadata.write_text(json.dumps(value)); self.rebind()
        with self.assertRaisesRegex(KSEOError, '已有推理活动'): self.audit()

    def test_missing_cache_process_restart_is_rejected(self):
        p = self.directory / 'backend.log'; p.write_text('\n'.join(p.read_text().splitlines()[:2])); self.rebind()
        with self.assertRaisesRegex(KSEOError, '全部后端'): self.audit()

    def test_other_concurrency_cannot_reuse_this_point(self):
        with self.assertRaisesRegex(KSEOError, '身份'): self.audit('c2')

    def test_raw_tampering_is_rejected(self):
        (self.directory / 'backend.log').write_text('modified')
        with self.assertRaisesRegex(KSEOError, '摘要'): self.audit()

    def test_requests_must_start_after_empty_cache_proof_and_bind_epoch(self):
        proof = self.audit(); directory = self.root / 'requests'; directory.mkdir()
        row = dict(cache_epoch=proof['epoch'], cache_start_sha256=proof['manifest_sha256'],
                   deployment_id=self.runtime['deployment_id'], wall_start=6)
        path = directory / 'requests.jsonl'; path.write_text(json.dumps(row) + '\n')
        self.assertTrue(audit_point_requests(directory, proof, self.runtime)['passed'])
        for change in [dict(wall_start=4), dict(cache_epoch='c' * 32), dict(cache_start_sha256='0' * 64)]:
            path.write_text(json.dumps({**row, **change}) + '\n')
            with self.assertRaises(KSEOError): audit_point_requests(directory, proof, self.runtime)

    def fake_platform(self):
        mailbox = self.root / 'mailbox'; mailbox.mkdir()
        common = dict(owner='owner', host='host', argv_sha256=self.policy['backend_argv_sha256'])
        (mailbox / 'old.status.json').write_text(json.dumps(dict(common, status='RUNNING', pid=10,
                                                               start_ticks='10', started_at=1)))
        backend = {**self.profile['backend'], 'env': {}}
        deployment = dict(model_command='old', stopped=False, runtime=self.runtime,
                          local_processes=[dict(pid=50, start_ticks='50')])
        platform = SimpleNamespace(config={**self.profile, 'backend': backend,
                                   'frontend': dict(base_url='http://unused')},
            task=dict(assets={'group': dict(path=str(self.path), sha256=sha(self.path))}),
            state=dict(deployments=[deployment]), mailbox=mailbox, stage=self.root / 'point1',
            alive=Mock(return_value=True), save=Mock(), backend_ready=Mock(return_value=True))
        platform.stage.mkdir()
        timeline = []; count = [0]
        def cancel(key):
            timeline.append('cancel')
            path = mailbox / (key + '.status.json'); value = json.loads(path.read_text())
            value.update(status='COMPLETED', exit_code=0, cancel_requested_at=1.5 + count[0] * 2, finished_at=2 + count[0] * 2)
            path.write_text(json.dumps(value))
        def queue(key, argv, env):
            self.assertEqual(argv, backend['argv']); self.assertEqual(env, backend['env'])
            timeline.append('queue'); count[0] += 1
            command = 'command-' + key
            (mailbox / (command + '.status.json')).write_text(json.dumps(dict(common, status='RUNNING',
                pid=20 + count[0], start_ticks=str(20 + count[0]), started_at=3 + (count[0] - 1) * 2)))
            (mailbox / (command + '.log')).write_bytes((self.directory / 'backend.log').read_bytes())
            return command
        def metrics(url, directory, name):
            timeline.append('metrics')
            (directory / (name + '.prom')).write_bytes((self.directory / 'cold-metrics.prom').read_bytes())
            value = dict(http_status=200, passed=True, path=name + '.prom', wall_end=100,
                         sha256=sha(directory / (name + '.prom')))
            (directory / (name + '.json')).write_text(json.dumps(value)); return value
        platform.cancel = Mock(side_effect=cancel); platform.queue = Mock(side_effect=queue)
        platform.emit = Mock(side_effect=lambda passed, **value: dict(passed=passed, **value))
        return platform, metrics, timeline

    def test_each_point_restarts_backend_and_keeps_frontend(self):
        platform, metrics, timeline = self.fake_platform()
        with patch('kseo.serving_cache_start.snapshot_metrics', side_effect=metrics):
            first = restart_point(platform, 'c1')
            platform.stage = self.root / 'point2'; platform.stage.mkdir()
            second = restart_point(platform, 'c2')
        self.assertEqual(timeline, ['cancel', 'queue', 'metrics'] * 2)
        self.assertNotEqual(first['cache_start']['epoch'], second['cache_start']['epoch'])
        self.assertEqual(platform.state['deployments'][0]['local_processes'], [dict(pid=50, start_ticks='50')])
        self.assertEqual(len(platform.state['deployments'][0]['cache_epochs']), 2)

    def test_incomplete_cache_scope_stops_before_backend_action(self):
        platform, metrics, timeline = self.fake_platform()
        platform.config['benchmark_cache_start'] = {**self.policy, 'cache_components': dict(gpu=['model'])}
        with self.assertRaises(KSEOError): restart_point(platform, 'c1')
        platform.cancel.assert_not_called(); platform.queue.assert_not_called()

    def test_warm_native_counters_never_emit_a_pass(self):
        platform, metrics, timeline = self.fake_platform()
        p = self.directory / 'cold-metrics.prom'; p.write_text(p.read_text().replace(' 0', ' 1', 1))
        with patch('kseo.serving_cache_start.snapshot_metrics', side_effect=metrics):
            with self.assertRaises(KSEOError): restart_point(platform, 'c1')
        platform.emit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
