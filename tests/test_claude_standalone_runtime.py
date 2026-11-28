"""The actual export scripts must import helpers after a user-switch clears env."""
import json,os,subprocess,sys,tempfile,unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
class StandaloneClientRuntimeTests(unittest.TestCase):
    def check(self,name):
        path=ROOT/'examples/adapters'/name
        program='import json,runpy,sys; runpy.run_path(sys.argv[1],run_name="cpu_import_qualification"); import kseo.serving_cache_probe as p; print(json.dumps({"module":p.__file__}))'
        env={k:v for k,v in os.environ.items() if k!='PYTHONPATH'}
        with tempfile.TemporaryDirectory() as directory:
            result=subprocess.run([sys.executable,'-I','-c',program,str(path)],cwd=directory,env=env,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(Path(json.loads(result.stdout)['module']).resolve(),(ROOT/'src/kseo/serving_cache_probe.py').resolve())
    def test_capture_resolves_exact_frozen_package_without_pythonpath(self):self.check('serving_capture_claude.py')
    def test_auditor_resolves_exact_frozen_package_without_pythonpath(self):self.check('serving_audit_claude.py')
if __name__=='__main__':unittest.main()
