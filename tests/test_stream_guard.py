from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'admission'))
from stream_guard import EventFrames, StreamGuard, event, payload


def msg(kind, **fields):
    return event({'type': kind, **fields}, kind)


def delta(text, kind='text', index=0, usage=None):
    return msg('content_block_delta', index=index, delta={'type': kind + '_delta', kind: text}, usage=usage)


def chat(field, value, index=0, finish=None):
    return event({'id': 'test-chat', 'object': 'chat.completion.chunk', 'choices': [
        {'index': index, 'delta': {field: value}, 'finish_reason': finish}]})


class StreamGuardTests(unittest.TestCase):
    def test_frames_recover_literal_bytes_across_every_chunk_boundary(self):
        first = b':ping\r\n\r\n'
        second = 'data: {"text":"！！"}\n\n'.encode()
        third = b'event: message_stop\rdata: {}\r\r'
        data = first + second + third + b'tail'
        for stride in range(1, len(data) + 1):
            framing = EventFrames()
            events = [item for i in range(0, len(data), stride) for item in framing.feed(data[i:i+stride])]
            self.assertEqual(events, [first, second, third], stride)
            self.assertEqual(framing.flush(), b'tail', stride)

    def test_below_threshold_and_separated_runs_pass_unchanged(self):
        guard = StreamGuard('/v1/messages', 'abort')
        frames = [delta('!' * 31), delta('x' + '！' * 31), delta(' '), delta('all finished'), msg('message_stop')]
        self.assertEqual([output for frame in frames for output in guard.feed(frame)], frames)
        self.assertIsNone(guard.hit)
        self.assertTrue(guard.native_end)

    def test_text_and_thinking_hits_finish_messages_as_resumable_truncation(self):
        for kind in ('text', 'thinking'):
            with self.subTest(kind=kind):
                guard = StreamGuard('/v1/messages', 'abort')
                start = msg('content_block_start', index=0, content_block={'type': kind, kind: ''})
                self.assertEqual(list(guard.feed(start)), [start])
                self.assertEqual(len(list(guard.feed(delta('!' * 31, kind)))), 1)
                hit = delta('！', kind, usage={'input_tokens': 54, 'output_tokens': 8})
                self.assertEqual(list(guard.feed(hit)), [])
                self.assertEqual(guard.hit, kind)
                terminal = [payload(part) for part in guard.finish()]
                self.assertEqual([part['type'] for part in terminal],
                                 ['content_block_stop', 'message_delta', 'message_stop'])
                self.assertEqual(terminal[1]['delta']['stop_reason'], 'max_tokens')
                self.assertEqual(terminal[1]['usage'], {'input_tokens': 54, 'output_tokens': 8})

    def test_chat_does_not_sum_across_fields_or_choices(self):
        guard = StreamGuard('/v1/chat/completions', 'abort')
        frames = [chat('content', '!' * 23), chat('reasoning_content', '!' * 17),
                  chat('content', '!' * 20, index=1)]
        self.assertEqual([output for frame in frames for output in guard.feed(frame)], frames)
        self.assertEqual(list(guard.feed(chat('reasoning_content', '!' * 15))), [])
        self.assertEqual(guard.hit, 'thinking')
        normal = list(guard.finish())
        self.assertEqual([c['finish_reason'] for c in payload(normal[0])['choices']], ['stop', 'stop'])
        self.assertEqual(normal[-1], b'data: [DONE]\n\n')

    def test_partial_tool_is_withheld_and_complete_tool_is_preserved(self):
        guard = StreamGuard('/v1/messages', 'abort')
        first = msg('content_block_start', index=0, content_block={'type': 'tool_use', 'name': 'record'})
        arguments = delta('{"text":"ok!"}', 'partial_json')
        complete = msg('content_block_stop', index=0)
        self.assertEqual(list(guard.feed(first)), [])
        self.assertEqual(list(guard.feed(arguments)), [])
        self.assertEqual(list(guard.feed(complete)), [first, arguments, complete])
        second = msg('content_block_start', index=1, content_block={'type': 'tool_use', 'name': 'record'})
        self.assertEqual(list(guard.feed(second)), [])
        self.assertEqual(list(guard.feed(delta('{"text":"' + '!' * 30 + r'\u00', 'partial_json', index=1))), [])
        self.assertIsNone(guard.hit)
        self.assertEqual(list(guard.feed(delta(r'21\u0021', 'partial_json', index=1))), [])
        self.assertEqual(guard.hit, 'tool')
        ending = [payload(part) for part in guard.finish()]
        self.assertEqual([part['type'] for part in ending], ['message_delta', 'message_stop'])
        self.assertEqual(ending[0]['delta']['stop_reason'], 'tool_use')

    def test_escaped_literal_is_not_a_run_of_exclamations(self):
        guard = StreamGuard('/v1/messages', 'abort')
        frame = delta('{"text":"' + r'\\u0021' * 32 + '"}', 'partial_json')
        self.assertEqual(list(guard.feed(frame)), [frame])
        self.assertIsNone(guard.hit)

    def test_guarded_chat_tool_has_length_termination_and_hides_arguments(self):
        guard = StreamGuard('/v1/chat/completions', 'abort')
        self.assertEqual(list(guard.feed(chat('tool_calls', [{'index': 0, 'function': {'name': 'record'}}]))), [])
        frame = chat('tool_calls', [{'index': 0, 'function': {'arguments': '{"s":"' + '!' * 32}}])
        self.assertEqual(list(guard.feed(frame)), [])
        terminal = list(guard.finish())
        self.assertEqual(payload(terminal[0])['choices'][0]['finish_reason'], 'length')
        self.assertEqual(terminal[-1], b'data: [DONE]\n\n')

    def test_observe_mode_passes_even_a_hit(self):
        guard = StreamGuard('/v1/chat/completions', 'observe')
        original = [chat('content', '!' * 65), chat('content', 'done', finish='stop'), b'data: [DONE]\n\n']
        self.assertEqual([output for frame in original for output in guard.feed(frame)], original)
        self.assertEqual(guard.hit, 'text')
        self.assertTrue(guard.native_end)
