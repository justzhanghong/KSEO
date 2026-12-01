"""逐小时业务验收与真实错误体的CPU合成回归，不发送模型请求。"""
import base64
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from kseo import serving_business as b
from kseo.util import KSEOError,digest,file_digest
import test_serving_business as fixture


class ReplayHourlyTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixture.BusinessAcceptanceTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.root=self.fixture.root;self.contract=self.fixture.contract
        self.contract['replay'].pop('completion_policy',None)

    def error(self,body=None):
        if body is None:body=dict(type='error',error=dict(type='invalid_request_error',code='context_length_exceeded',message='original requested budget exceeds native context'))
        raw=json.dumps(body).encode()
        return dict(id='reject',status='context_rejected',start_seconds=0,end_seconds=.1,http_status=400,
            input_tokens=262144,output_budget=768,tokenizer_verified=True,http_error_body_base64=base64.b64encode(raw).decode(),
            http_error_body_sha256=hashlib.sha256(raw).hexdigest(),http_error_content_type='application/json; charset=utf-8')

    def test_only_typed_sha_bound_real_error_body_can_be_excluded(self):
        valid=self.error();self.assertTrue(b.context_error_body_verified(valid))
        cases=[{},dict(type='error',error=dict(type='invalid_request_error',message='invalid thinking')),
               dict(type='error',error=dict(type='api_error',code='context_length_exceeded',message='overload'))]
        records=[self.error(v) for v in cases]
        for change in [dict(http_status=404),dict(http_error_body_sha256='0'*64),dict(http_error_body_base64='bad'),dict(http_error_content_type='text/html')]:records.append({**valid,**change})
        for record in records:
            with self.subTest(record=record):
                self.assertFalse(b.context_error_body_verified(record))
                with self.assertRaises(KSEOError):b.requests_summary(self.fixture.raw([record]),self.contract)

    def test_hourly_denominator_is_frozen_and_unknown_eligible_hour_cannot_pass(self):
        success=self.fixture.row();reject=self.error();reject.update(start_seconds=3600,end_seconds=3600.1)
        summary=b.requests_summary(self.fixture.raw([success,reject]),self.contract)
        self.assertEqual(summary['success_rate'],1)
        self.assertEqual(summary['hourly_requests'][1]['eligible'],0)
        self.assertIsNone(summary['worst_hour_success_rate']);self.assertFalse(summary['hourly_success_threshold_passed'])
        summary=b.requests_summary(self.fixture.raw([success,self.error()]),self.contract)
        self.assertEqual(summary['hourly_requests'][0]['success_rate'],1)
        all_sent=copy.deepcopy(self.contract);all_sent['rate_denominator']='all_sent'
        self.assertEqual(b.requests_summary(self.fixture.raw([success,self.error()]),all_sent)['worst_hour_success_rate'],.5)

    def replay_receipt(self,rows,**extra):
        rows=[dict(row,identity=self.fixture.identity) for row in rows];raw=self.fixture.raw(rows);record=dict(path=raw.name,sha256=file_digest(raw))
        receipt=dict(role='evaluator',kind='measured',identity=self.fixture.identity,status='通过',evidence=[record],requests=record,
            load_window_seconds=10800,concurrency_target_verified=True,monitoring_covered=True,source_manifest_verified=True,
            all_trace_requests_accounted=True,oom=0,process_restarts=0,hangs=0,leaks=0)
        receipt.update(extra)
        path=self.root/'receipt.json';path.write_text(json.dumps(receipt));bundle=self.fixture.bundle();bundle['areas']['replay']=dict(path=path.name,sha256=file_digest(path))
        return b.audit_bundle(self.contract,bundle,self.root,expected_identity=self.fixture.identity)['areas']['replay']

    def success_rows(self,n=998):
        rows=[]
        width=self.contract['replay']['concurrency']
        for i in range(n):
            row=self.fixture.row();row.update(id=str(i),start_seconds=i//width*10,end_seconds=i//width*10+8);rows.append(row)
        row=self.fixture.row();row.update(id='last-hour',start_seconds=7200,end_seconds=7208);rows.append(row)
        return rows

    def test_passing_overall_rate_cannot_hide_one_failed_hour(self):
        rows=self.success_rows();rows.append(dict(id='timeout',status='timeout',start_seconds=3600,end_seconds=3601))
        result=self.replay_receipt(rows)
        self.assertEqual(result['independent_statistics']['success_rate'],.999)
        self.assertEqual(result['independent_statistics']['peak_inflight'],self.contract['replay']['concurrency'])
        self.assertEqual(result['independent_statistics']['worst_hour_success_rate'],0)
        self.assertEqual(result['verdict'],'不通过')

    def test_three_observed_passing_hours_are_required(self):
        rows=self.success_rows();middle=self.fixture.row();middle.update(id='middle',start_seconds=3600,end_seconds=3608);rows.append(middle)
        self.assertEqual(self.replay_receipt(rows)['verdict'],'通过')
        self.assertEqual(self.replay_receipt([r for r in rows if r['id']!='middle'])['verdict'],'不通过')

    def test_day0_both_healthy_end_conditions_pass_despite_lower_actual_peak(self):
        self.contract['replay']['completion_policy']=b.REPLAY_EITHER_COMPLETION
        row=self.fixture.row()
        cases=[('all_requests_completed',1,90),('deadline_reached',46848,10800)]
        for reason,planned,window in cases:
            with self.subTest(reason=reason):
                schedule=dict(planned=planned,attempted=1,unsent=planned-1,
                    load_window_seconds=window,completion_reason=reason,peak_inflight=1)
                extra=dict(load_window_seconds=window,schedule=schedule,native_accounting={'complete':True},
                    data_binding={'requests':planned})
                self.assertEqual(self.replay_receipt([row],**extra)['verdict'],'通过')
                self.assertEqual(self.replay_receipt([row],**extra,oom=1)['verdict'],'不通过')
                self.assertEqual(self.replay_receipt([row],**{**extra,'native_accounting':{}})['verdict'],'证据不足')
                schedule['attempted']=2
                self.assertEqual(self.replay_receipt([row],**extra)['verdict'],'证据不足')

if __name__=='__main__':unittest.main()
