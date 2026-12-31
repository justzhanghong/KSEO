from pathlib import Path
import importlib.util,json,tempfile,unittest
from kseo.serving_curve import next_concurrency
import kseo.serving_agentx_scan as m

class ScanTests(unittest.TestCase):
 def config(self,root):return dict(schema='agentx_scan_v1',mode='synthetic',duration_seconds=.2,initial_step=64,gpu_count=1,identity=dict(workflow='best',deployment_id='cpu-fixture'),assets={},adapters={name:dict(argv=['synthetic-fixture'],cwd=str(root)) for name in ['prepare','collect','finish','audit','report']})
 def fixture(self,config,trace,report_failure=False,collect_failure=False):
  def run(stage,context,contract):
   trace.append((stage,context['concurrency']))
   if stage=='prepare':m.write(context['point_config'],dict(mode='synthetic',concurrency=context['concurrency'],duration_seconds=.2,identity=config['identity'],case_id=context['case_id'],cache_epoch='synthetic-'+str(context['concurrency']),gpu_count=1))
   elif stage=='collect':Path(context['point_raw']).mkdir()
   elif stage=='finish':m.write(context['point_audit_contract'],dict(kind='synthetic'))
   elif stage=='audit':
    point=m.read(context['point_config']);stats=dict(concurrency=context['concurrency'],gpu_count=1,window_seconds=.2,latency_slo_pass=context['concurrency']<=104,failures={},measurement_verified=False,total_tpgs=1)
    m.write(context['point_audit'],dict(kind='synthetic',role='evaluator',passed=True,measurement_verified=False,case_id=point['case_id'],identity=point['identity'],cache_epoch=point['cache_epoch'],point_config_sha256=m.sha(context['point_config']),contract_sha256=m.sha(context['point_audit_contract']),statistics=stats))
   elif stage=='report':
    if report_failure and trace.count(('report',context['concurrency']))==1:return dict(actual_returncode=1)
    files={}
    for ext in ['md','html','pdf']:
     p=Path(context['point_directory'])/('synthetic-report.'+ext);p.write_text('synthetic only');files[ext]=dict(path=str(p),sha256=m.sha(p))
    m.write(context['report_ack'],dict(point_audit_sha256=m.sha(context['point_audit']),files=files))
   return dict(actual_returncode=7 if collect_failure and stage=='collect' else 0)
  return run
 def planner(self,points,initial_step):
  # Numeric-only simulation of independently audited pass flags, not stored in
  # synthetic receipts and never used by the measured CLI.
  return next_concurrency([dict(p,measurement_verified=True) for p in points],initial_step=initial_step)
 def test_coarse_fine_report_before_next_point_and_no_repeat(self):
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);config=self.config(root);trace=[];result=m.scan(config,root/'out',runner=self.fixture(config,trace),planner=self.planner)
   self.assertEqual(result['kind'],'synthetic');self.assertFalse(result['model_acceptance']);self.assertEqual(result['status'],'BRACKETED');self.assertEqual(result['attempted_concurrencies'],[64,128,96,112,104,108,106,105])
   self.assertEqual(len(trace),40)
   for offset in range(0,len(trace),5):self.assertEqual([s for s,_ in trace[offset:offset+5]],['prepare','collect','finish','audit','report'])
   self.assertTrue(all(not x['statistics']['measurement_verified'] for x in result['accepted_points']))
 def test_report_recovery_does_not_send_a_second_model_point(self):
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);config=self.config(root);trace=[];runner=self.fixture(config,trace,report_failure=True);result=m.scan(config,root/'out',runner=runner,planner=self.planner);self.assertEqual(result['status'],'REPORT_PENDING_NO_NEW_POINT');self.assertEqual(result['attempted_concurrencies'],[64])
   result=m.resume_report(config,root/'out',runner=runner);self.assertEqual(result['status'],'REPORT_RECOVERED_SCAN_REVIEW_REQUIRED');self.assertIsNone(result['pending_report']);self.assertIn('report',result['accepted_points'][0]);self.assertEqual(trace.count(('collect',64)),1)
 def test_continue_after_report_recovery_does_not_repeat_valid_concurrency(self):
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);config=self.config(root);trace=[];runner=self.fixture(config,trace,report_failure=True)
   m.scan(config,root/'out',runner=runner,planner=self.planner)
   # Only C64 report failed; recover it, then carry on without repeating C64.
   runner2=self.fixture(config,trace)
   result=m.resume_scan(config,root/'out',runner=runner2,planner=self.planner)
   self.assertEqual(result['status'],'BRACKETED');self.assertEqual(result['attempted_concurrencies'],[64,128,96,112,104,108,106,105]);self.assertEqual(trace.count(('collect',64)),1)
   with self.assertRaises(AssertionError):m.resume_scan(config,root/'out',runner=runner2,planner=self.planner)
 def test_resume_refuses_partial_or_changed_frozen_run(self):
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);config=self.config(root);trace=[];runner=self.fixture(config,trace,collect_failure=True)
   m.scan(config,root/'out',runner=runner,planner=self.planner)
   with self.assertRaises(AssertionError):m.resume_scan(config,root/'out',runner=runner,planner=self.planner)
   changed=dict(config,initial_step=32)
   with self.assertRaises(AssertionError):m.resume_scan(changed,root/'out',runner=runner,planner=self.planner)
   self.assertEqual(trace.count(('collect',64)),1)
 def test_failed_collection_always_finishes_observer_and_never_retries(self):
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);config=self.config(root);trace=[];result=m.scan(config,root/'out',runner=self.fixture(config,trace,collect_failure=True),planner=self.planner);self.assertEqual(result['status'],'TECHNICAL_FAILURE_NO_RETRY');self.assertEqual(trace,[('prepare',64),('collect',64),('finish',64)]);self.assertEqual(result['accepted_points'],[])
   with self.assertRaises(FileExistsError):m.scan(config,root/'out',runner=self.fixture(config,trace),planner=self.planner)
if __name__=='__main__':unittest.main(verbosity=2)
