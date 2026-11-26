"""补充API的GPU分母必须来自实际部署，兼容旧版运行元数据。"""
import importlib.util
from pathlib import Path
import unittest

path = Path(__file__).resolve().parents[1] / 'examples/adapters/serving_validate_final_api.py'
spec = importlib.util.spec_from_file_location('final_api_evaluator', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Tests(unittest.TestCase):
    def test_actual_unique_gpu_ids_support_legacy_and_new_runtime(self):
        # Legacy Day0 has no profile.resources or runtime.active_gpu_count.
        self.assertEqual(module.active_gpu_count(dict(gpu_uuids=['node:GPU-a', 'node:GPU-b'])), 2)
        current = dict(gpu_uuids=['node:GPU-' + str(i) for i in range(4)], active_gpu_count=4)
        self.assertEqual(module.active_gpu_count(current), 4)
        for invalid in ({}, dict(gpu_uuids=[]), dict(gpu_uuids=['GPU-a', 'GPU-a']), {**current, 'active_gpu_count':8}):
            with self.subTest(runtime=invalid), self.assertRaises(ValueError):
                module.active_gpu_count(invalid)


if __name__ == '__main__':
    unittest.main()
