"""后端真实强制工具调用形态的协议回归；CPU响应不是模型测量。"""
import json
import unittest
from kseo.serving_api import Handler, full_message


class MessagesStopTest(unittest.TestCase):
    def full(self, reason, tools):
        return full_message(dict(id='r', model='model', choices=[dict(message=dict(content=None, tool_calls=tools), finish_reason=reason)], usage=dict(prompt_tokens=10, completion_tokens=2, prompt_tokens_details=dict(cached_tokens=0))))

    def test_full_actual_tool_call_natural_stop(self):
        tools = [dict(id='t1', function=dict(name='report_color', arguments='{"color":"blue"}'))]
        result = self.full('stop', tools)
        self.assertEqual(result['stop_reason'], 'tool_use')
        self.assertEqual(result['content'][0]['input'], {'color': 'blue'})
        self.assertEqual(self.full('length', tools)['stop_reason'], 'max_tokens')
        self.assertEqual(self.full('stop', [])['stop_reason'], 'end_turn')

    def test_stream_actual_tool_call_natural_stop_and_truncation(self):
        for reason, expected in [('stop', 'tool_use'), ('tool_calls', 'tool_use'), ('length', 'max_tokens')]:
            with self.subTest(reason=reason):
                rows = [dict(id='r', model='model', choices=[dict(delta=dict(tool_calls=[dict(index=0, id='t1', function=dict(name='report_color', arguments='{"color":'))]), finish_reason=None)]),
                        dict(id='r', model='model', choices=[dict(delta=dict(tool_calls=[dict(index=0, function=dict(arguments='"blue"}'))]), finish_reason=reason)]),
                        dict(id='r', model='model', choices=[], usage=dict(prompt_tokens=10, completion_tokens=2, prompt_tokens_details=dict(cached_tokens=0)))]
                events = []
                capture = type('Capture', (), {'server': type('Server', (), {'config': {'cache_usage_profile': 'vllm_automatic_prefix_cache_v1'}})(), 'event': lambda self, kind, value: events.append((kind, value))})()
                raw = [('data: ' + json.dumps(row) + '\n\n').encode() for row in rows] + [b'data: [DONE]\n\n']
                Handler.convert_stream(capture, raw)
                delta = next(value for kind, value in events if kind == 'message_delta')
                self.assertEqual(delta['delta']['stop_reason'], expected)
                arguments = ''.join(value['delta']['partial_json'] for kind, value in events if kind == 'content_block_delta')
                self.assertEqual(json.loads(arguments), {'color': 'blue'})
                self.assertEqual(events[-1][0], 'message_stop')


if __name__ == '__main__':
    unittest.main()
