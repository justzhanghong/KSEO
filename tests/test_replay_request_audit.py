"""手写SSE/HTTP错误原始fixture；没有模型推理信用。"""
import base64
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import unittest

from kseo import serving_replay_request_audit as audit


def fixture(budget=10):
    payload=dict(model='mock',max_tokens=budget,messages=[dict(role='user',content='hello')])
    row=dict(request_id='source-r1',input_tokens=10,payload=payload,source_profile=dict(session='session-a',replay_offset_seconds=0))
    dispatch=dict(monotonic=10,source_request_id='source-r1',source_session='session-a',transport_request_id='transport-r1',wire_payload_sha256=audit.value_sha({**payload,'stream':True}))
    native=dict(prompt_tokens=10,completion_tokens=3,prompt_tokens_details=dict(cached_tokens=2))
    events=[(10.1,dict(type='message_start')),(10.2,dict(type='content_block_start',index=0,content_block=dict(type='text',text=''))),
      (10.3,dict(type='content_block_delta',index=0,delta=dict(type='text_delta',text='hello'))),(11.7,dict(type='content_block_stop',index=0)),
      (11.9,dict(type='message_delta',delta=dict(stop_reason='end_turn'),usage=dict(input_tokens=8,output_tokens=3,cache_creation_input_tokens=0,cache_read_input_tokens=2),kseo_backend_usage=native,kseo_cache_profile='vllm_automatic_prefix_cache_v1')),(12,dict(type='message_stop'))]
    raw=dict(request_id='transport-r1',planned_output_tokens=budget,payload_sha256=audit.value_sha(payload),http_status=200,start_monotonic=10,end_monotonic=12,sse_lines=[dict(line='data: '+json.dumps(event),receive_monotonic=t) for t,event in events])
    return row,raw,dispatch


class RequestAuditTests(unittest.TestCase):
    def run_audit(self,row,raw,dispatch):return audit.audit_request(row,raw,dispatch,origin=10,deadline=20,context=32,cache_profile='vllm_automatic_prefix_cache_v1')
    def test_independent_sse_tokens_timing_ignore_collector_flags(self):
        row,raw,dispatch=fixture();raw.update(status='failed',input_tokens=999,output_tokens=999,output_events=[],first_output_monotonic=11.5)
        result=self.run_audit(row,raw,dispatch)
        self.assertEqual((result['status'],result['input_tokens'],result['output_tokens'],result['cache_read_tokens']),('success',10,3,2))
        self.assertAlmostEqual(result['ttft_seconds'],.3);self.assertAlmostEqual(result['tpot_ms'],850)

    def test_verified_final_usage_takes_precedence_over_offline_prompt_count(self):
        row, raw, dispatch = fixture()
        row['input_tokens'] = 18
        result = self.run_audit(row, raw, dispatch)
        self.assertEqual((result['status'], result['input_tokens'], result['output_tokens'], result['cache_read_tokens']),
                         ('success', 10, 3, 2))
        self.assertEqual(result['expected_input_tokens'], 18)
        self.assertFalse(result['native_prompt_matches_dataset'])

    def test_verified_final_prompt_still_has_to_fit_the_original_output_budget(self):
        row, raw, dispatch = fixture(budget=24)
        row['input_tokens'] = 8
        result = self.run_audit(row, raw, dispatch)
        self.assertEqual(result['status'], 'other_error')
        self.assertEqual(result['audit_issue'], 'native_usage_mismatch')

    def test_over_budget_success_cannot_be_laundered_as_shorter_success(self):
        row,raw,dispatch=fixture(30);result=self.run_audit(row,raw,dispatch)
        self.assertEqual(result['status'],'other_error');self.assertEqual(result['audit_issue'],'original_over_budget_request_not_rejected')

    def test_only_real_typed_context_error_for_actual_original_overflow_is_excluded(self):
        for budget,code,want in [(30,'context_length_exceeded','context_rejected'),(30,'invalid_thinking','other_error'),(10,'context_length_exceeded','other_error')]:
            row,raw,dispatch=fixture(budget);body=json.dumps(dict(type='error',error=dict(type='invalid_request_error',code=code,message='actual error'))).encode()
            raw.update(http_status=400,sse_lines=[],http_error_body_base64=base64.b64encode(body).decode(),http_error_body_sha256=hashlib.sha256(body).hexdigest(),http_error_content_type='application/json')
            result=self.run_audit(row,raw,dispatch);self.assertEqual(result['status'],want);self.assertIsNone(result['cache_read_tokens']);self.assertIn('not_backend_usage',result['input_token_count_basis'])
            raw['http_error_body_sha256']='0'*64;self.assertEqual(self.run_audit(row,raw,dispatch)['status'],'other_error')

    def test_protocol_order_cannot_be_inferred_from_pass_flag(self):
        for mutate in ('missing_start','missing_stop','after_stop','block_index','bad_usage','bad_time'):
            row,raw,dispatch=fixture();raw['status']='completed'
            if mutate=='missing_start':raw['sse_lines'].pop(0)
            elif mutate=='missing_stop':raw['sse_lines'].pop()
            elif mutate=='after_stop':raw['sse_lines'].append(dict(line='data: {"type":"ping"}',receive_monotonic=12))
            elif mutate=='block_index':raw['sse_lines'][2]['line']=json.dumps(dict())
            elif mutate=='bad_usage':
                event=json.loads(raw['sse_lines'][-2]['line'][5:]);event['usage']['cache_read_input_tokens']=0;raw['sse_lines'][-2]['line']='data: '+json.dumps(event)
            else:raw['sse_lines'][2]['receive_monotonic']=9
            try:result=self.run_audit(row,raw,dispatch)
            except (ValueError,KeyError):continue
            self.assertNotEqual(result['status'],'success',mutate)

    def test_transport_identity_budget_and_window_are_bound(self):
        for key,value in [('request_id','wrong'),('payload_sha256','0'*64),('planned_output_tokens',2),('start_monotonic',20)]:
            row,raw,dispatch=fixture();raw[key]=value
            with self.assertRaises(ValueError):self.run_audit(row,raw,dispatch)

    def test_recorded_timeout_classes_are_distinct_from_http_5xx_or_unrelated_failures(self):
        for error,reason,status,want in [('TimeoutError',None,None,'timeout'),('TimeoutError',None,200,'timeout'),('URLError','TimeoutError',None,'timeout'),('URLError','ConnectionRefusedError',None,'other_error'),('HTTPError',None,504,'http_5xx')]:
            row,raw,dispatch=fixture();raw.update(http_status=status,error_type=error,sse_lines=[])
            if reason:raw['transport_error_reason_type']=reason
            with self.subTest(error=error,reason=reason,status=status):self.assertEqual(self.run_audit(row,raw,dispatch)['status'],want)

    def test_late_completion_preserved_and_pd_phase_cache_is_checked(self):
        row,raw,dispatch=fixture();raw['end_monotonic']=22
        self.assertTrue(self.run_audit(row,raw,dispatch)['late_completion'])
        event=json.loads(raw['sse_lines'][-2]['line'][5:]);event['kseo_backend_usage']['kseo_pd_usage']=dict(prefill=dict(prompt_tokens=10,prompt_tokens_details=dict(cached_tokens=9)),decode={});raw['sse_lines'][-2]['line']='data: '+json.dumps(event)
        self.assertEqual(self.run_audit(row,raw,dispatch)['status'],'other_error')



class CreationProfileTests(unittest.TestCase):
    def test_actual_creation_and_pd_tail_are_not_counted_as_reads(self):
        row,raw,dispatch=fixture();event=json.loads(raw['sse_lines'][-2]['line'][5:])
        event['kseo_cache_profile']='vllm_prefix_creation_v1';event['kseo_backend_usage']['prompt_tokens_details']['created_cache_tokens']=3
        event['kseo_backend_usage']['kseo_pd_usage']=dict(prefill=dict(prompt_tokens=9,prompt_tokens_details=dict(cached_tokens=2,created_cache_tokens=2)),decode=dict(prompt_tokens_details=dict(created_cache_tokens=1)))
        event['usage'].update(input_tokens=5,cache_creation_input_tokens=3);raw['sse_lines'][-2]['line']='data: '+json.dumps(event)
        result=audit.audit_request(row,raw,dispatch,origin=10,deadline=20,context=32,cache_profile='vllm_prefix_creation_v1')
        self.assertEqual((result['status'],result['input_tokens'],result['cache_read_tokens']),('success',10,2))
        event['kseo_backend_usage']['kseo_pd_usage']['decode']['prompt_tokens_details']['created_cache_tokens']=2;raw['sse_lines'][-2]['line']='data: '+json.dumps(event)
        self.assertEqual(audit.audit_request(row,raw,dispatch,origin=10,deadline=20,context=32,cache_profile='vllm_prefix_creation_v1')['status'],'other_error')

if __name__=='__main__':unittest.main()
