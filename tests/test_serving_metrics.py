import unittest
from kseo.serving_metrics import label_metrics
class MetricsTest(unittest.TestCase):
    def test_preserves_real_metric_labels_and_names(self):
        text='# TYPE vllm:time_to_first_token_seconds histogram\nvllm:time_to_first_token_seconds_bucket{le="1",model="model"} 3\nvllm:num_requests_waiting 2\n'
        result=label_metrics(text,'decode-1');self.assertIn('le="1",model="model",kseo_backend="decode-1"',result);self.assertIn('vllm:num_requests_waiting{kseo_backend="decode-1"} 2',result)
        with self.assertRaises(ValueError):label_metrics('vllm:count{kseo_backend="fake"} 1','real')
if __name__=='__main__':unittest.main()
