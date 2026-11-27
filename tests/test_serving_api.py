import unittest
from kseo.serving_api import Admission,Service,cache_usage,output_budget,messages_to_chat,full_message,CREATION_PROFILE
from kseo.serving_acceptance import audit_backend_usage
from kseo.util import KSEOError

class ServingAPITest(unittest.TestCase):
    def test_admission_releases_once_on_error_and_rejects_both_limits(self):
        a=Admission(2,10)
        with self.assertRaises(RuntimeError):
            with a.reserve('a',6):
                with self.assertRaises(KSEOError):
                    with a.reserve('b',5):pass
                with a.reserve('c',4):
                    with self.assertRaises(KSEOError):
                        with a.reserve('d',0):pass
                raise RuntimeError()
        self.assertEqual(a.snapshot(),dict(active_requests=0,reserved_tokens=0,acquired_total=2,released_total=2,rejected_total=2))
    def test_unknown_creation_profile_and_nonzero_creation_are_rejected(self):
        with self.assertRaises(ValueError):Service({})
        for creation in (1,None):
            with self.assertRaises(ValueError):cache_usage(dict(prompt_tokens=10,completion_tokens=2,cache_creation_input_tokens=creation,prompt_tokens_details=dict(cached_tokens=0)))
        for creation in (1,True,'0'):
            with self.assertRaises(ValueError):cache_usage(dict(prompt_tokens=10,completion_tokens=2,prompt_tokens_details=dict(cached_tokens=0,created_cache_tokens=creation)))
        for creation in (0,None):
            self.assertEqual(cache_usage(dict(prompt_tokens=10,completion_tokens=2,prompt_tokens_details=dict(cached_tokens=0,created_cache_tokens=creation)))['cache_creation_input_tokens'],0)

    def test_requested_budget_is_preserved_or_rejected_before_reserve(self):
        self.assertEqual(output_budget(90,10,100),10)
        self.assertEqual(output_budget(90,9,100),9)
        for n, budget in [(90,30), (99,2), (100,1), (101,1)]:
            with self.assertRaises(ValueError):output_budget(n,budget,100)
    def test_native_creation_is_partitioned_and_independently_audited(self):
        native=dict(prompt_tokens=100,completion_tokens=5,prompt_tokens_details=dict(cached_tokens=20,created_cache_tokens=60))
        expected=dict(input_tokens=20,output_tokens=5,cache_creation_input_tokens=60,cache_read_input_tokens=20)
        self.assertEqual(cache_usage(native,CREATION_PROFILE),expected)
        answer=dict(usage=expected,kseo_backend_usage=native,kseo_cache_profile=CREATION_PROFILE)
        self.assertTrue(audit_backend_usage(answer,CREATION_PROFILE,True))
        forged={**answer,'usage':dict(input_tokens=80,output_tokens=5,cache_creation_input_tokens=0,cache_read_input_tokens=20)}
        self.assertFalse(audit_backend_usage(forged,CREATION_PROFILE,True))
        for value in (None,81):
            bad={**native,'prompt_tokens_details':dict(cached_tokens=20,created_cache_tokens=value)}
            with self.assertRaises(ValueError):cache_usage(bad,CREATION_PROFILE)
        self.assertFalse(audit_backend_usage(dict(usage=expected),CREATION_PROFILE,True))
    def test_unknown_cache_is_not_zero_and_counts_are_mutually_exclusive(self):
        with self.assertRaises(ValueError):cache_usage(dict(prompt_tokens=10,completion_tokens=2))
        self.assertEqual(cache_usage(dict(prompt_tokens=10,completion_tokens=2,prompt_tokens_details=dict(cached_tokens=6))),dict(input_tokens=4,output_tokens=2,cache_creation_input_tokens=0,cache_read_input_tokens=6))
    def test_messages_preserves_reasoning_tools_and_finish(self):
        payload=dict(model='model',max_tokens=20,system='system',tools=[dict(name='lookup',input_schema={'type':'object'})],messages=[dict(role='assistant',content=[dict(type='thinking',thinking='reason'),dict(type='tool_use',id='tool1',name='lookup',input={'a':1})]),dict(role='user',content=[dict(type='tool_result',tool_use_id='tool1',content='answer')])])
        chat=messages_to_chat(payload); self.assertEqual(chat['messages'][1]['reasoning_content'],'reason');self.assertEqual(chat['messages'][2]['role'],'tool')
        result=full_message(dict(id='r',model='model',choices=[dict(message=dict(content=None,reasoning_content='reason',tool_calls=[dict(id='tool1',function=dict(name='lookup',arguments='{"a":1}'))]),finish_reason='tool_calls')],usage=dict(prompt_tokens=10,completion_tokens=2,prompt_tokens_details=dict(cached_tokens=0))))
        self.assertEqual(result['stop_reason'],'tool_use');self.assertEqual(result['content'][0]['type'],'thinking');self.assertEqual(result['content'][1]['input'],{'a':1})

if __name__=='__main__':unittest.main()
