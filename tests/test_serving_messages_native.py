"""真实Claude请求形状与图像无损转换的CPU合同检查，非模型实测。"""
import base64
import copy
import unittest

from kseo.serving_api import messages_to_chat


PROFILE = 'qwen3_5_native_v1'
IMAGE = dict(type='image', source=dict(type='base64', media_type='image/png', data=base64.b64encode(b'protocol-fixture-image-bytes').decode()))


class NativeMessagesTest(unittest.TestCase):
    def convert(self, content, **kwargs):
        return messages_to_chat(dict(model='model', messages=[dict(role='user', content=content)], **kwargs), PROFILE)

    def test_actual_claude_adaptive_request_shape_and_keep_all(self):
        payload=dict(model='model',max_tokens=32000,stream=True,system=[dict(type='text',text='system',cache_control=dict(type='ephemeral'))],
            messages=[dict(role='user',content='2+3'),dict(role='system',content=[dict(type='text',text='date')])],
            thinking=dict(type='adaptive'),output_config=dict(effort='high'),context_management=dict(edits=[dict(type='clear_thinking_20251015',keep='all')]))
        result=messages_to_chat(payload,PROFILE)
        self.assertEqual(result['chat_template_kwargs'],dict(enable_thinking=True))
        self.assertEqual(result['reasoning_effort'],'high')
        self.assertEqual([m['role'] for m in result['messages']],['system','user'])
        self.assertEqual(result['messages'][0]['content'],'system\ndate')
        self.assertEqual(result['max_tokens'],32000)

    def test_text_image_order_and_exact_image_bytes_preserved(self):
        before=[dict(type='text',text='before'),copy.deepcopy(IMAGE),dict(type='text',text='after')]
        result=self.convert(before)['messages'][0]['content']
        self.assertEqual([b['type'] for b in result],['text','image_url','text'])
        self.assertEqual(result[1]['image_url']['url'],'data:image/png;base64,'+IMAGE['source']['data'])
        self.assertEqual(before[1],IMAGE)

    def test_read_tool_image_result_and_followup_text_are_not_dropped(self):
        blocks=[dict(type='tool_result',tool_use_id='read-1',content=[dict(type='text',text='image follows'),IMAGE]),dict(type='text',text='describe it')]
        result=self.convert(blocks)['messages']
        self.assertEqual([m['role'] for m in result],['tool','user'])
        self.assertEqual(result[0]['tool_call_id'],'read-1')
        self.assertEqual(result[0]['content'][1]['type'],'image_url')
        self.assertEqual(result[1]['content'],'describe it')

    def test_assistant_thinking_uses_native_vllm_interleaved_reasoning_field(self):
        payload=dict(model='model',messages=[dict(role='assistant',content=[dict(type='thinking',thinking='kept'),dict(type='tool_use',id='read-1',name='Read',input={'path':'image.png'})])])
        result=messages_to_chat(payload,PROFILE)['messages'][0]
        self.assertEqual(result['reasoning'],'kept')
        self.assertEqual(result['tool_calls'][0]['function']['name'],'Read')

    def test_thinking_budget_and_disabled_use_native_controls(self):
        result=self.convert('text',thinking=dict(type='enabled',budget_tokens=1000))
        self.assertEqual(result['thinking_token_budget'],1000)
        self.assertTrue(result['chat_template_kwargs']['enable_thinking'])
        self.assertFalse(self.convert('text',thinking=dict(type='disabled'))['chat_template_kwargs']['enable_thinking'])
        with self.assertRaises(ValueError):self.convert('text',thinking=dict(type='disabled',budget_tokens=5))
        with self.assertRaises(ValueError):self.convert('text',thinking=dict(type='adaptive'),chat_template_kwargs=dict(enable_thinking=False))

    def test_bad_image_cannot_silently_become_text_only(self):
        for source in [dict(type='base64',media_type='image/png',data='bad%%'),dict(type='url',url='file:///image.png'),dict(type='file',file_id='x')]:
            with self.assertRaises(ValueError):self.convert([dict(type='image',source=source)])

    def test_context_editing_not_implemented_cannot_be_silently_ignored(self):
        with self.assertRaises(ValueError):self.convert('text',context_management=dict(edits=[dict(type='clear_tool_uses_20250919')]))
        with self.assertRaises(ValueError):self.convert('text',output_config=dict(format={'type':'json'}))

    def test_legacy_profile_stays_explicit(self):
        payload=dict(model='model',messages=[dict(role='user',content='text')],thinking=dict(type='adaptive'))
        with self.assertRaises(ValueError):messages_to_chat(payload)
        with self.assertRaises(ValueError):messages_to_chat(payload,'unknown')


if __name__=='__main__':unittest.main()
