import unittest
from kseo.serving_api import Admission,cache_usage,output_budget,messages_to_chat,full_message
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
    def test_context_clipped_before_reserve(self):
        self.assertEqual(output_budget(90,30,100),10)
        for n in (100,101):
            with self.assertRaises(ValueError):output_budget(n,1,100)
    def test_unknown_cache_is_not_zero_and_counts_are_mutually_exclusive(self):
        with self.assertRaises(ValueError):cache_usage(dict(prompt_tokens=10,completion_tokens=2))
        self.assertEqual(cache_usage(dict(prompt_tokens=10,completion_tokens=2,prompt_tokens_details=dict(cached_tokens=6))),dict(input_tokens=4,output_tokens=2,cache_creation_input_tokens=0,cache_read_input_tokens=6))
    def test_messages_preserves_reasoning_tools_and_finish(self):
        payload=dict(model='model',max_tokens=20,system='system',tools=[dict(name='lookup',input_schema={'type':'object'})],messages=[dict(role='assistant',content=[dict(type='thinking',thinking='reason'),dict(type='tool_use',id='tool1',name='lookup',input={'a':1})]),dict(role='user',content=[dict(type='tool_result',tool_use_id='tool1',content='answer')])])
        chat=messages_to_chat(payload); self.assertEqual(chat['messages'][1]['reasoning_content'],'reason');self.assertEqual(chat['messages'][2]['role'],'tool')
        result=full_message(dict(id='r',model='model',choices=[dict(message=dict(content=None,reasoning_content='reason',tool_calls=[dict(id='tool1',function=dict(name='lookup',arguments='{"a":1}'))]),finish_reason='tool_calls')],usage=dict(prompt_tokens=10,completion_tokens=2,prompt_tokens_details=dict(cached_tokens=0))))
        self.assertEqual(result['stop_reason'],'tool_use');self.assertEqual(result['content'][0]['type'],'thinking');self.assertEqual(result['content'][1]['input'],{'a':1})

if __name__=='__main__':unittest.main()
