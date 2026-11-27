"""CPU synthetic search evidence; no model launch or GPU use."""
import copy,gzip,hashlib,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch,Mock
from kseo.serving_search import Search,aggregate,choose_final
from kseo.serving_evaluator import audit_search
from kseo.serving_measure import summarize
from kseo.util import write_json,file_digest,KSEOError,digest

class SearchTests(unittest.TestCase):
 def test_candidate_api_failure_blocks_benchmark_and_cleans_own_trial(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);stage=root/'steps/search';stage.mkdir(parents=True);profile=root/'platform.json';write_json(profile,dict(resources=dict(gpu_count=2)))
   search=object.__new__(Search);search.root=root;search.stage=stage;search.dataset=root/'manifest.json';search.identity=dict(run_id='synthetic',contract_sha256='a'*64);search.task=dict(resources=dict(gpu_count=2));search.config={};search.state=dict(trials=[]);search.save=Mock()
   runtime=dict(deployment_id='new',active_gpu_count=2,endpoint='http://fixture/v1/completions');search.invoke=Mock(side_effect=lambda candidate,name,*args:dict(runtime=runtime) if name=='deploy' else dict(passed=True))
   candidate=dict(id='baseline',platform_config=str(profile))
   with patch.object(search,'accept_candidate_api',side_effect=KSEOError('synthetic failed API'),create=True) as acceptance:
    with patch('kseo.serving_search.run_case',side_effect=AssertionError('benchmark must not run before API passes')) as benchmark:
     with self.assertRaises(KSEOError):search.trial(candidate,0,[dict(id='64k')])
     acceptance.assert_called_once();benchmark.assert_not_called()
   self.assertTrue(search.state['trials'][0]['cleaned']);self.assertEqual(search.state['trials'][0]['status'],'FAILED')

 def test_local_validation_requires_fresh_same_config_benchmark_deployment(self):
  search=object.__new__(Search);search.save=Mock();old=dict(deployment_id='oracle',effective_config_sha256='fixed')
  fresh=dict(deployment_id='benchmark',effective_config_sha256='fixed');trial=dict(deployment=old)
  search.invoke=Mock(side_effect=[dict(passed=True),dict(runtime=fresh)])
  self.assertEqual(search.reset_after_local_validation({},Path('/unused'),trial)['deployment_id'],'benchmark')
  self.assertEqual(trial['validation_deployment']['deployment_id'],'oracle');self.assertTrue(trial['validation_cleanup']['passed'])
  for invalid in [old,dict(deployment_id='new',effective_config_sha256='changed')]:
   trial=dict(deployment=old);search.invoke=Mock(side_effect=[dict(passed=True),dict(runtime=invalid)])
   with self.assertRaises(KSEOError):search.reset_after_local_validation({},Path('/unused'),trial)

 def fixture(self,root):
  identity=dict(run_id='synthetic',contract_sha256='a'*64);cases=[]
  for name,body in [('64k',65536),('128k',131072)]:
   source=root/(name+'.gz');payload=dict(model='synthetic',prompt=[1]*10,max_tokens=256);payloads=[dict(request_id=str(i),input_tokens=10,payload=payload) for i in range(2)]
   with gzip.open(source,'wt') as stream:
    for row in payloads:stream.write(json.dumps(row)+'\n')
   cases.append(dict(id=name,body_tokens=body,requests=2,shared_prefix_ratio=0,file=source.name,sha256=file_digest(source),capability='SUPPORTED'))
  manifest=root/'manifest.json';write_json(manifest,dict(cases=cases));profiles=[];candidates=[]
  for cid,factor in [('baseline',1.),('faster',.8)]:
   config=root/(cid+'.json');write_json(config,dict(resources=dict(gpu_count=2,keys=['node:GPU-a','node:GPU-b'])));profiles.append(dict(id=cid,platform_config=str(config),platform_sha256=file_digest(config),techniques=['batching']))
   trials=[]
   for group in range(3):
    name=f'group-{group}-{cid}';directory=root/name;directory.mkdir();deployment=dict(deployment_id=name,active_gpu_count=2,gpu_uuids=['node:GPU-a','node:GPU-b']);records={}
    for case in cases:
     out=directory/case['id'];out.mkdir();rows=[]
     for i in range(2):
      row=dict(request_id=str(i),status='completed',input_tokens=10,expected_input_tokens=10,output_tokens=256,cache_read_tokens=0,start_monotonic=i*3*factor,first_output_monotonic=(i*3+1)*factor,last_output_monotonic=(i*3+2)*factor,end_monotonic=(i*3+2.1)*factor,payload_sha256=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest(),http_status=200,stream_done=True,finish_reason='length',usage=dict(prompt_tokens=10,completion_tokens=256,prompt_tokens_details=dict(cached_tokens=0)),output_content='synthetic output',output_sha256=hashlib.sha256(b'synthetic output').hexdigest(),run_id='synthetic',trial_id=name,candidate_id=cid,group=group,deployment_id=name,contract_sha256='a'*64)
      row['output_events']=[row['first_output_monotonic'],row['last_output_monotonic']];rows.append(row)
     raw=out/'requests.jsonl';raw.write_text(''.join(json.dumps(row)+'\n' for row in rows));summary=summarize(rows,case,gpu_count=2);summary['raw_sha256']=file_digest(raw)
     for metric in ['metrics-before','metrics-after']:
      target=out/(metric+'.prom');target.write_text('vllm:synthetic 1\n');write_json(out/(metric+'.json'),dict(http_status=200,sha256=file_digest(target)))
     records[case['id']]=dict(directory=str(out.relative_to(root)),summary=summary)
    observation=directory/'observation';observation.mkdir();gpu=observation/'gpu.jsonl';gpu.write_text(json.dumps(dict(returncode=0,devices=[dict(uuid='GPU-a',memory_used_mib=10),dict(uuid='GPU-b',memory_used_mib=10)]))+'\n');log=observation/'model_log_fragment.txt';log.write_text('synthetic no GPU use\n');write_json(observation/'summary.json',dict(gpu_raw_sha256=file_digest(gpu),model_log_fragment_sha256=file_digest(log),sampled_peak_memory_mib={'GPU-a':10,'GPU-b':10}))
    trials.append(dict(candidate_id=cid,group=group,status='COMPLETED',cleaned=True,cases=records,deployment=deployment,observation=dict(runtime=dict(directory=str(observation)))))
   candidates.append(dict(id=cid,valid=True,measurements=aggregate(trials,['64k','128k']),trials=trials))
  task=dict(dataset_manifest=str(manifest),resources=dict(keys=['node:GPU-a','node:GPU-b'],gpu_count=2));config=dict(candidates=profiles,repeat_groups=3,representative_cases=['64k','128k'],require_candidate_api=False,final_selection=dict(case_id='128k',metric='ttft_p90',direction='min'));result=dict(identity=identity,candidates=candidates,selected='faster');write_json(root/'search_selection.json',dict(candidate_id='faster',pareto=['faster']))
  return config,task,result
 def test_independent_three_group_audit_and_forged_mean_rejected(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);config,task,result=self.fixture(root);self.assertTrue(audit_search(root,config,task,result)['passed']);result['candidates'][1]['measurements']['64k']['ttft_p90']=1;self.assertFalse(audit_search(root,config,task,result)['passed'])
 def test_missing_group_rejected_even_if_developer_claims_valid(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);config,task,result=self.fixture(root);result['candidates'][1]['trials'].pop();self.assertFalse(audit_search(root,config,task,result)['passed'])
 def test_measured_search_cannot_disable_candidate_api(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);config,task,result=self.fixture(root);task['mode']='measured';self.assertFalse(audit_search(root,config,task,result)['passed'])
 def test_candidate_api_raw_gate_binds_config_identity_and_independent_result(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);config,task,result=self.fixture(root);config['require_candidate_api']=True
   for profile,candidate in zip(config['candidates'],result['candidates']):
    platform=Path(profile['platform_config']);settings=json.loads(platform.read_text());acceptance=root/(candidate['id']+'-api.json');api=dict(base_url='http://fixture',context_length=100,max_requests=4,max_reserved_tokens=1000,cache_usage_profile='vllm_automatic_prefix_cache_v1',require_backend_usage_evidence=False);write_json(acceptance,api)
    settings.update(api_acceptance_config=str(acceptance),frontend=dict(base_url='http://fixture'));write_json(platform,settings);profile['platform_sha256']=file_digest(platform)
    for trial in candidate['trials']:
     directory=root/trial['candidate_id']/str(trial['group']);directory.mkdir(parents=True);identity={**result['identity'],'trial_id':f"group-{trial['group']}-{candidate['id']}",'candidate_id':candidate['id'],'group':trial['group'],'deployment_id':trial['deployment']['deployment_id'],'role':'candidate-api-capture'}
     write_json(directory/'result.json',dict(kind='measured',passed=True,identity=identity));write_json(directory/'api_input_config.json',api);write_json(directory/'api_contract.json',dict(cache_profile=api['cache_usage_profile'],require_backend_usage_evidence=False,context_length=100,max_requests=4,max_reserved_tokens=1000));trial['deployment']['endpoint']='http://fixture/v1/completions';trial['api']=dict(directory=str(directory.relative_to(root)),result_sha256=file_digest(directory/'result.json'),evidence=[dict(path=path.name,sha256=file_digest(path)) for path in sorted(directory.iterdir())])
   with patch('kseo.serving_acceptance.audit_api',return_value=dict(passed=True)):self.assertTrue(audit_search(root,config,task,result)['passed'])
   with patch('kseo.serving_acceptance.audit_api',return_value=dict(passed=False)):self.assertFalse(audit_search(root,config,task,result)['passed'])
   target=root/result['candidates'][1]['trials'][0]['api']['directory']/'api_input_config.json';saved=json.loads(target.read_text());saved['base_url']='http://different-fixture';write_json(target,saved)
   with patch('kseo.serving_acceptance.audit_api',return_value=dict(passed=True)):self.assertFalse(audit_search(root,config,task,result)['passed'])
 def test_controlled_pause_before_trial_launch_is_persisted(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);config,task,result=self.fixture(root);config.update(research_sources=['synthetic'],technique_applicability=['synthetic'],terminal_review=dict(unresolved_high_value=[]));write_json(root/'task.json',task);write_json(root/'identity.json',result['identity']);(root/'pause.request').touch();stage=root/'stage';stage.mkdir()
   env=dict(KSEO_RUN_DIR=str(root),KSEO_STAGE_DIR=str(stage),KSEO_IDENTITY_PATH=str(root/'identity.json'),KSEO_SERVING_CONTRACT=str(root/'task.json'),KSEO_RESULT_PATH=str(stage/'result.json'))
   with patch.dict(os.environ,env):
    search=Search(config)
    with patch.object(search,'trial') as trial:search.run();trial.assert_not_called()
   self.assertTrue(json.loads((stage/'result.json').read_text())['paused'])

 def reviewed_search(self,root):
  config,task,result=self.fixture(root)
  config.update(research_sources=['synthetic'],technique_applicability=['synthetic'],require_post_measurement_review=True,terminal_review=dict(unresolved_high_value=['review after measurements']))
  write_json(root/'task.json',task);write_json(root/'identity.json',result['identity'])
  write_json(root/'search_state.json',dict(trials=[trial for candidate in result['candidates'] for trial in candidate['trials']]))
  (root/'search_selection.json').unlink();stage=root/'stage';stage.mkdir()
  env=dict(KSEO_RUN_DIR=str(root),KSEO_STAGE_DIR=str(stage),KSEO_IDENTITY_PATH=str(root/'identity.json'),KSEO_SERVING_CONTRACT=str(root/'task.json'),KSEO_RESULT_PATH=str(stage/'result.json'))
  return config,task,result,stage,env

 def test_completed_search_waits_for_data_bound_review_without_rerunning_trials(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);config,task,result,stage,env=self.reviewed_search(root)
   with patch.dict(os.environ,env):
    search=Search(config)
    with patch.object(search,'trial') as trial:
     search.run();search.run();trial.assert_not_called()
   paused=json.loads((stage/'result.json').read_text());self.assertTrue(paused['paused']);self.assertEqual(paused['boundary'],'post_measurement_review');self.assertFalse((root/'search_selection.json').exists())
   self.assertEqual(len(json.loads((root/'search_terminal_review_request.json').read_text())['candidates']),2)

 def test_stale_or_unresolved_review_cannot_select_and_valid_review_resumes(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);config,task,result,stage,env=self.reviewed_search(root)
   with patch.dict(os.environ,env):
    search=Search(config);search.run();request=json.loads((root/'search_terminal_review_request.json').read_text())
    review=dict(kind='measured_review',identity=result['identity'],measurements_sha256=request['measurements_sha256'],decision='accept_cohort',unresolved_high_value=[],rationale='Synthetic evidence-only fixture',directions=['synthetic measured alternatives'])
    for invalid in [{**review,'measurements_sha256':'0'*64},{**review,'unresolved_high_value':['unresolved route hypothesis']},{**review,'identity':dict(run_id='other')},{**review,'rationale':''}]:
     write_json(root/'search_terminal_review.json',invalid);search.run();self.assertTrue(json.loads((stage/'result.json').read_text())['paused']);self.assertFalse((root/'search_selection.json').exists())
    write_json(root/'search_terminal_review.json',review)
    with patch.object(search,'trial') as trial:accepted=search.run();trial.assert_not_called()
   self.assertEqual(accepted['selected'],'faster');self.assertEqual(accepted['terminal_review']['measurements_sha256'],request['measurements_sha256'])

 def test_independent_review_binding_rejects_missing_and_forged_measurements(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);config,task,result=self.fixture(root);config['require_post_measurement_review']=True
   self.assertIn('post_measurement_review',audit_search(root,config,task,result)['issues'])
   review=dict(kind='measured_review',identity=result['identity'],measurements_sha256=digest(dict(identity=result['identity'],config_sha256=digest(config),candidates=result['candidates'])),decision='accept_cohort',unresolved_high_value=[],rationale='Synthetic evidence-only fixture',directions=['synthetic measured alternatives'])
   path=root/'search_terminal_review.json';write_json(path,review);result['terminal_review']={**review,'evidence':dict(path=path.name,sha256=file_digest(path))}
   self.assertTrue(audit_search(root,config,task,result)['passed'])
   result['candidates'][1]['measurements']['64k']['ttft_p90']=1
   self.assertIn('post_measurement_review',audit_search(root,config,task,result)['issues'])
 def test_selection_ignores_reference_limits(self):
  with tempfile.TemporaryDirectory() as temp:
   config,task,result=self.fixture(Path(temp));base,fast=result['candidates'];self.assertEqual(choose_final([base,fast],config['final_selection'])['id'],'faster');self.assertEqual(choose_final([base],config['final_selection'])['id'],'baseline')
 def test_platform_invocation_does_not_mutate_parent_task(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);config,task,result=self.fixture(root);write_json(root/'task.json',task);write_json(root/'identity.json',result['identity']);before=file_digest(root/'task.json');stage=root/'stage';stage.mkdir()
   env=dict(KSEO_RUN_DIR=str(root),KSEO_STAGE_DIR=str(stage),KSEO_IDENTITY_PATH=str(root/'identity.json'),KSEO_SERVING_CONTRACT=str(root/'task.json'),KSEO_RESULT_PATH=str(stage/'result.json'))
   with patch.dict(os.environ,env):
    search=Search(config);out=stage/'selected-platform'
    def run(*args,**kwargs):
     write_json(Path(kwargs['env']['KSEO_RESULT_PATH']),dict(passed=True,kind='measured',identity=result['identity']));return type('Return',(),{'returncode':0})()
    with patch('kseo.serving_search.subprocess.run',side_effect=run):search.invoke(config['candidates'][0],'deploy',root,out)
   self.assertEqual(file_digest(root/'task.json'),before)

 def test_final_api_uses_selected_profile_and_parent_evidence_directory(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);config,task,result=self.fixture(root);stage=root/'steps/api';stage.mkdir(parents=True)
   selected=config['candidates'][1];profile_path=Path(selected['platform_config']);profile=json.loads(profile_path.read_text())
   acceptance=root/'selected-api.json';write_json(acceptance,dict(base_url='http://127.0.0.1:24021',gateway_admin_url='http://127.0.0.1:24011'))
   profile.update(api_acceptance_config=str(acceptance),frontend=dict(base_url='http://127.0.0.1:24021',gateway_config=dict(router=dict(gateway=dict(port=24011)))))
   write_json(profile_path,profile);selected['platform_sha256']=file_digest(profile_path)
   write_json(root/'search_selection.json',dict(candidate_id='faster',platform_sha256=selected['platform_sha256']))
   runtime=dict(candidate_id='faster',endpoint='http://127.0.0.1:24021/v1/completions',platform_config_sha256=selected['platform_sha256'])
   write_json(root/'state.json',dict(results=dict(deploy=dict(runtime=runtime))))
   write_json(root/'task.json',task);write_json(root/'identity.json',result['identity'])
   env=dict(KSEO_RUN_DIR=str(root),KSEO_STAGE_DIR=str(stage),KSEO_IDENTITY_PATH=str(root/'identity.json'),KSEO_SERVING_CONTRACT=str(root/'task.json'),KSEO_RESULT_PATH=str(stage/'result.json'))
   calls=[]
   def run(command,**kwargs):
    calls.append(command);self.assertIn('kseo.serving_acceptance',command);self.assertEqual(command[command.index('--config')+1],str(acceptance));self.assertEqual(command[command.index('--out')+1],str(stage))
    write_json(stage/'result.json',dict(kind='measured',passed=True,identity=result['identity']));return Mock(returncode=0)
   with patch.dict(os.environ,env):
    search=Search(config)
    with patch('kseo.serving_search.subprocess.run',side_effect=run):search.final_stage('api')
    self.assertEqual(len(calls),1)
    # Fault-injecting acceptance must never be pointed at a stale baseline.
    runtime['endpoint']='http://127.0.0.1:24121/v1/completions';write_json(root/'state.json',dict(results=dict(deploy=dict(runtime=runtime))))
    with patch('kseo.serving_search.subprocess.run') as call:
     with self.assertRaises(KSEOError):search.final_stage('api')
     call.assert_not_called()

if __name__=='__main__':unittest.main()
