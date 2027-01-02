import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools import rsi_v2_traces as log


def decision(prior=None, tag='1', costs=1000, gain=0):
    artifacts = {}
    actions = []
    for family, expected in [('one', 4), ('two', 3)]:
        artifact = dict(toy=family + tag)
        key = hashlib.sha256(log.encode(artifact)).hexdigest()
        artifacts[key] = artifact
        actions.append(dict(id=family, family=family, gain=expected, probability=1,
                            seconds=1000, probe=False, patch=key, refute='合成反例'))
    outcome = None
    if prior:
        selected = dict(prior['selected'])
        selected.pop('probe')
        outcome = dict(selected, cause='success', trial=tag, seconds=costs, passed=True,
                       gain=gain, evidence=hashlib.sha256(tag.encode()).hexdigest())
    return dict(protocol='3'*64, parent_service='2'*64, observation='1'*64,
                actions=actions, artifacts=artifacts, remaining=9000-1000*int(tag),
                reserve_seconds=100, outcome=outcome)


class TraceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name).resolve()

    def test_end_to_end_replay(self):
        req = decision()
        req['actions'][1].update(gain=1.99)
        req['actions'][0].update(probability=0.5)
        a = log.transact(self.directory, req)
        request = decision(a, '2')
        request['actions'][1].update(gain=1.99)
        request['actions'][0].update(probability=0.5)
        b = log.transact(self.directory, request, a['head'])
        self.assertEqual(b['decision']['before']['chosen'], 'one')
        self.assertEqual(b['decision']['after']['chosen'], 'two')
        request = dict(decision(b, '3', gain=3), artifacts={}, actions=[])
        c = log.transact(self.directory, request, b['head'])
        self.assertIsNone(c['selected'])
        stats = log.transact(self.directory)
        self.assertEqual(stats['revisions'], 2)
        self.assertEqual(stats['changed_with_pass_receipt'], 1)
        self.assertEqual(stats['previous'], c['head'])
        with self.assertRaisesRegex(ValueError, '关闭'):
            log.transact(self.directory, decision(), c['head'])

    def test_separate_ledger_required(self):
        a = log.transact(self.directory, decision())
        b = log.transact(self.directory, decision(a, '2'), a['head'])
        request = decision(b, '3')
        request['outcome']['evidence'] = hashlib.sha256(b'2').hexdigest()
        with self.assertRaisesRegex(ValueError, '重复'):
            log.transact(self.directory, request, b['head'])
        self.assertEqual(log.transact(self.directory)['records'], 2)

    def test_exclude_external(self):
        a = log.transact(self.directory, decision())
        r = decision(a, '2')
        r['outcome'].update(cause='external', passed=False, gain=None)
        b = log.transact(self.directory, r, a['head'])
        self.assertEqual(b['decision']['update']['kind'], 'excluded')

    def test_corruption_and_stale_update(self):
        a = log.transact(self.directory, decision())
        request = decision(a, '2')
        with self.assertRaisesRegex(ValueError, '过期'):
            log.transact(self.directory, request)
        with self.assertRaisesRegex(ValueError, '合同'):
            log.transact(self.directory, dict(request, protocol='f'*64), a['head'])
        request['artifacts'][request['actions'][0]['patch']]['toy'] = 'different'
        with self.assertRaisesRegex(ValueError, '补丁'):
            log.transact(self.directory, request, a['head'])
        p = self.directory / '00000000.json'
        row = json.loads(p.read_text())
        row['response']['state']['seen'] = ['injected']
        p.write_bytes(log.encode(row))
        with self.assertRaisesRegex(ValueError, '重放'):
            log.transact(self.directory)

    def test_command_line(self):
        args = [sys.executable, '-B', str(Path(log.__file__).resolve())]
        data = log.encode(dict(previous=None, request=decision()))
        reply = json.loads(subprocess.check_output([*args, 'append', str(self.directory)], input=data))
        stats = json.loads(subprocess.check_output([*args, 'audit', str(self.directory)]))
        self.assertEqual(stats['previous'], reply['head'])
        self.assertEqual(stats['pending'], reply['selected'])
        with self.assertRaisesRegex(ValueError, '重复'):
            log.decode('{"x":1,"x":2}')


if __name__ == '__main__':
    unittest.main()
