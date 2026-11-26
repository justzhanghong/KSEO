"""客户端整合API adapter的门禁反例；CPU合同检查不冒充模型实测。"""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

repo = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('api_clients_adapter', repo / 'examples/adapters/serving_api_with_clients.py')
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


class ClientApiContractTests(unittest.TestCase):
    def setUp(self):
        self.runtime = dict(deployment_id='actual-deployment', endpoint='http://127.0.0.1:19111/v1/completions', source_sha256='a' * 64)
        self.names = ['text', 'image', 'tool', 'cache', 'stream']
        self.report = dict(kind='measured', passed=True, runtime=self.runtime,
                           cases=[dict(case_id=name, passed=True, runtime=self.runtime) for name in self.names])

    def test_all_five_current_deployment_are_required(self):
        adapter.validate_client_report(self.report, self.runtime, self.names)

    def test_streaming_cannot_be_omitted(self):
        self.report['cases'].pop()
        with self.assertRaises(ValueError):
            adapter.validate_client_report(self.report, self.runtime, self.names)

    def test_duplicate_cannot_replace_image(self):
        self.report['cases'][1] = copy.deepcopy(self.report['cases'][0])
        with self.assertRaises(ValueError):
            adapter.validate_client_report(self.report, self.runtime, self.names)

    def test_old_deployment_pass_cannot_be_inherited(self):
        self.report['cases'][0] = {**self.report['cases'][0], 'runtime': {**self.runtime, 'deployment_id': 'old'}}
        with self.assertRaises(ValueError):
            adapter.validate_client_report(self.report, self.runtime, self.names)

    def test_failed_tool_task_blocks_api(self):
        self.report['cases'][2]['passed'] = False
        with self.assertRaises(ValueError):
            adapter.validate_client_report(self.report, self.runtime, self.names)

    def test_synthetic_is_not_measured(self):
        self.report['kind'] = 'synthetic'
        with self.assertRaises(ValueError):
            adapter.validate_client_report(self.report, self.runtime, self.names)

    def test_wrong_endpoint_rejected_before_fault_injection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api = root / 'api.json'
            api.write_text(json.dumps(dict(base_url='http://127.0.0.1:19112')))
            platform = root / 'platform.json'
            platform.write_text(json.dumps(dict(frontend=dict(base_url='http://127.0.0.1:19112'), api_acceptance_config=str(api))))
            with mock.patch.object(adapter, 'execute') as execute:
                with self.assertRaisesRegex(ValueError, '目标不符'):
                    adapter.run(dict(platform_config=str(platform)), root, self.runtime, dict(source_sha256='a' * 64), root / 'result.json')
                execute.assert_not_called()

    def test_existing_raw_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'api_contract.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, '禁止覆盖'):
                adapter.run({}, root, self.runtime, {}, root / 'result.json')


if __name__ == '__main__':
    unittest.main()
