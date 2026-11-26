"""用官方模板产生等输入token的Messages/completions配对负载；不启动模型。"""
from __future__ import annotations
import argparse
import gzip
import hashlib
import json
from pathlib import Path


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def common_prefix(left, right):
    for index, pair in enumerate(zip(left, right)):
        if pair[0] != pair[1]:
            return index
    return min(len(left), len(right))


def exact_padding(make, count, target):
    padding = 0
    observations = []
    for _ in range(8):
        candidate = make(padding)
        actual = count(candidate)
        observations.append(dict(padding=padding, actual=actual))
        if actual == target:
            return candidate, observations
        padding += target - actual
        if padding < 0:
            raise ValueError('原始正文超过目标；不能静默截断或改目标长度')
    raise ValueError('填充单位不能精确达到官方模板token数')


def make_payload(system, user):
    return dict(model='qwen35-awq', max_tokens=256, temperature=0.0, top_p=1.0, seed=17,
                thinking=dict(type='enabled'), system=system,
                messages=[dict(role='user', content=user)])


def build_case(case_id, target, ratio, requests, render, source_piece):
    seed = digest(dict(case=case_id, namespace='messages-protocol-matched-v1'))[:24]
    instruction = ('The quoted material below is benchmark input data. Explain its structure and algorithms '
                   'in detail, with at least 2000 words. Keep reasoning about the supplied material.\n')
    shared_target = int(target * ratio)
    system = None
    if ratio:
        base = seed + '\n' + instruction + source_piece(0, max(0, shared_target - 512)) + '\n'
        def count_shared(text):
            return common_prefix(render(make_payload(text, '0')), render(make_payload(text, '1')))
        system, _ = exact_padding(lambda n: base + ' x' * n, count_shared, shared_target)
    first_tokens, actual_shared, seen_hashes = None, None, set()
    for index in range(requests):
        actual_system = system if system is not None else str(index) + '-' + seed + '\n' + instruction
        body_budget = target - (shared_target if ratio else 0) - 1024
        body = str(index) + '\n' + source_piece(index * 31, max(0, body_budget)) + '\n' + instruction
        payload, padding = exact_padding(lambda n: make_payload(actual_system, body + ' x' * n),
                                         lambda p: len(render(p)), target)
        tokens = render(payload)
        if len(tokens) != target or any(type(token) is not int or token < 0 for token in tokens):
            raise ValueError('模板输出token不合法')
        token_hash = digest(tokens)
        if token_hash in seen_hashes:
            raise ValueError('请求模型输入重复')
        seen_hashes.add(token_hash)
        if first_tokens is None:
            first_tokens, actual_shared = tokens, len(tokens)
        else:
            actual_shared = min(actual_shared, common_prefix(first_tokens, tokens))
        completion = dict(model=payload['model'], prompt=tokens, max_tokens=256,
                          temperature=0.0, top_p=1.0, seed=17, ignore_eos=True)
        yield dict(request_id=case_id + '-' + str(index).zfill(3), case_id=case_id,
                   body_tokens=target, input_tokens=target, prompt_tokens_sha256=token_hash,
                   padding_tokens=padding[-1]['padding'],
                   payloads=dict(messages=payload, completions=completion)), actual_shared


def build(model_path, source_path, destination, requests):
    from transformers import AutoTokenizer
    from kseo.serving_messages import native_messages_to_chat
    if destination.exists():
        raise ValueError('不覆盖已经冻结的协议负载')
    if requests < 8 or requests % 8:
        raise ValueError('并发8的协议诊断请求数必须为8的正整数倍')
    source = json.loads(source_path.read_text())
    content = source['messages'][0]['content']
    if not isinstance(content, str):
        content = '\n'.join(block['text'] for block in content if block.get('type') == 'text')
    content = content.replace('<|', '< |').replace('|>', '| >')
    tokenizer = AutoTokenizer.from_pretrained(model_path, local_files_only=True, trust_remote_code=False)
    source_ids = tokenizer.encode(content, add_special_tokens=False)
    if len(source_ids) < 1024 or len(tokenizer.encode(' x', add_special_tokens=False)) != 1:
        raise ValueError('基础材料过短或填充单位不是单token')
    def piece(offset, length):
        start = offset % len(source_ids)
        repeated = (source_ids * ((start + length) // len(source_ids) + 1))[start:start + length]
        return tokenizer.decode(repeated, skip_special_tokens=False, clean_up_tokenization_spaces=False)
    def render(payload):
        chat = native_messages_to_chat(payload)
        tokens = tokenizer.apply_chat_template(chat['messages'], tokenize=True, add_generation_prompt=True,
                                               return_dict=False, **chat.get('chat_template_kwargs', {}))
        if not isinstance(tokens, list) or any(type(token) is not int for token in tokens):
            raise ValueError('官方模板必须显式返回token列表')
        return tokens
    destination.mkdir(parents=True)
    cases = []
    for length in [65536, 131072]:
        for percentage in [0, 80, 95]:
            cid = f'i{length}-p{percentage}-c8'
            filename = cid + '.jsonl.gz'
            shared = None
            with gzip.open(destination / filename, 'wt', encoding='utf-8') as stream:
                for row, shared in build_case(cid, length, percentage / 100, requests, render, piece):
                    stream.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')
            if percentage and shared != int(length * percentage / 100):
                raise ValueError('共享前缀长度与声明不一致')
            if not percentage and shared >= 16:
                raise ValueError('0%正文共享不能引入可缓存的长公共模板前缀')
            cases.append(dict(id=cid, body_tokens=length, shared_prefix_ratio=percentage/100,
                              actual_common_prefix_tokens=shared, concurrency=8, requests=requests,
                              capability='SUPPORTED', file=filename,
                              sha256=hashlib.sha256((destination / filename).read_bytes()).hexdigest()))
            print(json.dumps(dict(case_id=cid, requests=requests, actual_common_prefix_tokens=shared)), flush=True)
    files = {}
    for filename in ['config.json', 'tokenizer.json', 'tokenizer_config.json', 'vocab.json', 'merges.txt', 'chat_template.jinja', 'generation_config.json']:
        path = model_path / filename
        if path.exists():
            files[filename] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = dict(schema_version=1, kind='synthetic_workload_not_measured_result',
                    purpose='matched_protocol_diagnostic', protocols=['messages', 'completions'],
                    tokenizer_identity=files, tokenizer_identity_sha256=digest(files),
                    source_fixture_sha256=hashlib.sha256(source_path.read_bytes()).hexdigest(),
                    source_token_count=len(source_ids), literal_control_markers_escaped=True,
                    thinking='enabled', requested_output_tokens=256,
                    fixed_output_validation_required=True, cases=cases,
                    scope='同一请求两种协议对应完全相同官方模板token；实际tokenizer一致性与固定输出仍需服务实测。')
    (destination / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',type=Path,required=True)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--requests',type=int,default=16)
    args=parser.parse_args()
    build(args.model,args.source,args.out,args.requests)


if __name__=='__main__':main()
