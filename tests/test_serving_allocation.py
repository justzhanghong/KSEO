"""Actual CPU argv-worker protocol; no model processes or GPU allocation."""
import json,os,subprocess,sys,tempfile,time,unittest
from pathlib import Path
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
if __name__=='__main__':unittest.main()
