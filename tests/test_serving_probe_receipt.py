"""CPU regression for late-visible worker output and receipt ownership gates."""
from pathlib import Path
import tempfile,types,unittest
from unittest.mock import patch
import kseo.serving_agentx_platform as m
from kseo.serving_curve import next_concurrency

class Checks(unittest.TestCase):
 def fixture(self,folder,result):
  point=m.BoundPoint.__new__(m.BoundPoint);point.directory=folder;point.parent=dict(pid=1,start_ticks='2');point.case_id='agentx-c32';point.runtime=dict(gpu_uuids=['fixture:gpu'])
  source=folder/'source.py';source.write_text('# synthetic CPU only\n');point.binding=dict(remote_python='python',assets=dict(process_probe_source=m.asset(source)))
  platform=types.SimpleNamespace(mailbox=folder,config=dict(backend=dict(env={})))
  deployment=dict(model_command='command-new');m.write(folder/'command-new.status.json',dict(status='RUNNING',pid=100,start_ticks='200'))
  def queue(key,argv,env):m.write(argv[-1],dict(kind='synthetic'));return key
  platform.queue=queue;platform.wait_json=lambda *a,**k:result
  return point,platform,deployment
 def test_negative_exists_after_worker_completion_still_persists_verified_asset(self):
  with tempfile.TemporaryDirectory()as t:
   folder=Path(t);point,p,d=self.fixture(folder,dict(exit_code=0,root_exit_code=0,owned_group_released=True))
   exists=Path.exists
   with patch.object(Path,'exists',lambda path:False if path.name=='backend-process-before.json'else exists(path)),patch('kseo.serving_agentx_auditor.inspect_process_probe')as inspect:
    pointer=point.probe(p,d,'before');inspect.assert_called_once()
   receipt=m.read(folder/'backend-probe-before.json');self.assertEqual(receipt['probe'],pointer);self.assertEqual(m.asset(pointer['path']),pointer)
 def test_failed_worker_cannot_publish_receipt(self):
  with tempfile.TemporaryDirectory()as t:
   point,p,d=self.fixture(Path(t),dict(exit_code=1,root_exit_code=1,owned_group_released=True))
   with self.assertRaises(AssertionError):point.probe(p,d,'before')
   self.assertFalse((Path(t)/'backend-probe-before.json').exists())
 def test_failed_independent_ownership_cannot_publish_receipt(self):
  with tempfile.TemporaryDirectory()as t:
   point,p,d=self.fixture(Path(t),dict(exit_code=0,root_exit_code=0,owned_group_released=True))
   with patch('kseo.serving_agentx_auditor.inspect_process_probe',side_effect=AssertionError('wrong PID')):
    with self.assertRaises(AssertionError):point.probe(p,d,'before')
   self.assertFalse((Path(t)/'backend-probe-before.json').exists())
 def test_coarse_refine_minimum_and_non_repetition(self):
  def p(c,passed):return dict(concurrency=c,measurement_verified=True,latency_slo_pass=passed,failures={})
  seen=[]
  for expected in (64,128,192,160,144,136,132):
   actual=next_concurrency(seen,initial_step=64)['next_concurrency'];self.assertEqual(actual,expected);self.assertNotIn(actual,[x['concurrency']for x in seen]);seen.append(p(actual,actual<=132))
  self.assertEqual(next_concurrency(seen,initial_step=64)['slo_bracket'],[132,136])
  for expected in (134,133):
   self.assertEqual(next_concurrency(seen,initial_step=64)['next_concurrency'],expected)
   seen.append(p(expected,False))
  result=next_concurrency(seen,initial_step=64)
  self.assertIsNone(result['next_concurrency'])
  self.assertEqual(result['slo_bracket'],[132,133])
  seen=[p(64,False)]
  for expected in (32,16,8,4,2,1):
   decision=next_concurrency(seen,initial_step=64);self.assertEqual(decision['next_concurrency'],expected);self.assertGreaterEqual(decision['step'],1);seen.append(p(expected,False))
  self.assertEqual(next_concurrency(seen,initial_step=64)['status'],'NO_PASSING_POINT_AT_MINIMUM')

class ProbeOutputVisibilityTests(Checks):
 def test_delayed_file_read_retries_only_read_not_worker(self):
  with tempfile.TemporaryDirectory()as t:
   point,p,d=self.fixture(Path(t),dict(exit_code=0,root_exit_code=0,owned_group_released=True));original=m.read;calls=[]
   def delayed(path):
    if Path(path).name=='backend-process-before.json':
     calls.append(str(path))
     if len(calls)<3:raise FileNotFoundError(str(path))
    return original(path)
   with patch.object(m,'read',side_effect=delayed),patch.object(m.time,'sleep'),patch('kseo.serving_agentx_auditor.inspect_process_probe'):
    pointer=point.probe(p,d,'before')
   self.assertEqual(len(calls),3);self.assertEqual(m.read(Path(t)/'backend-probe-before.json')['output_visibility_attempts'],3);self.assertEqual(m.asset(pointer['path']),pointer)
 def test_output_never_readable_times_out_without_receipt(self):
  with tempfile.TemporaryDirectory()as t,patch.object(m,'read',side_effect=FileNotFoundError('missing')),patch.object(m.time,'monotonic',side_effect=[0,180]),patch.object(m.time,'sleep')as pause:
   with self.assertRaises(TimeoutError):m.read_verified_probe(Path(t)/'missing.json')
   pause.assert_not_called()
