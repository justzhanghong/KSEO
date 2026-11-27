from pathlib import Path
import importlib.util
import os
import unittest

from kseo import serving_process_probe as p


class ProbeTests(unittest.TestCase):
    def test_actual_owned_cpu_process_and_raw_stat(self):
        row=p.process(os.getpid())
        value=p.snapshot(row['pid'],row['start_ticks'],[],mode='synthetic',compute_output='')
        self.assertEqual(value['kind'],'synthetic')
        self.assertIn(os.getpid(),{x['pid'] for x in value['critical_processes']})
        self.assertEqual(value['critical_processes'][0]['raw_stat'].split(' ',1)[0],str(os.getpid()))

    def test_pid_reuse_and_foreign_gpu_process_rejected(self):
        row=p.process(os.getpid())
        with self.assertRaises(AssertionError):p.snapshot(row['pid'],'0',[],mode='synthetic',compute_output='')
        with self.assertRaises(AssertionError):p.snapshot(row['pid'],row['start_ticks'],['GPU-fixture'],mode='synthetic',compute_output='GPU-fixture, 1\n')


if __name__=='__main__':unittest.main(verbosity=2)
