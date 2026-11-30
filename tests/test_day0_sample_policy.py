import itertools
import json
from pathlib import Path
import tempfile
import unittest

from kseo.util import KSEOError, file_digest
from kseo.workflows.serving import ServingRunner


class Day0SamplePolicyTests(unittest.TestCase):
    def dataset(self, tmp, multiplier):
        path = Path(tmp) / 'manifest.json'
        cases = [dict(id=str(i), body_tokens=length, shared_prefix_ratio=ratio,
                      concurrency=c, requests=multiplier*c, output_tokens=256, capability='SUPPORTED')
                 for i, (length, ratio, c) in enumerate(itertools.product(
                     (1024, 8192, 32768, 65536, 98304, 131072, 262144), (0, .8, .95),
                     (1, 2, 4, 8, 16, 32, 48)))]
        path.write_text(json.dumps(dict(cases=cases, stability=dict(requests=1200))))
        return dict(workflow='day0', finite_samples_per_concurrency=3,
                    dataset_manifest=str(path), inputs=dict(workload_sha256=file_digest(path)))

    def test_all_fixed_cache_ratios_follow_three_times_gateway_concurrency(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = object.__new__(ServingRunner)
            runner.config = self.dataset(tmp, 3)
            _, manifest = runner._dataset()
            self.assertEqual({c['requests'] for c in manifest['cases'] if c['concurrency']==16}, {48})
            self.assertEqual(manifest['stability']['requests'], 1200)

    def test_new_rule_rejects_tenfold_manifest_without_relabelling(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = object.__new__(ServingRunner)
            runner.config = self.dataset(tmp, 10)
            before = Path(runner.config['dataset_manifest']).read_bytes()
            with self.assertRaisesRegex(KSEOError, '请求数'):
                runner._dataset()
            self.assertEqual(Path(runner.config['dataset_manifest']).read_bytes(), before)
            # 历史未声明新规则的合同继续按其原10倍身份读取/审计。
            del runner.config['finite_samples_per_concurrency']
            runner._dataset()

    def test_best_keeps_its_original_matrix(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = object.__new__(ServingRunner)
            runner.config = self.dataset(tmp, 10)
            runner.config['workflow'] = 'best'
            runner._dataset()


if __name__ == '__main__':
    unittest.main()
