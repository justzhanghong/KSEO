"""CPU callback qualification only: no CUDA, model deployment or cache reset."""
from pathlib import Path
from contextlib import contextmanager
import http.server
import importlib.util
import json
import os
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

import kseo.serving_agentx_platform as m

class Handler(http.server.BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_GET(self):
  assert self.path=='/metrics'
  names=['num_requests_running','num_requests_waiting','prompt_tokens_total','generation_tokens_total','time_to_first_token_seconds_count']
  data=''.join('vllm:'+name+' 0\n' for name in names).encode()
  self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)

class BindingTests(unittest.TestCase):
 @contextmanager
 def point(self):
  with tempfile.TemporaryDirectory() as t, patch.dict(os.environ):
   directory=Path(t);point=m.BoundPoint.__new__(m.BoundPoint);point.directory=directory;point.case_id='agentx-c64';point.concurrency=64;point.phase='synthetic-callback-fixture';point.record=directory/'physical-state.json';point.parent=dict(pid=os.getpid(),start_ticks=(Path('/proc')/str(os.getpid())/'stat').read_text().rsplit(')',1)[1].split()[19]);point.runtime=dict(deployment_id='synthetic',active_gpu_count=1,gpu_uuids=['fixture:gpu'],endpoint='http://fixture/v1/completions');point.binding=dict(assets={},point_assets={},evaluator_modules=[],identity=dict(workflow='best',deployment_id='synthetic',source_sha256='fixture-source'),model='fixture',seed=1,max_http_inflight=64,request_timeout_seconds=86400)
   for key,value in [('platform_config',dict(backend=dict(health_url='http://fixture/health'))),('cache_policy',{}),('selection_evidence',{'kind':'synthetic'}),('runtime',point.runtime)]:
    path=directory/(key+'.json');m.write(path,value);point.binding['assets'][key]=m.asset(path)
   policy=directory/'audit-policy.json';m.write(policy,dict(max_resource_gap_seconds=15,max_wall_clock_offset_change_seconds=1,host_clock={'profile': 'owned_backend_http_date_v1', 'health_url': 'http://fixture/health', 'max_abs_offset_seconds': 15, 'max_offset_change_seconds': 2, 'max_uncertainty_seconds': 3}));point.binding['point_assets']['audit_policy']=m.asset(policy);point.binding['point_assets']['auditor_source']=dict(path='synthetic',sha256='synthetic')
   trace=[];observation=directory/'observation';observation.mkdir();m.write(observation/'ready.json',dict(kind='synthetic',wall_time=time.time()))
   state=dict(deployments=[dict(runtime=point.runtime,model_command='new-owned-backend')],observations=[])
   class Fake:
    def __init__(self,name):self.name=name;self.state=state;self.mailbox=directory;self.config=dict(backend=dict(health_url='http://fixture/health'))
    def cache_start(self):
     trace.append(('cache',os.environ.get('KSEO_CACHE_POINT')))
     (directory/'cold-prepare/cold-start').mkdir(parents=True)
    def observe_start(self):trace.append(('observe_start',self.name));state['observations'].append(dict(phase=point.phase,directory=str(observation),stopped=False))
    def observe_stop(self):trace.append(('observe_stop',self.name));state['observations'][-1]['stopped']=True;return dict(passed=True,kind='synthetic')
   def platform(name):
    trace.append(('reload',name));(directory/name).mkdir(exist_ok=True);os.environ['KSEO_CACHE_POINT']=point.case_id;fake=Fake(name);return fake,state['deployments'][0]
   point.platform=platform
   def metrics(name):
    trace.append(('metrics',name));path=directory/(name+'.prom');path.write_text('synthetic');return dict(raw=m.asset(path),metadata=m.asset(path))
   point.metrics=metrics
   def probe(platform,deployment,side):
    self.assertEqual(deployment['model_command'],'new-owned-backend');trace.append(('probe',side));path=directory/('probe-'+side+'.json');m.write(path,dict(kind='synthetic'));m.write(directory/('backend-probe-'+side+'.json'),dict(kind='synthetic'));return m.asset(path)
   point.probe=probe
   def clock(platform,side):
    trace.append(('clock',side));path=directory/('host-clock-'+side+'.json');m.write(path,dict(kind='synthetic'));return m.asset(path)
   point.clock=clock
   point.wait_resource_lead=lambda directory,observation:trace.append(('resource_lead',str(directory)))
   point.wait_resource_tail=lambda directory,target:trace.append(('covered_drain',target))
   m.write(directory/'new-owned-backend.status.json',dict(status='RUNNING',kind='synthetic'))
   with patch.object(m.host_clock,'paired',return_value=dict(upper=-6,lower=-9)),patch.object(m,'audit_cache_start',return_value=dict(passed=True,epoch='fixture-epoch')),patch.object(m,'metric_totals',return_value={'vllm:num_requests_running':0,'vllm:num_requests_waiting':0}),patch('kseo.serving_agentx_point.verify'):
    yield point,trace,state
 def test_callbacks_restart_before_collect_and_finalize_after_natural_drain(self):
  with self.point() as (point,trace,state):
   point.prepare();self.assertEqual(trace[:3],[('reload','cold-prepare'),('cache','agentx-c64'),('reload','observe-start')]);self.assertEqual(m.read(point.directory/'point.json')['cache_epoch'],'fixture-epoch')
   (point.directory/'raw').mkdir();m.write(point.directory/'raw/result.json',dict(status='COLLECTED'))
   contract=point.finish();self.assertTrue(state['observations'][0]['stopped']);self.assertEqual(trace[-1],('observe_stop','finish'));self.assertIn(('reload','finish'),trace);self.assertTrue(any(x[0]=='covered_drain' for x in trace));self.assertLess(next(x[1] for x in trace if x[0]=='covered_drain'),time.time()-5);self.assertEqual(contract['max_resource_gap_seconds'],15);self.assertEqual(contract['point_config'],m.asset(point.directory/'point.json'))
 def test_failed_collection_still_stops_exact_observer_without_new_cache_or_request(self):
  with self.point() as (point,trace,state):
   point.prepare();(point.directory/'raw').mkdir();m.write(point.directory/'raw/result.json',dict(status='INCOMPLETE'))
   with self.assertRaises(AssertionError):point.finish()
   self.assertTrue(state['observations'][0]['stopped']);self.assertEqual(sum(x[0]=='cache' for x in trace),1);self.assertFalse(m.read(point.directory/'finish.json')['passed']);self.assertFalse((point.directory/'audit-contract.json').exists())
 def test_native_metrics_preserves_http_raw_and_existing_metadata_from_snapshot_helper(self):
  with tempfile.TemporaryDirectory() as t:
   server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
   try:
    point=m.BoundPoint.__new__(m.BoundPoint);point.directory=Path(t);point.binding=dict(native_metrics_url='http://127.0.0.1:'+str(server.server_port)+'/metrics')
    item=point.metrics('before');self.assertEqual(m.read(item['metadata']['path'])['sha256'],item['raw']['sha256']);self.assertEqual(m.metric_totals(item['raw']['path'])['vllm:prompt_tokens_total'],0)
   finally:server.shutdown();server.server_close();thread.join()
 def test_final_runtime_selection_metadata_does_not_change_owned_backend_identity(self):
  with self.point() as (point,trace,state):
   base=dict(point.runtime);point.runtime.update(candidate_id='baseline',platform_config_sha256='CPU-profile')
   state['deployments'][0]['runtime']=base
   point.factory=lambda profile:types.SimpleNamespace(state=state)
   point.binding['service_run_directory']=str(point.directory)
   for key in ('service_identity','service_task'):
    path=point.directory/(key+'.json');m.write(path,dict(kind='synthetic'));point.binding['assets'][key]=m.asset(path)
   platform,deployment=m.BoundPoint.platform(point,'real-registry-fixture')
   self.assertEqual(deployment['runtime'],base);self.assertNotIn('candidate_id',deployment['runtime'])
 def test_probe_uses_real_worker_terminal_keys_and_new_registry_model_command(self):
  with self.point() as (point,trace,state):
   point.probe=m.BoundPoint.probe.__get__(point)
   probe_source=point.directory/'probe-source.py';probe_source.write_text('# CPU fixture only');point.binding['assets']['process_probe_source']=m.asset(probe_source);point.binding['remote_python']='fixture-python'
   platform,deployment=point.platform('probe-fixture');platform.config=dict(backend=dict(env={}))
   m.write(point.directory/'new-owned-backend.status.json',dict(status='RUNNING',pid=123,start_ticks='456'))
   def queue(key,argv,env):
    self.assertEqual(argv[argv.index('--pid')+1],'123');self.assertEqual(argv[argv.index('--start-ticks')+1],'456');m.write(argv[argv.index('--out')+1],dict(kind='synthetic'));return key
   platform.queue=queue;platform.wait_json=lambda *a,**k:dict(status='COMPLETED',exit_code=0,root_exit_code=0,owned_group_released=True)
   with patch('kseo.serving_agentx_auditor.inspect_process_probe')as independent:
    result=point.probe(platform,deployment,'before');self.assertEqual(m.read(result['path'])['kind'],'synthetic');independent.assert_called_once()
 def test_report_requires_source_data_entry_and_reuses_only_report_request(self):
  with self.point() as (point,trace,state):
   point.prepare();audit_path=point.directory/'independent-audit.json';audit=dict(passed=True,measurement_verified=True,case_id=point.case_id,identity=point.binding['identity'],statistics=dict(kind='synthetic',total_tpgs=1));m.write(audit_path,audit)
   inbox=point.directory/'inbox';inbox.mkdir();point.binding['report_inbox']=str(inbox);key=m.asset(audit_path)['sha256'];data=point.directory/'data.json';m.write(data,dict(final_curve_evidence=dict(points=[dict(point_audit_sha256=key,statistics=audit['statistics'])])))
   files={}
   for ext in ['md','html','pdf']:
    p=point.directory/('report.'+ext);p.write_text('synthetic only');files[ext]=m.asset(p)
   m.write(inbox/(key+'.ack.json'),dict(point_audit_sha256=key,files=files,report_data=m.asset(data)))
   point.report();point.report();self.assertEqual(len(list(inbox.glob('*.request.json'))),1);self.assertEqual(sum(x[0]=='cache' for x in trace),1)
   m.write(data,dict(final_curve_evidence=dict(points=[])))
   ack=m.read(inbox/(key+'.ack.json'));ack['report_data']=m.asset(data);m.write(inbox/(key+'.ack.json'),ack)
   with self.assertRaises(AssertionError):point.report()
if __name__=='__main__':unittest.main(verbosity=2)
