"""独立整轮审计对抗回归；仅localhost手写协议，无模型/GPU信用。"""
import copy,hashlib,importlib.util,json,sys,tempfile,unittest
from unittest.mock import patch
from pathlib import Path
import test_replay_load as fixtures
from kseo import serving_replay_load as load
from kseo.util import KSEOError,file_digest

from kseo import serving_replay_audit as audit

class WholeRunAuditTests(unittest.TestCase):
    def fixture(self):
        fixture=fixtures.ReplayLoadTests('test_end_to_end_retains_original_payloads_full_plan_and_raw_error');fixture.setUp();self.addCleanup(fixture.doCleanups)
        path,config,source=fixture.contract();config['cache_profile']='vllm_automatic_prefix_cache_v1'
        config['files']['whole_run_auditor_source']=dict(path=str(Path(audit.__file__).resolve()),sha256=file_digest(Path(audit.__file__)))
        path.write_text(json.dumps(config));out=fixture.root/'run';load.run(path,out)
        return path,config,out,fixture.root

    def test_whole_http_recomputation_ignores_capture_verdict_and_keeps_resource_unknown(self):
        path,config,out,root=self.fixture();p=out/'result.json';result=json.loads(p.read_text());result.update(passed=True,production_verdict='通过',execution_completed=False,completed_raw_requests=999);p.write_text(json.dumps(result))
        report=audit.audit(path,out,root/'independent')
        self.assertTrue(report['raw_evidence_valid']);self.assertEqual(report['schedule']['attempted'],4)
        self.assertTrue(report['schedule']['coverage_complete']);self.assertEqual(report['independent_statistics']['counts'],dict(success=3,context_rejected=1))
        canonical=[json.loads(line) for line in (root/'independent/requests.jsonl').read_text().splitlines()]
        self.assertEqual([row.get('theoretical_cache_read_tokens') for row in canonical],[0,2,None,0])
        self.assertEqual(report['schedule']['completion_reason'],'all_requests_completed')
        self.assertLess(report['schedule']['load_window_seconds'],config['duration_seconds'])
        self.assertEqual(report['independent_statistics']['success_rate'],1)
        self.assertEqual(report['status'],'证据不足');self.assertIsNone(report['resource_observation']['process_restarts'])
        self.assertFalse(report['passed']);self.assertEqual(report['production_verdict'],'证据不足')

    def test_full_coverage_is_required_only_for_completion_before_deadline(self):
        plan=[dict(ordinal=i,request_id=str(i),session=str(i),scheduled_seconds=i) for i in range(2)]
        events=[dict(plan[0],kind=kind,monotonic=t,origin_monotonic=10,deadline_monotonic=20,
            source_request_id='0',source_session='0',transport_request_id='t0',wire_payload_sha256='a'*64)
            for kind,t in [('dispatch_intent',10),('http_attempt',10),('http_terminal',12)]]
        terminals=[dict(ordinal=0,source_request_id='0',source_session='0',transport_request_id='t0',raw_file='raw',raw_sha256='a'*64)]
        unsent=[dict(ordinal=1,source_request_id='1',source_session='1',scheduled_seconds=1,dispatch_intent_exists=False)]
        clock=dict(origin_monotonic=10,deadline_monotonic=20,observed_window_end_monotonic=12,drained_monotonic=20)
        config=dict(duration_seconds=10,concurrency=2)
        raw=lambda _:dict(start_monotonic=10,end_monotonic=12)
        with self.assertRaisesRegex(KSEOError,'提前结束'):
            audit.ledger(plan,events,terminals,unsent,clock,config,raw,allow_early_completion=True)
        clock['observed_window_end_monotonic']=20
        _,_,schedule=audit.ledger(plan,events,terminals,unsent,clock,config,raw,allow_early_completion=True)
        self.assertEqual(schedule['completion_reason'],'deadline_reached')
        self.assertFalse(schedule['coverage_complete'])

    def test_source_plan_cannot_lose_one_request(self):
        path,_,out,root=self.fixture();p=out/'plan.jsonl';p.write_text(p.read_text().splitlines()[0]+'\n')
        with self.assertRaisesRegex(KSEOError,'完整冻结索引'):audit.audit(path,out,root/'independent')

    def test_service_health_and_early_terminal_evidence_can_pass(self):
        path,_,out,root=self.fixture()
        resources=dict(complete=True,oom=0,process_restarts=0,hangs=0,leaks=0)
        with patch.object(audit,'native_accounting',return_value={'complete':True,'issues':[]}), patch.object(audit,'resource_observation',return_value=resources):
            report=audit.audit(path,out,root/'independent')
        self.assertTrue(report['passed'])
        self.assertEqual(report['schedule']['completion_reason'],'all_requests_completed')

    def test_changed_http_raw_is_not_accepted_by_terminal_flag(self):
        path,_,out,root=self.fixture();p=next((out/'raw').glob('*.json'));p.write_text('{}')
        with self.assertRaisesRegex(KSEOError,'SHA'):audit.audit(path,out,root/'independent')

    def test_malformed_sse_is_a_failed_request_and_stays_in_denominator(self):
        path,_,out,root=self.fixture();p=out/'raw/000000.json';raw=json.loads(p.read_text());raw['sse_lines'][-1]['line']='data: {"type":"message_delta"}';p.write_text(json.dumps(raw))
        terminal=out/'terminal.jsonl';items=[json.loads(line) for line in terminal.read_text().splitlines()]
        next(item for item in items if item['ordinal']==0)['raw_sha256']=file_digest(p)
        terminal.write_text(''.join(json.dumps(row)+'\n' for row in items))
        report=audit.audit(path,out,root/'independent')
        self.assertEqual(report['status'],'不通过');self.assertEqual(report['independent_statistics']['sent'],4)
        self.assertEqual(report['independent_statistics']['counts']['other_error'],1)
        self.assertEqual(report['independent_statistics']['expected_context_rejections'],1)

    def test_same_session_cannot_overlap_even_under_global_concurrency_cap(self):
        plan=[dict(ordinal=i,request_id='r'+str(i),session='s',scheduled_seconds=0) for i in range(2)]
        def event(i,kind,t):return dict(ordinal=i,source_request_id='r'+str(i),source_session='s',scheduled_seconds=0,kind=kind,monotonic=t,origin_monotonic=10,deadline_monotonic=20,transport_request_id='t'+str(i),wire_payload_sha256='a'*64)
        events=[event(0,'dispatch_intent',10),event(0,'http_attempt',10),event(1,'dispatch_intent',11),event(1,'http_attempt',11),event(0,'http_terminal',12),event(1,'http_terminal',13)]
        terminal=[dict(ordinal=i,source_request_id='r'+str(i),source_session='s',transport_request_id='t'+str(i),raw_file=str(i),raw_sha256='a'*64) for i in range(2)]
        raw={'0':dict(start_monotonic=10,end_monotonic=12),'1':dict(start_monotonic=11,end_monotonic=13)}
        with self.assertRaisesRegex(KSEOError,'同会话HTTP重叠'):audit.ledger(plan,events,terminal,[],dict(origin_monotonic=10,deadline_monotonic=20,observed_window_end_monotonic=20,drained_monotonic=20),dict(duration_seconds=10,concurrency=2),lambda record:raw[record['path']])

    def test_native_counter_mismatch_is_not_hidden_and_unrelated_nan_is_allowed(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);result=dict(metrics_before={},metrics_after={});urls={k:'http://synthetic' for k in ('native','frontend','v1')}
            for name in urls:
                for phase,mult in [('before',0),('after',1)]:
                    content=f'vllm:request_success_total {3*mult}\nvllm:request_prompt_tokens_sum {16*mult}\nvllm:request_generation_tokens_sum {6*mult}\nvllm:num_requests_running 0\nvllm:num_requests_waiting 0\nunrelated_ratio NaN\n'
                    p=run/(name+'_'+phase+'.prom');p.write_text(content);result['metrics_'+phase][name]=dict(status=200,sha256=file_digest(p))
            canonical=[dict(status='success',input_tokens=i,output_tokens=2) for i in (6,7,3)]+[dict(status='context_rejected')]
            self.assertTrue(audit.native_accounting(dict(metrics_urls=urls),run,result,canonical)['complete'])
            p=run/'native_after.prom';p.write_text(p.read_text().replace('tokens_sum 16','tokens_sum 999'));result['metrics_after']['native']['sha256']=file_digest(p)
            observed=audit.native_accounting(dict(metrics_urls=urls),run,result,canonical)
            self.assertFalse(observed['complete']);self.assertTrue(any('raw_usage_delta' in issue for issue in observed['issues']))

    def test_missing_resource_dimensions_are_not_fabricated_as_zero(self):
        with tempfile.TemporaryDirectory() as t:
            result=audit.resource_observation({},Path(t),{})
            self.assertEqual([result[k] for k in ('oom','process_restarts','hangs','leaks')],[None]*4)
            self.assertFalse(result['complete'])

if __name__=='__main__':unittest.main()
