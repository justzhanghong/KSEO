import unittest
from kseo.serving_native_queues import idle, queues


def metrics():
    return '\n'.join('vllm:num_requests_'+metric+'{engine="'+engine+'",model_name="test-model"} 0.0'
                     for metric in ('running', 'waiting') for engine in ('0', '1'))


class NativeQueues(unittest.TestCase):
    def test_empty_or_duplicate_engine_contract_rejected(self):
        for engines in ([], ['0', '0']):
            with self.subTest(engines=engines), self.assertRaises(AssertionError):
                idle('', engines, 'test-model')

    def test_single_engine_contract(self):
        one = '\n'.join(line for line in metrics().splitlines() if 'engine="0"' in line)
        self.assertTrue(idle(one, ['0'], 'test-model'))

    def test_negative_and_fractional_counts_rejected(self):
        for count in ('-1', '0.5', 'inf'):
            with self.subTest(count=count), self.assertRaises(AssertionError):
                queues(metrics().replace(' 0.0', ' '+count, 1), ['0', '1'], 'test-model')

    def test_wrong_model_and_duplicate_labels_rejected(self):
        for text in (metrics().replace('test-model', 'other'),
                     metrics().replace('engine="0",', 'engine="0",engine="0",')):
            with self.subTest(text=text), self.assertRaises(AssertionError):
                queues(text, ['0', '1'], 'test-model')

    def test_sibling_reason_family_is_ignored(self):
        extra = '\n'.join('vllm:num_requests_waiting_by_reason{engine="'+e+'",model_name="test-model",reason="capacity"} 0.0' for e in ('0','1'))
        self.assertTrue(idle(metrics()+'\n'+extra, ['0','1'], 'test-model'))

    def test_reason_family_cannot_replace_required_waiting(self):
        value = metrics().replace('vllm:num_requests_waiting{','vllm:num_requests_waiting_by_reason{')
        with self.assertRaises(AssertionError):
            idle(value, ['0','1'], 'test-model')

    def test_unlabelled_required_base_family_is_rejected(self):
        with self.assertRaises(AssertionError):
            idle(metrics()+'\nvllm:num_requests_running 0', ['0','1'], 'test-model')

    def test_all_four_required(self):
        self.assertTrue(idle(metrics(), ['0', '1'], 'test-model'))
        self.assertEqual(len(queues(metrics(), ['0', '1'], 'test-model')), 4)

    def test_missing_engine_is_not_idle(self):
        with self.assertRaises(AssertionError):
            idle('\n'.join(metrics().splitlines()[:2]), ['0', '1'], 'test-model')

    def test_duplicate_is_rejected(self):
        with self.assertRaises(AssertionError):
            queues(metrics()+'\n'+metrics().splitlines()[0], ['0', '1'], 'test-model')

    def test_foreign_engine_is_rejected(self):
        with self.assertRaises(AssertionError):
            queues(metrics().replace('engine="1"', 'engine="2"'), ['0', '1'], 'test-model')

    def test_active_engine_is_not_idle(self):
        self.assertFalse(idle(metrics().replace(' 0.0', ' 1.0', 1), ['0', '1'], 'test-model'))

    def test_reordered_labels_are_supported(self):
        self.assertTrue(idle(metrics().replace('engine="0",model_name="test-model"',
                                             'model_name="test-model",engine="0"'),
                             ['0', '1'], 'test-model'))

    def test_nan_is_rejected(self):
        with self.assertRaises(AssertionError):
            queues(metrics().replace(' 0.0', ' NaN', 1), ['0', '1'], 'test-model')


if __name__ == '__main__':
    unittest.main()
