"""Messages测速的CPU synthetic HTTP/SSE fixtures；不访问模型或GPU。"""
import copy
import gzip
import hashlib
import itertools
import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from kseo.serving_measure import measure,run_case
from kseo.serving_messages_measure import measure_messages
from kseo.serving_messages_evaluator import audit_messages_record
from kseo.serving_evaluator import audit_case,matches_report
from kseo.util import KSEOError


def events():
    native=dict(prompt_tokens=10,completion_tokens=256,total_tokens=266,
                prompt_tokens_details=dict(cached_tokens=3,created_cache_tokens=5))
    usage=dict(input_tokens=2,output_tokens=256,cache_creation_input_tokens=5,cache_read_input_tokens=3)
    return [dict(type='message_start',message=dict(type='message',role='assistant',model='fixture-model',content=[])),
            dict(type='content_block_start',index=0,content_block=dict(type='thinking',thinking='')),
            dict(type='content_block_delta',index=0,delta=dict(type='thinking_delta',thinking='plan')),
            dict(type='content_block_delta',index=0,delta=dict(type='thinking_delta',thinking='more')),
            dict(type='content_block_stop',index=0),
            dict(type='content_block_start',index=1,content_block=dict(type='text',text='')),
            dict(type='content_block_delta',index=1,delta=dict(type='text_delta',text='answer')),
            dict(type='content_block_stop',index=1),
            dict(type='message_delta',delta=dict(stop_reason='max_tokens'),usage=usage,
                 kseo_backend_usage=native,kseo_cache_profile='vllm_prefix_creation_v1'),
            dict(type='message_stop')]


def payload():
    return dict(request_id='synthetic-request',body_tokens=10,input_tokens=10,
                payload=dict(model='fixture-model',max_tokens=256,messages=[dict(role='user',content='synthetic input')]))


class Response:
    status=200
    def __init__(self,records):self.records=records
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def __iter__(self):
        return iter([('data: '+json.dumps(record)+'\n\n').encode() for record in self.records])


class MessagesMeasureTests(unittest.TestCase):
    def capture(self,records=None):
        clock=itertools.count(1,.1)
        with patch('kseo.serving_messages_measure.urllib.request.urlopen',return_value=Response(records or events())),patch('kseo.serving_messages_measure.time.perf_counter',side_effect=lambda:next(clock)):
            return measure_messages(payload(),'http://controlled.invalid/v1/messages')

    def test_thinking_and_text_are_generated_events_and_usage_is_not_event_count(self):
        row=self.capture()
        self.assertEqual(row['status'],'completed')
        self.assertEqual(row['output_content'],'planmoreanswer')
        self.assertEqual(len(row['output_events']),3)
        self.assertEqual(row['output_tokens'],256)
        self.assertEqual((row['input_tokens'],row['cache_read_tokens']),(10,3))
        self.assertEqual(audit_messages_record(row,'fixture-model'),[])
        expected=row['sse_lines'][2]['receive_monotonic']
        self.assertEqual(row['first_output_monotonic'],expected)

    def test_failed_http_body_read_is_retained_without_retry_or_false_completion(self):
        class BrokenBody(io.BytesIO):
            def read(self, *args):
                raise TimeoutError('CPU fixture')
        body = BrokenBody()
        error = urllib.error.HTTPError('http://controlled.invalid/v1/messages', 400, 'fixture',
                                      {'Content-Type': 'application/json'}, body)
        with patch('kseo.serving_messages_measure.urllib.request.urlopen', side_effect=error) as opened:
            row = measure_messages(payload(), 'http://controlled.invalid/v1/messages')
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(row['status'], 'failed')
        self.assertEqual(row['http_error_body_read_error'], 'TimeoutError')
        self.assertNotIn('http_error_body_base64', row)
        self.assertTrue(body.closed)

    def test_raw_timing_cannot_be_changed_to_first_visible_text(self):
        row=self.capture();row['first_output_monotonic']=row['output_events'][-1];row['output_events']=row['output_events'][-1:]
        self.assertIn('messages_actual_output_times',audit_messages_record(row,'fixture-model'))

    def test_fake_usage_partition_is_rejected_even_when_native_total_matches(self):
        bad=events();bad[-2]['usage']['input_tokens']=7;bad[-2]['usage']['cache_creation_input_tokens']=0
        row=self.capture(bad)
        self.assertIn('messages_backend_usage',audit_messages_record(row,'fixture-model'))

    def test_unknown_native_cache_usage_is_not_filled_with_zero(self):
        bad=events();del bad[-2]['kseo_backend_usage']['prompt_tokens_details']['cached_tokens']
        row=self.capture(bad)
        self.assertEqual(row['status'],'failed')
        self.assertIsNone(row['cache_read_tokens'])

    def test_missing_start_or_open_block_at_stop_is_independently_rejected(self):
        row=self.capture(events()[1:])
        self.assertIn('messages_missing_start',audit_messages_record(row,'fixture-model'))
        bad=events();bad.pop(7);row=self.capture(bad)
        self.assertIn('messages_finish_schema',audit_messages_record(row,'fixture-model'))

    def test_wrong_model_or_content_tampering_cannot_pass(self):
        row=self.capture();self.assertIn('messages_response_model',audit_messages_record(row,'wrong-model'))
        row['output_content']='invented';row['output_sha256']=hashlib.sha256(b'invented').hexdigest()
        self.assertIn('messages_output_integrity',audit_messages_record(row,'fixture-model'))

    def test_data_after_stop_or_missing_footer_fails_capture(self):
        bad=events();bad.append(dict(type='content_block_delta',index=0,delta=dict(type='thinking_delta',thinking='late')))
        row=self.capture(bad);self.assertEqual(row['status'],'failed')
        self.assertIn('messages_data_after_stop',audit_messages_record(row,'fixture-model'))
        bad=events();bad.pop(-2);row=self.capture(bad);self.assertEqual(row['status'],'failed')

    def test_messages_case_reuses_owned_base_and_existing_independent_statistics(self):
        with tempfile.TemporaryDirectory() as directory:
            directory=Path(directory);data=directory/'payload.jsonl.gz'
            with gzip.open(data,'wt') as stream:stream.write(json.dumps(payload())+'\n')
            case=dict(id='synthetic-case',protocol='kseo_messages_v1',requests=1,concurrency=1,
                      shared_prefix_ratio=.8,file=data.name,sha256=hashlib.sha256(data.read_bytes()).hexdigest())
            calls=[]
            def opened(request,**kwargs):
                calls.append((request.full_url,json.loads(request.data)))
                return Response(events())
            with patch('kseo.serving_messages_measure.urllib.request.urlopen',side_effect=opened):
                summary=run_case(case,directory,directory/'output','http://controlled.invalid/v1/completions')
            self.assertEqual(calls[0][0],'http://controlled.invalid/v1/messages')
            self.assertTrue(calls[0][1]['stream']);self.assertNotIn('stream_options',calls[0][1])
            independent=audit_case(directory/'output',case,dataset_root=directory,require_protocol=True)
            self.assertTrue(independent['passed'],independent['issues'])
            self.assertTrue(matches_report(independent,summary))
            path=directory/'output/requests.jsonl';row=json.loads(path.read_text());row['message_usage']['cache_read_input_tokens']=0;path.write_text(json.dumps(row)+'\n')
            self.assertFalse(audit_case(directory/'output',case,dataset_root=directory,require_protocol=True)['passed'])

    def test_unknown_protocol_is_rejected_before_new_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)/'never-created'
            with self.assertRaisesRegex(KSEOError,'未知速度测试协议'):
                run_case(dict(protocol='unknown'),Path(directory),output,'http://controlled.invalid/v1/completions')
            self.assertFalse(output.exists())


if __name__=='__main__':unittest.main()
