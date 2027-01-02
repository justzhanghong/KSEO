import hashlib
import unittest

from tools import rsi_v2_traces as log


class FieldTests(unittest.TestCase):
    def test_fields_and_parent_binding(self):
        parent = 'a' * 64
        artifact = dict(parent=parent, parameters=dict(x=True, y=0), diff='synthetic')
        patch = hashlib.sha256(log.encode(artifact)).hexdigest()
        action = dict(id='z', family='toy', probability=1, gain=0.1, seconds=1000,
                      refute='合成反例', patch=patch, probe=False)
        req = dict(parent_service=parent, observation='b' * 64, protocol='c' * 64,
                   parent_parameters=dict(x=1, y=0), actions=[action], artifacts={patch: artifact},
                   remaining=4000, reserve_seconds=100, outcome=None)
        row = log.transition(req, None, None)
        self.assertEqual(row['response']['state']['pending']['profile']['fields'], ['parameter/x', 'source'])
        with self.assertRaises(ValueError):
            log.transition(dict(req, parent_parameters={}), None, None)
        with self.assertRaises(ValueError):
            log.transition(dict(req, parent_service='d' * 64), None, None)


if __name__ == '__main__':
    unittest.main()
