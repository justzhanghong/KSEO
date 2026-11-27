"""Synthetic CPU boundary tests; providers and requests never launch a model."""
import copy
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import test_serving_cache_start as cold_fixture
import test_serving_search as search_fixture
from kseo.serving_evaluator import audit_search, audit_search_point
from kseo.serving_search import Search
from kseo.util import KSEOError, file_digest, write_json
from kseo.workflows.serving import ServingRunner


class SearchColdTests(unittest.TestCase):
    def setUp(self):
        self.fixture = cold_fixture.ColdPointTests('test_full_owned_group_and_zero_counters_pass')
        self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root / 'run'; self.root.mkdir()
        self.stage = self.root / 'steps/search'; self.stage.mkdir(parents=True)
        self.runtime = {**self.fixture.runtime, 'endpoint':'http://synthetic/v1/completions'}
        self.profile = copy.deepcopy(self.fixture.profile)
        self.profile['resources'] = dict(gpu_count=1, keys=['host:gpu'])
        self.profile_path = self.root / 'profile.json'; write_json(self.profile_path,self.profile)
        self.candidate = dict(id='baseline',platform_config=str(self.profile_path),
            platform_sha256=file_digest(self.profile_path),techniques=['batching'])
        self.cases = [dict(id='c1',body_tokens=65536),dict(id='c2',body_tokens=131072)]
        self.config = dict(candidates=[self.candidate],repeat_groups=3,point_cache_isolation=True)
        task = dict(mode='measured',dataset_manifest=str(self.root/'manifest.json'),
            resources=self.profile['resources'],assets=dict(group=dict(path=str(self.fixture.path),sha256=file_digest(self.fixture.path))))
        self.identity = dict(run_id='synthetic',contract_sha256='a'*64)
        write_json(self.root/'task.json',task); write_json(self.root/'identity.json',self.identity)
        write_json(self.root/'manifest.json',dict(cases=self.cases))
        self.env = dict(KSEO_RUN_DIR=str(self.root),KSEO_STAGE_DIR=str(self.stage),
            KSEO_RESULT_PATH=str(self.stage/'result.json'),KSEO_SERVING_CONTRACT=str(self.root/'task.json'),
            KSEO_IDENTITY_PATH=str(self.root/'identity.json'))
        with patch.dict(os.environ,self.env): self.search = Search(self.config)
        self.search.accept_candidate_api = Mock(return_value=dict(passed=True))
        self.calls=[]; self.measured=[]; self.fault=None

    def cold(self,directory,cid):
        target=directory/'cold-start'; shutil.copytree(self.fixture.directory,target)
        n=1 if cid=='c1' else 2
        status=dict(owner='owner',host='host',argv_sha256=self.fixture.policy['backend_argv_sha256'])
        old_pid=10*n; new_pid=10*(n+1); started=1+(n-1)*3
        previous=dict(status,status='RUNNING',pid=old_pid,start_ticks=str(old_pid),started_at=started)
        write_json(target/'previous-status.json',previous)
        write_json(target/'old-status.json',dict(previous,status='COMPLETED',cancel_requested_at=started+.5,finished_at=started+1,exit_code=0))
        write_json(target/'new-status.json',dict(status,status='RUNNING',pid=new_pid,start_ticks=str(new_pid),started_at=started+2))
        metrics=json.loads((target/'cold-metrics.json').read_text());metrics['wall_end']=started+4
        write_json(target/'cold-metrics.json',metrics)
        manifest=copy.deepcopy(self.fixture.manifest)
        manifest.update(case_id=cid,epoch=str(n)*32,previous_model_command='old' if n==1 else 'new1',
            model_command='new'+str(n),runtime=self.runtime,previous_process=dict(pid=old_pid,start_ticks=str(old_pid)))
        if self.fault=='reused_process' and n==2:
            value=json.loads((target/'new-status.json').read_text());value.update(pid=20,start_ticks='20');write_json(target/'new-status.json',value)
        manifest['files']={p.name:file_digest(p) for p in target.iterdir() if p.name!='manifest.json'}
        write_json(target/'manifest.json',manifest)
        return dict(directory='cold-start',sha256=file_digest(target/'manifest.json'),epoch=manifest['epoch'])

    def provider(self,command,**kwargs):
        env=kwargs['env']; stage=env['KSEO_SERVING_STAGE']; cid=env.get('KSEO_CACHE_POINT'); directory=Path(env['KSEO_STAGE_DIR'])
        self.calls.append((stage,cid)); result=dict(kind='measured',passed=True,identity=self.identity)
        if stage=='deploy': result['runtime']=self.runtime
        elif stage=='cache_start': result.update(runtime=self.runtime,cache_start=self.cold(directory,cid))
        elif stage=='observe_start':
            obs=directory/'observation';obs.mkdir()
            (obs/'gpu.jsonl').write_text(json.dumps(dict(returncode=0,devices=[dict(uuid='gpu',memory_used_mib=10)]))+'\n')
            (obs/'model_log_fragment.txt').write_text('synthetic; no model or GPU\n')
            write_json(obs/'summary.json',dict(gpu_raw_sha256=file_digest(obs/'gpu.jsonl'),
                model_log_fragment_sha256=file_digest(obs/'model_log_fragment.txt'),sampled_peak_memory_mib={'gpu':10}))
            result['runtime']=dict(phase=env['KSEO_OBSERVATION_PHASE'],directory=str(obs),key='observer-'+cid,stopped=False)
            if self.fault=='reused_observer': result['runtime']['key']='one-observer'
        elif stage=='observe_stop':
            start=directory.parent/('observe_start-'+cid)
            result['runtime']={**json.loads((start/'result.json').read_text())['runtime'],'stopped':True}
            if self.fault=='wrong_phase': result['runtime']['phase']='search-other'
        write_json(Path(env['KSEO_RESULT_PATH']),result)
        return Mock(returncode=0)

    def measure(self,case,dataset,out,endpoint,**kwargs):
        cid=case['id']; self.calls.append(('measure',cid)); self.measured.append(cid)
        if self.fault=='request_error': raise KSEOError('synthetic request failure')
        out.mkdir(parents=True)
        begin=time.perf_counter(); wall=time.time()
        row=dict(kwargs['identity'],request_id=cid,wall_start=wall,wall_end=time.time(),
            start_monotonic=begin,end_monotonic=time.perf_counter(),output_tokens=256)
        if self.fault=='wrong_epoch': row['cache_epoch']='f'*32
        if self.fault=='request_before_ready': row['wall_start']=0
        (out/'requests.jsonl').write_text(json.dumps(row)+'\n')
        return dict(passed=True,case_id=cid,raw_sha256=file_digest(out/'requests.jsonl'))

    def run_trial(self):
        with patch('kseo.serving_search.subprocess.run',side_effect=self.provider), \
             patch('kseo.serving_search.run_case',side_effect=self.measure), \
             patch('kseo.serving_search.audit_case',return_value=dict(passed=True)), \
             patch('kseo.serving_search.matches_report',return_value=True):
            return self.search.trial(self.candidate,0,self.cases)

    def test_each_point_is_cold_and_observed_before_measuring(self):
        trial=self.run_trial()
        self.assertEqual(self.calls,[('preflight',None),('deploy',None),('cache_start','c1'),('observe_start','c1'),
            ('measure','c1'),('observe_stop','c1'),('cache_start','c2'),('observe_start','c2'),
            ('measure','c2'),('observe_stop','c2'),('cleanup',None)])
        self.assertEqual(trial['status'],'COMPLETED'); self.assertTrue(trial['cleaned'])
        records=list(trial['cases'].values())
        self.assertNotEqual(records[0]['cache_start']['independent']['epoch'],records[1]['cache_start']['independent']['epoch'])
        self.assertTrue(all(r['point_audit']['passed'] for r in records))

    def test_new_measured_search_cannot_opt_out(self):
        self.search.config['point_cache_isolation']=False
        with self.assertRaisesRegex(KSEOError,'point_cache_isolation'): self.run_trial()
        self.assertEqual(self.calls,[])

    def test_unfrozen_cache_group_stops_before_any_lifecycle_action(self):
        self.search.task['assets']={}
        with self.assertRaisesRegex(KSEOError,'独立冻结'): self.run_trial()
        self.assertEqual(self.calls,[])

    def test_non_boolean_isolation_is_rejected(self):
        config={**self.config,'point_cache_isolation':'true'}
        with patch.dict(os.environ,self.env):
            with self.assertRaisesRegex(KSEOError,'布尔'): Search(config)

    def test_reused_backend_cannot_run_second_point(self):
        self.fault='reused_process'
        with self.assertRaises(KSEOError): self.run_trial()
        self.assertEqual(self.measured,['c1']);self.assertEqual(self.calls[-1],('cleanup',None))

    def test_wrong_epoch_fails_and_cleans(self):
        self.fault='wrong_epoch'
        with self.assertRaises(KSEOError): self.run_trial()
        self.assertEqual(self.calls[-1],('cleanup',None));self.assertEqual(self.search.state['trials'][0]['cases'],{})

    def test_request_before_empty_cache_proof_fails(self):
        self.fault='request_before_ready'
        with self.assertRaises(KSEOError): self.run_trial()
        self.assertEqual(self.calls[-1],('cleanup',None))

    def test_wrong_observer_phase_cannot_pass_with_valid_gpu_samples(self):
        self.fault='wrong_phase'
        with self.assertRaisesRegex(KSEOError,'采样器|目录'): self.run_trial()
        self.assertEqual(self.calls[-1],('cleanup',None))

    def test_reused_observer_is_rejected(self):
        self.fault='reused_observer'
        with self.assertRaisesRegex(KSEOError,'监控采样器'): self.run_trial()
        self.assertEqual(self.calls[-1],('cleanup',None))

    def test_request_failure_still_stops_monitor_and_cleans(self):
        self.fault='request_error'
        with self.assertRaisesRegex(KSEOError,'request failure'): self.run_trial()
        self.assertEqual(self.calls[-2:],[('observe_stop','c1'),('cleanup',None)])

    def test_independent_reaudit_rejects_a_monitor_that_started_too_late(self):
        record=self.run_trial()['cases']['c1'];p=self.root/record['observation']['start_directory']/'lifecycle_timing.json'
        timing=json.loads(p.read_text());timing['finished_monotonic']=float('inf');p.write_text(json.dumps(timing))
        with self.assertRaisesRegex(KSEOError,'时间窗口'):
            audit_search_point(self.root,self.profile,self.runtime,'c1',record,self.identity,profile_sha256=self.candidate['platform_sha256'])
        request=json.loads((self.root/record['directory']/'requests.jsonl').read_text())
        timing['finished_monotonic']=request['start_monotonic']+1;write_json(p,timing)
        with self.assertRaisesRegex(KSEOError,'包围'):
            audit_search_point(self.root,self.profile,self.runtime,'c1',record,self.identity,profile_sha256=self.candidate['platform_sha256'])

    def test_independent_search_rejects_missing_cold_evidence_despite_claimed_validity(self):
        fixture=search_fixture.SearchTests('test_independent_three_group_audit_and_forged_mean_rejected')
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);config,task,result=fixture.fixture(root);config['point_cache_isolation']=True
            report=audit_search(root,config,task,result)
        self.assertFalse(report['passed']);self.assertTrue(any(i.startswith('candidate_cold_point:') for i in report['issues']))


class FinalPointObservationCoverageTests(unittest.TestCase):
    def audit(self,workflow,phases):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);runner=object.__new__(ServingRunner);runner.root=root
            manifest=root/'manifest.json';profile=root/'profile.json';contract=root/'search.json'
            write_json(profile,dict(benchmark_cache_start={}));write_json(contract,{})
            write_json(root/'search_selection.json',dict(platform_config=str(profile)))
            cases=[dict(id='c1',capability='SUPPORTED'),dict(id='c2',capability='SUPPORTED')]
            runner.config=dict(workflow=workflow,dataset_manifest=str(manifest),search_contract=str(contract))
            runner.measurement_gpu_count=Mock(return_value=1)
            runner._dataset=Mock(return_value=(manifest,dict(cases=cases,stability=dict(id='stable'))))
            runner.state=dict(run_id='synthetic',contract_sha256='a'*64,case_results=dict(benchmark={c['id']:dict(directory=c['id'],summary={},cache_start=dict(directory='cold/'+c['id'])) for c in cases},
                stability=dict(stable=dict(directory='stable',summary={}))),results=dict(deploy=dict(runtime=dict(gpu_uuids=['host:gpu'])),search={}))
            for phase in phases:runner.state['results']['observe_stop-'+phase]=dict(runtime=dict(directory='synthetic',phase=phase))
            def cold(path,**kwargs):
                cid=kwargs['case_id'];return dict(epoch=cid,model_command=cid,new_process=dict(pid=cid,start_ticks=cid))
            with patch('kseo.workflows.serving.verify_assets'),patch('kseo.workflows.serving.audit_case',return_value=dict(passed=True)), \
                 patch('kseo.workflows.serving.matches_report',return_value=True),patch('kseo.serving_cache_evaluator.audit_cache_start',side_effect=cold), \
                 patch('kseo.serving_cache_evaluator.audit_point_requests',return_value=dict(passed=True)), \
                 patch('kseo.serving_measure.audit_observation',return_value=dict(passed=True)), \
                 patch('kseo.serving_acceptance.audit_api',return_value=dict(passed=True)),patch('kseo.serving_evaluator.audit_search',return_value=dict(passed=True)):
                return runner.audit()

    def test_complete_best_point_monitors_pass_real_audit_coverage(self):
        self.assertTrue(self.audit('best',['benchmark-c1','benchmark-c2','stability'])['passed'])

    def test_legacy_benchmark_label_cannot_hide_a_missing_best_point(self):
        report=self.audit('best',['benchmark-c1','benchmark','stability'])
        self.assertFalse(report['passed'])
        check=next(x for x in report['checks'] if x['name']=='observation_phase_coverage')
        self.assertEqual(check['expected'],['benchmark-c1','benchmark-c2','stability'])

    def test_day0_keeps_original_phase_coverage(self):
        self.assertTrue(self.audit('day0',['benchmark','stability'])['passed'])
