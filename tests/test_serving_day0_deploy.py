import concurrent.futures
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from kseo.serving_day0_deploy import create_layout, instance_command, launch
from kseo.util import KSEOError


class Day0InstanceDeploymentTests(unittest.TestCase):
    def test_shared_root_parallel_processes_keep_logs_and_state_separate(self):
        child = ('import os,pathlib,sys;'
                 'p=pathlib.Path(os.environ["KSEO_INSTANCE_STATE_DIR"]);'
                 '(p/"child.json").write_text(os.environ["KSEO_INSTANCE_ID"]);'
                 'print(os.environ["KSEO_INSTANCE_ID"]+" "+sys.argv[-1]);'
                 'print(os.environ["KSEO_INSTANCE_ID"],file=sys.stderr)')
        with tempfile.TemporaryDirectory() as tmp, patch('kseo.serving_day0_deploy.check_port'):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: launch(tmp, [sys.executable, '-c', child, '--port', '{port}']), range(2)))
            self.assertEqual(results, [0, 0])
            directories = list((Path(tmp) / 'instances').iterdir())
            self.assertEqual(len(directories), 2)
            for directory in directories:
                self.assertRegex(directory.name, r'^\d{8}_\d{6}_[0-9a-f]{32}$')
                record = json.loads((directory / 'state/deployment.json').read_text())
                self.assertEqual(record['status'], 'EXITED')
                self.assertEqual(record['port'], 19181)
                self.assertEqual(record['exit_code'], 0)
                self.assertEqual((directory / 'logs/stdout.log').read_text(), directory.name + ' 19181\n')
                self.assertEqual((directory / 'logs/stderr.log').read_text(), directory.name + '\n')
                self.assertEqual((directory / 'state/child.json').read_text(), directory.name)

    def test_nonzero_exit_is_preserved_and_another_invocation_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp, patch('kseo.serving_day0_deploy.check_port'):
            self.assertEqual(launch(tmp, [sys.executable, '-c', 'raise SystemExit(7)', '--port={port}']), 7)
            original = next((Path(tmp) / 'instances').iterdir()) / 'state/deployment.json'
            before = original.read_bytes()
            create_layout(tmp)
            self.assertEqual(original.read_bytes(), before)
            self.assertEqual(json.loads(before)['exit_code'], 7)

    def test_wrong_port_and_relative_root_fail_before_launch(self):
        for argv in ([], ['vllm', 'serve', 'model', '--port', '19182'],
                     ['vllm', 'serve', 'model', '--port={port}', '--port=9999'],
                     ['vllm', 'serve', 'model', '{port}']):
            with self.assertRaises(KSEOError):
                instance_command(argv)
        with self.assertRaises(KSEOError):
            create_layout('relative')

    def test_busy_port_records_failure_without_spawning_or_signalling(self):
        with tempfile.TemporaryDirectory() as tmp, patch('kseo.serving_day0_deploy.check_port', side_effect=KSEOError('busy')), patch('kseo.serving_day0_deploy.subprocess.Popen') as popen:
            with self.assertRaisesRegex(KSEOError, 'busy'):
                launch(tmp, ['vllm', 'serve', 'model', '--port', '{port}'])
            popen.assert_not_called()
            state = next((Path(tmp) / 'instances').glob('*/state/deployment.json'))
            self.assertEqual(json.loads(state.read_text())['status'], 'FAILED')


if __name__ == '__main__':
    unittest.main()
