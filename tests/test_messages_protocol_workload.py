"""协议配对负载的CPU反例；字符Tokenizer仅为synthetic fixture。"""
import importlib.util
from pathlib import Path
import unittest

path=Path(__file__).resolve().parents[1] / 'examples/adapters/serving_prepare_messages_data.py'
spec=importlib.util.spec_from_file_location('protocol_workload',path)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def render(payload):
    text='<S>'+payload['system']+'<U>'+payload['messages'][0]['content']+'<A>'
    return [ord(c) for c in text.replace(' x','x')]


def piece(offset,length):
    text='ABCD'*((offset+length)//4+1)
    return text[offset:offset+length]


class ProtocolWorkloadTests(unittest.TestCase):
    def test_counterparts_have_exactly_equal_official_template_input(self):
        for ratio in [0,.8,.95]:
            pairs=list(module.build_case('case-'+str(ratio),8192,ratio,8,render,piece))
            prompts=[]
            for row,_ in pairs:
                self.assertEqual(row['payloads']['completions']['prompt'],render(row['payloads']['messages']))
                self.assertEqual(len(row['payloads']['completions']['prompt']),8192)
                self.assertEqual(row['prompt_tokens_sha256'],module.digest(render(row['payloads']['messages'])))
                prompts.append(row['payloads']['completions']['prompt'])
            self.assertEqual(len({module.digest(p) for p in prompts}),8)
            actual=min(module.common_prefix(prompts[0],p) for p in prompts[1:])
            self.assertEqual(actual,pairs[-1][1])
            if ratio:self.assertEqual(actual,int(8192*ratio))
            else:self.assertLess(actual,16)

    def test_no_silent_context_truncation_when_target_cannot_be_reached(self):
        with self.assertRaisesRegex(ValueError,'超过目标'):
            module.exact_padding(lambda count:'unavoidable too long'+count*'x',len,2)
        with self.assertRaisesRegex(ValueError,'不能精确'):
            module.exact_padding(lambda count:count,lambda value:0,10)

    def test_frozen_case_seed_and_payload_are_reproducible(self):
        arguments=('fixed',8192,.8,8,render,piece)
        first=list(module.build_case(*arguments));second=list(module.build_case(*arguments))
        self.assertEqual(first,second)
        other=list(module.build_case('different-case',8192,.8,8,render,piece))
        self.assertNotEqual(first[0][0]['prompt_tokens_sha256'],other[0][0]['prompt_tokens_sha256'])


if __name__=='__main__':unittest.main()
