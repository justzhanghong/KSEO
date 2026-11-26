"""独立预处理CLI的CPU synthetic测试；不调用模型。"""
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('selector', ROOT / 'examples/adapters/serving_select_protocol_data.py')
selector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selector)


class ProtocolSelectorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.rows = [dict(request_id='request-' + str(i), input_tokens=2,
            prompt_tokens_sha256=selector.digest([i, 1]), payloads=dict(
                messages=dict(model='fixture', messages=[dict(role='user', content=str(i))]),
                completions=dict(model='fixture', prompt=[i, 1]))) for i in range(2)]
        self.case = dict(id='fixture', file='fixture.jsonl.gz', requests=2)
        self.write()

    def write(self):
        path = self.source / 'fixture.jsonl.gz'
        with gzip.open(path, 'wt') as stream:
            for row in self.rows:
                stream.write(json.dumps(row) + '\n')
        self.case['sha256'] = selector.sha(path)
        self.manifest = dict(kind='synthetic_workload_not_measured_result', cases=[self.case])
        (self.source / 'manifest.json').write_text(json.dumps(self.manifest))

    def test_both_protocols_keep_exact_tokens_pair_id_and_synthetic_kind(self):
        out = self.root / 'out'
        results = selector.select(self.source, out)
        self.assertEqual(len(results), 2)
        for protocol in ['messages', 'completions']:
            manifest = json.loads((out / protocol / 'manifest.json').read_text())
            self.assertEqual(manifest['kind'], 'synthetic_workload_not_measured_result')
            self.assertEqual(manifest['paired_manifest_sha256'], selector.sha(self.source / 'manifest.json'))
            with gzip.open(out / protocol / 'fixture.jsonl.gz', 'rt') as stream:
                rows = [json.loads(line) for line in stream]
            self.assertEqual([r['prompt_tokens_sha256'] for r in rows], [r['prompt_tokens_sha256'] for r in self.rows])
            self.assertEqual([r['pair_request_id'] for r in rows], ['request-0', 'request-1'])
            self.assertEqual([r['payload'] for r in rows], [r['payloads'][protocol] for r in self.rows])

    def test_duplicate_request_ids_rejected(self):
        self.rows[1]['request_id'] = self.rows[0]['request_id']
        self.write()
        with self.assertRaisesRegex(ValueError, 'ID缺失或重复'):
            selector.select(self.source, self.root / 'out')

    def test_existing_destination_not_overwritten(self):
        out = self.root / 'out'
        out.mkdir()
        with self.assertRaisesRegex(ValueError, '不覆盖'):
            selector.select(self.source, out)

    def test_payload_hash_and_actual_token_length_are_required(self):
        self.rows[0]['input_tokens'] = 9
        self.write()
        with self.assertRaisesRegex(ValueError, '输入摘要或长度'):
            selector.select(self.source, self.root / 'out')

    def test_file_drift_or_request_count_mismatch_rejected(self):
        self.case['requests'] = 3
        self.write()
        with self.assertRaisesRegex(ValueError, '请求数'):
            selector.select(self.source, self.root / 'out')
        (self.source / 'fixture.jsonl.gz').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, '摘要改变'):
            selector.select(self.source, self.root / 'other-out')

    def test_path_traversal_cannot_escape_destination(self):
        self.case['file'] = '../outside.jsonl.gz'
        self.write()
        with self.assertRaisesRegex(ValueError, '当前目录'):
            selector.select(self.source, self.root / 'out')
        self.assertFalse((self.root / 'outside.jsonl.gz').exists())

    def test_measured_result_not_relabelled_as_generated_workload(self):
        self.manifest['kind'] = 'measured'
        (self.source / 'manifest.json').write_text(json.dumps(self.manifest))
        with self.assertRaisesRegex(ValueError, '不转换实测'):
            selector.select(self.source, self.root / 'out')


if __name__ == '__main__':
    unittest.main()
