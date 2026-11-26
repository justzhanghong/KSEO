"""CPU synthetic反例：观测超时恢复不能跳过完整、冻结且终态的原文件校验。"""
import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('reuse_preflight', ROOT / 'examples/adapters/serving_reuse_preflight.py')
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


class ReusePreflightTests(unittest.TestCase):
    def put(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def bind(self, path):
        self.task['assets'][str(path)] = dict(path=str(path), sha256=adapter.sha(path))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.model_dir = self.root / 'model'
        self.model_dir.mkdir()
        (self.model_dir / 'weights.bin').write_bytes(b'abc')
        self.model = self.root / 'model.json'
        self.put(self.model, dict(resolved_path=str(self.model_dir), files=[dict(path='weights.bin', bytes=3, sha256='fixture-only')]))
        self.inventory = self.root / 'runtime.json'
        self.put(self.inventory, dict(files=[dict(path='runtime-a'), dict(path='runtime-b')]))
        self.patch = self.root / 'patch.json'
        self.put(self.patch, dict(changed_files=[dict(path='usage.py')]))
        self.overlay = self.root / 'overlay.json'
        self.put(self.overlay, dict(integrity_manifest=str(self.inventory), integrity_manifest_sha256=adapter.sha(self.inventory)))
        self.checker = self.root / 'checker.py'
        self.checker.write_text('# frozen CPU fixture verifier\n')
        self.output = self.root / 'previous/check.json'
        self.profile = self.root / 'platform.json'
        profile = dict(worker_owner='fixture-worker', model_verify_argv=['fixture-python', str(self.checker)],
            model_manifest=str(self.model), runtime_patch_manifest=str(self.patch), runtime_overlay_manifest=str(self.overlay),
            backend=dict(env={'CPU_FIXTURE': '1'}), hardware_manifest=str(self.root / 'hardware.json'),
            api_acceptance_config=str(self.root / 'api.json'), frontend=dict(base_url='http://127.0.0.1:1'))
        self.put(self.profile, profile)
        self.put(self.root / 'api.json', dict(base_url='http://127.0.0.1:1'))
        self.put(self.root / 'hardware.json', dict(hostname='fixture-node', nvidia_smi=dict(stdout='0, fixture GPU, fixture-uuid\n')))
        self.task = dict(mode='measured', workflow='best', source_dir=str(self.root / 'source'),
            platform_config=str(self.profile), expected_node='fixture-node', inputs=dict(model_revision=adapter.sha(self.model),
                source_sha256='s'*64, image='fixture-image', workload_sha256='w'*64),
            resources=dict(gpu_count=1, keys=['fixture-node:fixture-uuid']), assets={})
        paths = [self.model, self.inventory, self.patch, self.overlay, self.checker, self.profile]
        for path in paths:
            self.bind(path)
        self.previous_task = self.root / 'previous-task.json'
        self.put(self.previous_task, copy.deepcopy(self.task))
        self.previous_report = self.root / 'previous-report.json'
        self.put(self.previous_report, dict(kind='measured', status='INCOMPLETE', cleanup_passed=True,
            error='allocation command observation timeout', cases={}, deployments={},
            source_sha256=self.task['inputs']['source_sha256'], model_revision=self.task['inputs']['model_revision']))
        argv = profile['model_verify_argv'] + ['--manifest', str(self.model), '--out', str(self.output),
            '--runtime-patch-manifest', str(self.patch), '--runtime-inventory', str(self.inventory)]
        self.request = self.root / 'request.json'
        self.put(self.request, dict(owner='fixture-worker', argv=argv, env=profile['backend']['env'], cwd=str(self.output.parent)))
        self.status = self.root / 'status.json'
        self.put(self.status, dict(status='COMPLETED', exit_code=0, owner='fixture-worker', host='fixture-node',
            pid=7, start_ticks='1234', started_at=10, finished_at=20, argv_sha256=adapter.worker_argv_digest(argv)))
        self.put(self.output, dict(passed=True, checks=[dict(path='weights.bin', passed=True)],
            runtime_patch=dict(passed=True, checks=[dict(path='usage.py', passed=True)]),
            runtime_inventory=dict(passed=True, checks=[dict(path=name, passed=True) for name in ['runtime-a', 'runtime-b']])))
        for path in [self.previous_task, self.previous_report, self.request, self.status, self.output]:
            self.bind(path)
        self.config = dict(previous_task=str(self.previous_task), previous_platform=str(self.profile),
            previous_report=str(self.previous_report), command_request=str(self.request), command_status=str(self.status), verification_output=str(self.output))

    def validate(self):
        return adapter.validate_certificate(self.config, self.task, self.root)

    def rewrite(self, path, value):
        self.put(path, value)
        self.bind(path)

    def test_worker_digest_matches_known_default_json_bytes(self):
        self.assertEqual(adapter.worker_argv_digest(["python3", "校验.py"]), 'aacaa451974124fe6c3eed63b2c3e5e3cedfda71e3a3508d53cd12db4bbfc0c6')

    def test_complete_bound_original_command_can_be_reused(self):
        result = self.validate()
        self.assertTrue(result['passed'])
        self.assertEqual(result['counts'], dict(model=1, runtime_patch=1, runtime_inventory=2))
        self.assertEqual(result['verification_sha256'], adapter.sha(self.output))
        self.assertIn('reused', result['scope'])

    def test_running_failed_and_nonzero_exit_cannot_pass(self):
        original = json.loads(self.status.read_text())
        for updates in [dict(status='RUNNING'), dict(status='FAILED'), dict(exit_code=1)]:
            self.rewrite(self.status, {**original, **updates})
            with self.assertRaisesRegex(ValueError, '成功终态'):
                self.validate()

    def test_unbound_changed_output_rejected(self):
        self.output.write_text(self.output.read_text() + ' ')
        with self.assertRaisesRegex(ValueError, '冻结摘要'):
            self.validate()

    def test_missing_duplicate_or_failed_file_checks_rejected(self):
        original = json.loads(self.output.read_text())
        for section in ['model', 'runtime_patch', 'runtime_inventory']:
            for mutation in ['missing', 'duplicate', 'failed']:
                value = copy.deepcopy(original)
                checks = value['checks'] if section == 'model' else value[section]['checks']
                if mutation == 'missing': checks.pop()
                elif mutation == 'duplicate': checks.append(copy.deepcopy(checks[0]))
                else: checks[0]['passed'] = 'true'
                self.rewrite(self.output, value)
                with self.assertRaisesRegex(ValueError, '完整校验'):
                    self.validate()

    def test_worker_host_owner_and_process_times_are_bound(self):
        original = json.loads(self.status.read_text())
        for updates in [dict(host='other-node'), dict(owner='other-worker'), dict(start_ticks=''), dict(start_ticks='0'), dict(finished_at=5)]:
            self.rewrite(self.status, {**original, **updates})
            with self.assertRaises(ValueError):
                self.validate()

    def test_different_model_source_image_or_workload_rejected(self):
        original = copy.deepcopy(self.task['inputs'])
        for key in ['model_revision', 'source_sha256', 'image', 'workload_sha256']:
            self.task['inputs'] = {**original, key: 'other-identity'}
            with self.assertRaisesRegex(ValueError, '必须相同'):
                self.validate()

    def test_command_cannot_omit_runtime_inventory(self):
        value = json.loads(self.request.read_text())
        value['argv'] = value['argv'][:-2]
        self.rewrite(self.request, value)
        status = json.loads(self.status.read_text())
        status['argv_sha256'] = adapter.worker_argv_digest(value['argv'])
        self.rewrite(self.status, status)
        with self.assertRaisesRegex(ValueError, '完整校验argv'):
            self.validate()

    def test_previous_platform_must_be_the_one_declared_by_original_task(self):
        other = self.root / 'undeclared-platform.json'
        other.write_bytes(self.profile.read_bytes())
        self.bind(other)
        self.config['previous_platform'] = str(other)
        with self.assertRaisesRegex(ValueError, '旧合同声明的平台'):
            self.validate()

    def test_other_failure_or_existing_deployment_not_admitted(self):
        original = json.loads(self.previous_report.read_text())
        for updates in [dict(kind='synthetic'), dict(error='kernel failure'), dict(deployments={'model': {}}), dict(cleanup_passed=False)]:
            self.rewrite(self.previous_report, {**original, **updates})
            with self.assertRaisesRegex(ValueError, '部署前观测超时'):
                self.validate()

    def test_changed_checker_is_not_the_original_independent_verifier(self):
        self.checker.write_text('# changed\n')
        self.bind(self.checker)
        with self.assertRaisesRegex(ValueError, '原独立文件校验器'):
            self.validate()

    def platform(self):
        stage = self.root / 'fresh-stage'
        stage.mkdir()
        client = Mock(spec=['assert_owned', 'inventory'])
        client.assert_owned.return_value = dict(status=2, image='fixture-image', sku_cnt=1, instances=1)
        client.inventory.return_value = dict(kind='synthetic fixture')
        return SimpleNamespace(config=json.loads(self.profile.read_text()), task=self.task, stage=stage,
            client=client, allocation={'training_id': 1}, resources={'gpu_count': 1}, emit=Mock(return_value={'passed': True}))

    def test_fresh_resource_checks_still_run(self):
        platform = self.platform()
        self.assertTrue(adapter.preflight_with_completed_verification(platform, self.validate())['passed'])
        platform.client.assert_owned.assert_called_once()
        platform.client.inventory.assert_called_once()
        self.assertTrue((platform.stage / 'reused_verification.json').exists())
        self.assertTrue(platform.emit.call_args.kwargs['checks']['completed_file_verification_reused'])

    def test_fresh_image_change_rejected(self):
        platform = self.platform()
        platform.client.assert_owned.return_value['image'] = 'changed-image'
        with self.assertRaisesRegex(ValueError, '资源状态或镜像'):
            adapter.preflight_with_completed_verification(platform, self.validate())

    def test_model_metadata_change_rejected_on_restore(self):
        platform = self.platform()
        certificate = self.validate()
        (self.model_dir / 'weights.bin').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, '模型文件元数据'):
            adapter.preflight_with_completed_verification(platform, certificate)


if __name__ == '__main__':
    unittest.main()
