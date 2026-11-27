"""Actual CPU argv-worker protocol; no model processes or GPU allocation."""
import json,os,subprocess,sys,tempfile,time,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from kseo.serving_allocation import advance,process_identity
from kseo.util import write_json
class AllocationTests(unittest.TestCase):
    def wait(self,path,terminal=False):
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            if path.exists():
                value=json.loads(path.read_text())
                if not terminal or value.get('status') in ('COMPLETED','FAILED','REJECTED'):return value
            time.sleep(.05)
        self.fail('worker observation deadline')
    def test_status_files_not_commands_invalid_requests_and_owned_cancellation(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);log=(root/'worker.log').open('wb')
            process=subprocess.Popen([sys.executable,'-m','kseo.serving_allocation','--directory',temp,'--owner','cpu-test'],stdout=log,stderr=log)
            try:
                self.wait(root/'worker.json')
                write_json(root/'command-echo.json',dict(owner='cpu-test',argv=[sys.executable,'-c','print("owned cpu fixture")']))
                self.assertEqual(self.wait(root/'command-echo.status.json',True)['status'],'COMPLETED')
                self.assertIn('owned cpu fixture',(root/'command-echo.log').read_text())
                write_json(root/'command-invalid.json',dict(owner='cpu-test'))
                self.assertEqual(self.wait(root/'command-invalid.status.json',True)['status'],'REJECTED')
                write_json(root/'command-cancel.json',dict(owner='cpu-test',argv=[sys.executable,'-c','import time; time.sleep(30)']))
                self.wait(root/'command-cancel.status.json');(root/'command-cancel.cancel').touch()
                self.assertEqual(self.wait(root/'command-cancel.status.json',True)['status'],'FAILED')
                self.assertIsNone(process.poll())
                self.assertFalse((root/'command-echo.status.status.json').exists())
            finally:
                (root/'stop_worker').touch()
                try:process.wait(timeout=3)
                except subprocess.TimeoutExpired:process.terminate();process.wait(timeout=3)
                log.close()
            self.assertEqual(process.returncode,0)

    def run_orphan_fixture(self,mode):
        """A real child ignores TERM while its parent exits zero, as GPU ranks did."""
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);ready=root/'child.json';parent_ready=root/'parent.ready'
            child_code='''import json,os,signal,sys,time
from pathlib import Path
signal.signal(signal.SIGTERM,signal.SIG_IGN)
Path(sys.argv[1]).write_text(json.dumps(dict(pid=os.getpid(),start_ticks=Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19])))
while True:time.sleep(.05)
'''
            parent_code='''import os,signal,subprocess,sys,time
from pathlib import Path
signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]])
while not Path(sys.argv[2]).exists():time.sleep(.01)
Path(sys.argv[3]).touch()
if sys.argv[4]=='normal':sys.exit(0)
while True:time.sleep(.05)
'''
            log=(root/'worker.log').open('wb')
            worker=subprocess.Popen([sys.executable,'-m','kseo.serving_allocation','--directory',temp,'--owner','cpu-test'],stdout=log,stderr=log)
            try:
                self.wait(root/'worker.json')
                write_json(root/'command-tree.json',dict(owner='cpu-test',argv=[sys.executable,'-c',parent_code,child_code,str(ready),str(parent_ready),mode]))
                child=self.wait(ready);deadline=time.monotonic()+5
                while not parent_ready.exists() and time.monotonic()<deadline:time.sleep(.02)
                self.assertTrue(parent_ready.exists())
                if mode=='cancel':(root/'command-tree.cancel').touch()
                if mode=='shutdown':worker.terminate()
                result=self.wait(root/'command-tree.status.json',True)
                self.assertEqual(result['root_exit_code'],0)
                self.assertTrue(result['owned_group_released'])
                current=process_identity(child['pid'])
                self.assertTrue(current is None or current['start_ticks']!=child['start_ticks'] or current['state'] in ('Z','X'))
                if mode=='shutdown':self.assertEqual(worker.wait(timeout=3),0)
                else:self.assertIsNone(worker.poll())
            finally:
                (root/'stop_worker').touch()
                try:worker.wait(timeout=12)
                except subprocess.TimeoutExpired:worker.kill();worker.wait(timeout=3)
                # Test isolation if a regression leaves this precisely owned child.
                if ready.exists():
                    child=json.loads(ready.read_text());current=process_identity(child['pid'])
                    if current and current['start_ticks']==child['start_ticks'] and current['state'] not in ('Z','X'):os.kill(child['pid'],9)
                log.close()

    def test_cancel_waits_for_owned_children_after_zero_exit(self):self.run_orphan_fixture('cancel')
    def test_normal_root_exit_releases_owned_children(self):self.run_orphan_fixture('normal')
    def test_worker_shutdown_releases_owned_children(self):self.run_orphan_fixture('shutdown')

    def test_reused_leader_pid_is_never_signalled(self):
        process=Mock();process.poll.return_value=0
        record=dict(status='RUNNING',pid=42,start_ticks='100')
        with patch('kseo.serving_allocation.process_identity',return_value=dict(pid=42,start_ticks='200',pgid=42,sid=42)),patch('kseo.serving_allocation.os.killpg') as kill:
            self.assertTrue(advance(process,record,cancel=True));kill.assert_not_called()
        self.assertEqual(record['status'],'FAILED');self.assertFalse(record['ownership_verified'])
if __name__=='__main__':unittest.main()
