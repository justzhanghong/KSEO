import json,os,signal,socket,subprocess,sys,tempfile,time,unittest
from pathlib import Path
class GroupTests(unittest.TestCase):
 def test_dependency_starts_only_after_declared_readiness(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);marker=root/'ready'
   with socket.socket() as probe:probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
   first="import socket,time,pathlib;time.sleep(.3);pathlib.Path("+repr(str(marker))+").write_text('ready');s=socket.socket();s.bind(('127.0.0.1',"+str(port)+"));s.listen();time.sleep(60)"
   second="import pathlib;assert pathlib.Path("+repr(str(marker))+").exists();raise SystemExit(3)"
   config=root/'group.json';config.write_text(json.dumps(dict(components=[dict(name='dependency',argv=[sys.executable,'-c',first],ready_tcp=['127.0.0.1',port],startup_timeout_seconds=5),dict(name='consumer',argv=[sys.executable,'-c',second])])))
   env={**os.environ,'PYTHONPATH':str(Path(__file__).parents[1]/'src')};process=subprocess.Popen([sys.executable,'-m','kseo.serving_group','--config',str(config)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,start_new_session=True)
   try:
    stdout,stderr=process.communicate(timeout=12);self.assertEqual(process.returncode,3);records=[json.loads(line) for line in stdout.decode().splitlines()];self.assertTrue(any(r['event']=='component_ready' for r in records))
   finally:
    try:os.killpg(process.pid,signal.SIGKILL)
    except ProcessLookupError:pass
    process.wait()

 def test_component_failure_stops_other_owned_component(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);config=root/'group.json';config.write_text(json.dumps(dict(components=[dict(name='sleeper',argv=[sys.executable,'-c','import time;time.sleep(60)']),dict(name='failure',argv=[sys.executable,'-c','raise SystemExit(3)'])])))
   env={**os.environ,'PYTHONPATH':str(Path(__file__).parents[1]/'src')};process=subprocess.Popen([sys.executable,'-m','kseo.serving_group','--config',str(config)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,start_new_session=True)
   try:
    stdout,stderr=process.communicate(timeout=12);self.assertEqual(process.returncode,3);records=[json.loads(line) for line in stdout.decode().splitlines()];self.assertEqual(len(records),2)
    for record in records:
     path=Path('/proc')/str(record['pid'])/'stat';self.assertTrue(not path.exists() or path.read_text().rsplit(')',1)[1].split()[0]=='Z')
   finally:
    try:os.killpg(process.pid,signal.SIGKILL)
    except ProcessLookupError:pass
    process.wait()
if __name__=='__main__':unittest.main()
