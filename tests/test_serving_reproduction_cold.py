"""Synthetic CPU regression: reproduction must clear API-warmed KV before measuring."""
import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_serving_search_cold as fixtures
from kseo.serving_reproduction import run_cold_reproduction
from kseo.serving_platform import Platform
from kseo.util import KSEOError, file_digest, read_json, write_json


class ColdReproductionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.SearchColdTests('test_each_point_is_cold_and_observed_before_measuring')
        self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        stage = f.root / 'steps/reproduce/selected-platform'; stage.mkdir(parents=True)
        self.platform = SimpleNamespace(root=f.root, stage=stage, identity=f.identity,
            config=f.profile, task=dict(workflow='best'))
        self.platform.observe_start = self.observe_start
        self.platform.observe_stop = self.observe_stop
        self.original_stage = stage
        self.events = []
        self.fault = None
        self.identity = dict(run_id='independent',parent_run_id='synthetic',contract_sha256='a'*64,role='evaluator')

    def restart(self,platform,cid):
        self.events.append('clear')
        detail=self.fixture.cold(platform.stage,cid)
        if self.fault=='warm_native':
            target=platform.stage/'cold-start';p=target/'cold-metrics.prom'
            p.write_text(p.read_text().replace('vllm:generation_tokens_total{engine="0"} 0','vllm:generation_tokens_total{engine="0"} 1'))
            meta=read_json(target/'cold-metrics.json');meta['sha256']=file_digest(p);write_json(target/'cold-metrics.json',meta)
            manifest=read_json(target/'manifest.json');manifest['files']={p.name:file_digest(p) for p in target.iterdir() if p.name!='manifest.json'};write_json(target/'manifest.json',manifest);detail['sha256']=file_digest(target/'manifest.json')
        runtime=self.fixture.runtime if self.fault!='wrong_deployment' else {**self.fixture.runtime,'deployment_id':'other'}
        write_json(Path(os.environ['KSEO_RESULT_PATH']),dict(kind='measured',passed=True,identity=platform.identity,runtime=runtime,cache_start=detail))

    def observe_start(self):
        self.events.append('observe_start')
        self.fixture.provider([],env={**os.environ,'KSEO_SERVING_STAGE':'observe_start','KSEO_STAGE_DIR':str(self.platform.stage)})

    def observe_stop(self):
        self.events.append('observe_stop')
        start=self.platform.stage.parent/'reproduction-observe-start'
        value=read_json(start/'result.json');value['runtime']['stopped']=True
        if self.fault=='wrong_phase':value['runtime']['phase']='other-case'
        write_json(Path(os.environ['KSEO_RESULT_PATH']),value)
        if self.fault=='wrong_gpu':
            directory=Path(value['runtime']['directory']);p=directory/'gpu.jsonl';p.write_text(json.dumps(dict(returncode=0,devices=[dict(uuid='foreign',memory_used_mib=10)]))+'\n')
            summary=read_json(directory/'summary.json');summary['gpu_raw_sha256']=file_digest(p);write_json(directory/'summary.json',summary)

    def measure(self,*args,**kwargs):
        self.events.append('measure')
        self.fixture.fault=self.fault
        return self.fixture.measure(*args,**kwargs)

    def run_reproduction(self):
        with patch('kseo.serving_cache_start.restart_point',side_effect=self.restart), \
             patch('kseo.serving_reproduction.run_case',side_effect=self.measure), \
             patch('kseo.serving_reproduction.audit_case',return_value=dict(passed=True)), \
             patch('kseo.serving_reproduction.matches_report',return_value=True):
            return run_cold_reproduction(self.platform,self.fixture.cases[0],self.fixture.root/'manifest.json',self.fixture.runtime,self.identity)

    def test_clear_and_monitor_before_measurement_with_independent_epoch(self):
        with patch.dict(os.environ,dict(KSEO_RESULT_PATH='parent-result',KSEO_CACHE_POINT='parent-point',KSEO_OBSERVATION_PHASE='parent-phase')):
            result,details=self.run_reproduction()
            self.assertEqual(os.environ['KSEO_RESULT_PATH'],'parent-result')
            self.assertEqual(os.environ['KSEO_CACHE_POINT'],'parent-point')
            self.assertEqual(os.environ['KSEO_OBSERVATION_PHASE'],'parent-phase')
        self.assertTrue(result['passed']);self.assertTrue(details['independent']['passed'])
        self.assertEqual(self.events,['clear','observe_start','measure','observe_stop'])
        self.assertEqual(details['cache_start']['independent']['all_backend_components_restarted'],3)
        row=json.loads((self.original_stage/'reproduction-case/requests.jsonl').read_text())
        self.assertEqual(row['run_id'],'independent');self.assertEqual(row['parent_run_id'],'synthetic')
        self.assertEqual(row['cache_epoch'],details['cache_start']['independent']['epoch'])
        self.assertTrue((self.platform.root/details['cache_start']['directory']).is_dir())
        self.assertEqual(self.platform.stage,self.original_stage)

    def test_nonempty_native_counters_stop_before_any_request(self):
        self.fault='warm_native'
        with self.assertRaisesRegex(KSEOError,'计时前'):self.run_reproduction()
        self.assertEqual(self.events,['clear']);self.assertEqual(self.platform.stage,self.original_stage)

    def test_wrong_runtime_stops_before_measurement(self):
        self.fault='wrong_deployment'
        with self.assertRaisesRegex(KSEOError,'实际部署'):self.run_reproduction()
        self.assertEqual(self.events,['clear'])

    def test_wrong_request_epoch_is_rejected_by_raw_binding(self):
        self.fault='wrong_epoch'
        with self.assertRaisesRegex(KSEOError,'未绑定'):self.run_reproduction()
        self.assertFalse((self.original_stage/'reproduction_cold_audit.json').exists())

    def test_request_before_empty_cache_ready_is_rejected(self):
        self.fault='request_before_ready'
        with self.assertRaisesRegex(KSEOError,'未绑定'):self.run_reproduction()

    def test_request_failure_stops_observer_and_restores_environment(self):
        self.fault='request_error'
        with patch.dict(os.environ,dict(KSEO_RESULT_PATH='parent-result',KSEO_OBSERVATION_PHASE='parent-phase')):
            with self.assertRaisesRegex(KSEOError,'request failure'):self.run_reproduction()
            self.assertEqual(os.environ['KSEO_RESULT_PATH'],'parent-result')
            self.assertEqual(os.environ['KSEO_OBSERVATION_PHASE'],'parent-phase')
        self.assertEqual(self.events,['clear','observe_start','measure','observe_stop'])
        self.assertEqual(self.platform.stage,self.original_stage)

    def test_monitor_from_other_phase_cannot_satisfy_reproduction(self):
        self.fault='wrong_phase'
        with self.assertRaisesRegex(KSEOError,'采样器'):self.run_reproduction()

    def test_foreign_gpu_sample_is_rejected_independently(self):
        self.fault='wrong_gpu'
        with self.assertRaisesRegex(KSEOError,'GPU采样'):self.run_reproduction()

    def test_existing_case_evidence_is_preserved_without_new_clear(self):
        (self.original_stage/'reproduction-case').mkdir()
        with self.assertRaisesRegex(KSEOError,'已有复现case'):self.run_reproduction()
        self.assertEqual(self.events,[])

    def test_helper_cannot_be_used_to_change_day0_policy(self):
        self.platform.task['workflow']='day0'
        with self.assertRaisesRegex(KSEOError,'只用于BSEO'):self.run_reproduction()
        self.assertEqual(self.events,[])


class ReproductionDispatchTests(unittest.TestCase):
    def deployment(self,workflow):
        import tempfile
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        root=Path(temp.name);stage=root/'stage';stage.mkdir()
        acceptance=root/'acceptance.json';write_json(acceptance,dict(base_url='http://synthetic'))
        case=dict(id='c1',body_tokens=1024,concurrency=1,shared_prefix_ratio=0,capability='SUPPORTED')
        manifest=root/'manifest.json';write_json(manifest,dict(cases=[case]))
        p=object.__new__(Platform);p.stage=stage;p.root=root;p.state=dict(deployments=[])
        p.identity=dict(run_id='parent',contract_sha256='a'*64);p.task=dict(workflow=workflow,inputs=dict(image='image'),dataset_manifest=str(manifest))
        p.resources=dict(keys=['host:gpu'],gpu_count=1);p.allocation=dict(training_id=1)
        p.config=dict(backend=dict(argv=['synthetic'],env={},health_url='http://synthetic/health'),frontend=dict(base_url='http://synthetic',components=[]),api_acceptance_config=str(acceptance))
        p.save=lambda:None;p.stop_all=lambda:None;p.backend_ready=lambda:True;p.health=lambda url:True;p.queue=lambda *args:'model-command'
        p.emit=lambda passed,**kwargs:dict(passed=passed,**kwargs)
        return p

    def test_best_deploy_calls_cold_reproduction_only_after_api_success(self):
        p=self.deployment('best');events=[]
        def api(*args,**kwargs):events.append('api');return Mock(returncode=0)
        def cold(*args):
            events.append('cold');self.assertEqual(args[-1]['role'],'evaluator');self.assertNotEqual(args[-1]['run_id'],'parent')
            return dict(passed=True,raw_sha256='b'*64),dict(cache_protocol='cold')
        with patch('kseo.serving_platform.subprocess.run',side_effect=api),patch('kseo.serving_reproduction.run_cold_reproduction',side_effect=cold),patch('kseo.serving_platform.run_case') as old:
            result=p.deploy(reproduction=True)
        self.assertEqual(events,['api','cold']);old.assert_not_called();self.assertEqual(result['reproduction']['cache_protocol'],'cold')

    def test_day0_retains_the_original_reproduction_path(self):
        p=self.deployment('day0')
        with patch('kseo.serving_platform.subprocess.run',return_value=Mock(returncode=0)),patch('kseo.serving_reproduction.run_cold_reproduction') as cold,patch('kseo.serving_platform.run_case',return_value=dict(passed=True,raw_sha256='b'*64)) as old:
            result=p.deploy(reproduction=True)
        cold.assert_not_called();old.assert_called_once();self.assertTrue(result['passed'])
