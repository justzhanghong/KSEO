"""CPU synthetic证据；不代表真实模型验收。"""
import json
import tempfile
import unittest
from pathlib import Path
import importlib.util
from test_serving_api_supplement import fixture, mutate_body, save
spec=importlib.util.spec_from_file_location('schema_audit',Path(__file__).resolve().parents[1]/'examples/adapters/serving_audit_api_schema.py')
audit=importlib.util.module_from_spec(spec);spec.loader.exec_module(audit)


def with_headers(root):
    config, out = fixture(root)
    capture = json.loads((out / 'capture.json').read_text())
    for name, record in capture['records'].items():
        metrics = name.endswith(('-primary', '-alias', '-primary-after'))
        stream = name.endswith('-stream') or name.startswith('load-request-')
        record['headers'] = {'Content-Type': 'text/plain; version=0.0.4' if metrics else 'text/event-stream; charset=utf-8' if stream else 'application/json'}
    save(out / 'capture.json', capture)
    return config, out


class Tests(unittest.TestCase):
    def test_valid_synthetic_schema(self):
        with tempfile.TemporaryDirectory() as temp:
            config, out = with_headers(Path(temp))
            self.assertTrue(audit.audit(config, out)['passed'])

    def test_alias_cannot_change_model_label(self):
        with tempfile.TemporaryDirectory() as temp:
            config, out = with_headers(Path(temp))
            path = out / 'load-0-alias.body'
            mutate_body(out, 'load-0-alias', path.read_bytes().replace(b'vllm:num_requests_running ', b'vllm:num_requests_running{model_name="different"} '))
            self.assertIn('dual_metrics_label_type_unit_schema', audit.audit(config, out)['issues'])

    def test_histogram_unit_and_type_are_real(self):
        with tempfile.TemporaryDirectory() as temp:
            config, out = with_headers(Path(temp))
            path = out / 'idle-alias.body'
            mutate_body(out, 'idle-alias', path.read_bytes().replace(b' histogram', b' gauge') + b'# UNIT vllm:time_to_first_token_seconds milliseconds\n')
            self.assertIn('timing_histogram_seconds', audit.audit(config, out)['issues'])

    def test_sse_cannot_return_json_content_type(self):
        with tempfile.TemporaryDirectory() as temp:
            config, out = with_headers(Path(temp))
            capture = json.loads((out / 'capture.json').read_text())
            capture['records']['tool-stream']['headers']['Content-Type'] = 'application/json'
            save(out / 'capture.json', capture)
            self.assertIn('Messages_or_SSE_content_type', audit.audit(config, out)['issues'])

    def test_same_server_wrong_alias_path_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            config, out = with_headers(Path(temp))
            capture = json.loads((out / 'capture.json').read_text())
            capture['records']['completed-alias']['url'] = 'http://fixture/metrics'
            save(out / 'capture.json', capture)
            self.assertIn('metrics_request_path', audit.audit(config, out)['issues'])

    def test_escaped_labels_order_independent_duplicate_rejected(self):
        first = audit.schema('metric{a="x\\\"y",b="z"} NaN\n')
        second = audit.schema('metric{b="z",a="x\\\"y"} 2\n')
        self.assertEqual(first, second)
        with self.assertRaises(ValueError):
            audit.schema('metric{a="x",a="y"} 1\n')


if __name__ == '__main__':
    unittest.main()
