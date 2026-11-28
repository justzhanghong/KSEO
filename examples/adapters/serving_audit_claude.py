"""独立读取真实CLI、原始HTTP/SSE与固定题面核验；不采信捕获器的正确性声明。"""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import sys

# User-switching launchers may clear PYTHONPATH. Bind helpers to this exact
# frozen export rather than a different installed KSEO package.
sys.dont_write_bytecode = True
_source_root = Path(__file__).resolve().parents[2]
if (_source_root/'src/kseo/__init__.py').is_file():
    sys.path.insert(0,str(_source_root/'src'))
import re


def read(path):
    return json.loads(path.read_text())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inspect(directory, contract):
    invocation = read(directory / 'invocation.json')
    execution = read(directory / 'execution.json')
    rows = [json.loads(line) for line in (directory / 'stdout.jsonl').read_text().splitlines() if line.strip()]
    final = next((row for row in reversed(rows) if row.get('type') == 'result'), {})
    requests, responses, deltas, blocks, stamps = [], [], [], [], []
    for path in sorted(directory.glob('wire-*-request.json')):
        request = read(path)
        if request['path'].split('?')[0] != '/v1/messages':
            continue
        requests.append(request['payload'])
        prefix = str(path)[:-len('-request.json')]
        meta = read(Path(prefix + '-response.json'))
        responses.append(meta)
        for line in Path(prefix + '-events.jsonl').read_text().splitlines():
            event = json.loads(line)
            if not event['line'].startswith('data:'):
                continue
            raw = event['line'][5:].strip()
            if raw == '[DONE]':
                continue
            value = json.loads(raw)
            if value.get('type') == 'message_delta':
                deltas.append(value)
            if value.get('type') == 'content_block_delta':
                blocks.append(value)
                stamps.append(event['monotonic'])
    checks = dict(execution_user_matches=invocation['execution_user'] == contract['execution_user'] and invocation['execution_uid'] == contract['execution_uid'],
                  client_copy_bytes=invocation['client_sha256'] == contract['client_sha256'],
                  actual_target=invocation['upstream'] == contract['base_url'],
                  cli_success=execution['exit_code'] == 0 and not execution['timed_out'] and final.get('is_error') is False,
                  native_wire=bool(requests) and all(row['status'] == 200 and row['complete'] for row in responses),
                  metrics=all(value['passed'] for value in execution['metrics'].values()))
    return dict(checks=checks, answer=final.get('result', ''), requests=requests, deltas=deltas,
                blocks=blocks, stamps=stamps, responses=responses, stdout=rows)


def cache_checks(values,case,names):
    checks={};usage={}
    for name,value in values.items():
        for delta in reversed(value['deltas']):
            native=delta.get('kseo_backend_usage',{});partition=delta.get('usage',{})
            cached=partition.get('cache_read_input_tokens');prompt=native.get('prompt_tokens')
            if cached is not None and prompt is not None:
                usage[name]=dict(cached=cached,prompt=prompt,profile=delta.get('kseo_cache_profile'));break
        checks[name+':answer_correct']=value['answer'].strip().strip('`"')==case['expected']
    checks['actual_cache_usage_all']=len(usage)==len(names) and all(row['profile']=='vllm_prefix_creation_v1' for row in usage.values())
    checks['warm_reuses_shared_prefix']=len(usage)==len(names) and usage['warm']['cached']-max(usage['cold']['cached'],usage['control']['cached'])>=512
    systems={name:value['requests'][0].get('system') for name,value in values.items() if value['requests']}
    checks['same_cold_warm_prefix']=len(systems)==len(names) and all(systems[name]==systems['cold'] for name in names if name!='control') and systems['cold']!=systems['control']
    return checks,usage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--contract', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--case', required=True)
    parser.add_argument('--report', type=Path, help='独立输出文件；默认写入当前case的independent.json')
    args = parser.parse_args()
    contract = read(args.contract)
    case = next(row for row in contract['cases'] if row['id'] == args.case)
    root = args.out / case['id']
    from kseo.serving_cache_probe import cache_phases
    names = [*cache_phases(contract),'control'] if case['kind'] == 'cache' else ['actual']
    values = {name: inspect(root / name, contract) for name in names}
    checks = {name + ':' + key: value for name, result in values.items() for key, value in result['checks'].items()}
    actual = values[names[0]]
    if case['kind'] == 'text':
        checks['answer_correct'] = actual['answer'].strip().strip('`"') == case['expected']
    elif case['kind'] == 'image':
        answer = actual['answer'].lower()
        checks['left_right_answer'] = bool(re.search(r'left[^\n]{0,40}red', answer)) and bool(re.search(r'right[^\n]{0,40}blue', answer))
        checks['image_bytes_preserved'] = any(hashlib.sha256(base64.b64decode(block.get('source', {}).get('data', ''))).hexdigest() == contract['image_sha256']
            for request in actual['requests'] for msg in request.get('messages', []) for block in msg.get('content', [])
            if isinstance(block, dict) and block.get('type') == 'image')
    elif case['kind'] == 'tool':
        blocks = [block for request in actual['requests'] for msg in request.get('messages', [])
                  for block in msg.get('content', []) if isinstance(block, dict)]
        uses = [block for block in blocks if block.get('type') == 'tool_use' and block.get('name') == 'Read']
        results = [block for block in blocks if block.get('type') == 'tool_result']
        checks['actual_read_call'] = any(block.get('input', {}).get('file_path') == contract['tool_fixture_path'] for block in uses)
        checks['actual_tool_roundtrip'] = any(row.get('tool_use_id') == use['id'] and case['expected'] in json.dumps(row, ensure_ascii=False)
                                            and not row.get('is_error') for row in results for use in uses)
        checks['hidden_fixture_answer'] = case['expected'] in actual['answer']
        checks['answer_not_in_prompt'] = case['expected'] not in case['prompt']
    elif case['kind'] == 'cache':
        cache,usage=cache_checks(values,case,names);checks.update(cache)
    elif case['kind'] == 'stream':
        checks['ordered_complete_answer'] = [int(value) for value in re.findall(r'\d+', actual['answer'])] == list(range(1, 21))
        text = [row for row in actual['blocks'] if row.get('delta', {}).get('type') == 'text_delta' and row['delta'].get('text')]
        checks['real_incremental_text'] = len(text) >= 2 and len(set(actual['stamps'])) >= 2
        raw = ''.join(path.read_text() for path in (root / 'actual').glob('wire-*-response.bin'))
        checks['message_stop_and_finish'] = '"message_stop"' in raw and any(row.get('delta', {}).get('stop_reason') == 'end_turn' for row in actual['deltas'])
        checks['cli_consumed_partial_events'] = any(row.get('type') == 'stream_event' and row.get('event', {}).get('type') == 'content_block_delta' for row in actual['stdout'])
    output = dict(kind='measured', role='independent_evaluator', case_id=case['id'], passed=all(checks.values()), checks=checks,
                  answers={name: value['answer'] for name, value in values.items()},
                  evidence={str(path.relative_to(root)): sha(path) for path in root.rglob('*') if path.is_file()
                            and path.name not in {'independent.json', 'audit.log', 'capture.json'} and '/config/' not in str(path) and '/tmp/' not in str(path)},
                  runtime=contract['runtime'], client_sha256=contract['client_sha256'])
    if case['kind'] == 'cache':
        output['cache_usage'] = usage
    (args.report or root / 'independent.json').write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(dict(case=case['id'], passed=output['passed'], checks=checks), ensure_ascii=False))
    return 0 if output['passed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
