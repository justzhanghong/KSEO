"""合成参数经登记端派生，全链复核签收与改选。"""
import hashlib
import tempfile
import unittest
from pathlib import Path

from tools import rsi_v2_audit as audit
from tools import rsi_v2_traces as traces


def request(values, remaining, outcome=None):
    parent = 'a' * 64
    actions, artifacts = [], {}
    for key, value, gain in values:
        artifact = dict(parent=parent, parameters=dict(x=value))
        patch = hashlib.sha256(traces.encode(artifact)).hexdigest()
        artifacts[patch] = artifact
        actions.append(dict(id=key, family='toy', gain=gain, probability=1, seconds=1100,
                            probe=False, patch=patch, refute='合成验证'))
    return dict(parent_service=parent, parent_parameters=dict(x=8), remaining=remaining,
                reserve_seconds=100, protocol='b' * 64, observation='c' * 64,
                actions=actions, artifacts=artifacts, outcome=outcome)


def feedback(reply, trial, gain):
    binding = {k: v for k, v in reply['selected'].items() if k != 'probe'}
    return dict(binding, trial=trial, gain=gain, passed=True, cause='success',
                seconds=1100, evidence=traces.policy.digest(trial))


class DirectionTest(unittest.TestCase):
    def test_signed_transfer_and_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            first = traces.transact(folder, request([('a', 16, 0.1)], 5000))
            options = [('b', 15, 0.1), ('c', 4, 0.09)]
            req = request(options, 3800, feedback(first, 'u', -0.02))
            second = traces.transact(folder, req, first['head'])
            d = second['decision']
            self.assertEqual([d[k]['chosen'] for k in ('before', 'after', 'fixed')], ['b', 'c', 'b'])
            self.assertEqual(d['ablations'], {'u': 'b'})
            self.assertEqual(d['after']['scores'][1]['changes'], {'parameter/x': -0.5})
            last = traces.transact(folder, request([], 2600, feedback(second, 'v', 0.02)), second['head'])
            stats = audit.inspect(folder, last['head'])
            self.assertEqual(stats['totals']['formal_switch_positive'], 1)
            self.assertEqual(stats['details'][1]['attributed'], 'u')
            self.assertEqual(stats['details'][2]['category'], 'empty_stop')

    def test_same_direction_can_keep_choice(self):
        first = traces.transition(request([('a', 16, 0.1)], 5000), None, None)
        reply = first['response']
        req = request([('b', 15, 0.1), ('c', 14, 0.04)], 3800, feedback(reply, 'u', 0))
        row = traces.transition(req, reply, traces.policy.digest(first))
        d = row['response']['decision']
        self.assertFalse(d['changed'])
        self.assertEqual(d['after']['chosen'], 'b')
        self.assertNotEqual(d['before']['scores'], d['after']['scores'])


if __name__ == '__main__':
    unittest.main()
