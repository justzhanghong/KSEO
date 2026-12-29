"""上线工作流原始流式测量与独立统计；不把 chunk 当作 token。"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import statistics
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .util import KSEOError, file_digest, read_json, write_json


def quantile(values, p):
    values = sorted(values)
    if not values: return None
    index = (len(values)-1)*p
    low = math.floor(index); high = math.ceil(index)
    return values[low] + (values[high]-values[low])*(index-low)


def stats(values):
    return dict(mean=statistics.fmean(values), p50=quantile(values,.5), p99=quantile(values,.99)) if values else dict(mean=None,p50=None,p99=None)


def payloads(path):
    opener = gzip.open if path.suffix == '.gz' else open
    with opener(path, 'rt', encoding='utf-8') as stream:
        for line in stream:
            if line.strip(): yield json.loads(line)


def measure(row, endpoint, *, timeout=3600):
    if row.get('protocol') == 'kseo_messages_v1':
        from .serving_messages_measure import measure_messages
        return measure_messages(row, endpoint, timeout=timeout)
    payload = dict(row['payload']); payload['stream'] = True
    payload['stream_options'] = dict(include_usage=True)
    result = dict(request_id=row['request_id'], body_tokens=row.get('body_tokens'),
                  expected_input_tokens=row.get('input_tokens'), planned_output_tokens=payload.get('max_tokens'),
                  payload_sha256=hashlib.sha256(json.dumps(row['payload'],sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest(),
                  status='failed', wall_start=time.time(), start_monotonic=time.perf_counter(),
                  first_output_monotonic=None,last_output_monotonic=None,output_events=[],usage=None,finish_reason=None)
    request = urllib.request.Request(endpoint, data=json.dumps(payload,ensure_ascii=False).encode(), method='POST',headers={'Content-Type':'application/json','X-Request-Id':row['request_id']})
    done=False;generated_fragments=[]
    try:
        with urllib.request.urlopen(request,timeout=timeout) as response:
            result['http_status']=response.status
            for raw in response:
                line=raw.decode().strip()
                if not line.startswith('data:'):continue
                data=line[5:].strip()
                if data=='[DONE]':done=True;break
                item=json.loads(data)
                if item.get('error'):raise KSEOError('upstream stream error')
                if item.get('usage'):result['usage']=item['usage']
                for choice in item.get('choices',[]):
                    if choice.get('finish_reason'):result['finish_reason']=choice['finish_reason']
                    delta=choice.get('delta') or {}
                    for value in [choice.get('text')]+[delta.get(k) for k in ('content','reasoning','reasoning_content')]:
                        if isinstance(value,str) and value:generated_fragments.append(value)
                    if delta.get('tool_calls'):generated_fragments.append(json.dumps(delta['tool_calls'],ensure_ascii=False))
                    output=bool(choice.get('text')) or any(delta.get(k) for k in ('content','reasoning','reasoning_content','tool_calls'))
                    if output:
                        stamp=time.perf_counter();result['output_events'].append(stamp)
                        if result['first_output_monotonic'] is None:result['first_output_monotonic']=stamp
                        result['last_output_monotonic']=stamp
        if not done or result['first_output_monotonic'] is None or result['finish_reason'] is None:raise KSEOError('incomplete stream or empty generation')
        usage=result['usage'] or {};details=usage.get('prompt_tokens_details') or {}
        result['input_tokens']=usage.get('prompt_tokens');result['output_tokens']=usage.get('completion_tokens')
        result['cache_read_tokens']=details.get('cached_tokens',usage.get('prompt_cache_hit_tokens'))
        if any(type(result[k]) is not int or result[k]<0 for k in ('input_tokens','output_tokens','cache_read_tokens')):raise KSEOError('missing actual usage/cache evidence')
        result['status']='completed'
    except Exception as exc:
        result['error_type']=type(exc).__name__
        if isinstance(exc,urllib.error.HTTPError):result['http_status']=exc.code
    finally:
        result['end_monotonic']=time.perf_counter();result['wall_end']=time.time()
        result['stream_done']=done
        result['output_content']=''.join(generated_fragments);result['output_sha256']=hashlib.sha256(result['output_content'].encode()).hexdigest()
    return result


def summarize(rows, case, *, fixed_output=True, references=None, gpu_count=1):
    expected=case['requests'];ids=[r['request_id'] for r in rows]
    errors=[]
    if len(rows)!=expected or len(set(ids))!=expected:errors.append('missing_or_duplicate_requests')
    for row in rows:
        if row['status']!='completed':errors.append('failed_request');continue
        if row['input_tokens']!=row['expected_input_tokens']:errors.append('input_token_mismatch')
        if fixed_output and row['output_tokens']!=256:errors.append('fixed_output_mismatch')
        if row['output_tokens']<1:errors.append('empty_output')
        if row['cache_read_tokens']>row['input_tokens']:errors.append('invalid_cache_count')
        if case.get('shared_prefix_ratio')==0 and row['cache_read_tokens']!=0:errors.append('unexpected_zero_prefix_cache_hit')
    completed=[r for r in rows if r['status']=='completed']
    ttft=[(r['first_output_monotonic']-r['start_monotonic'])*1000 for r in completed]
    tpot=[(r['last_output_monotonic']-r['first_output_monotonic'])*1000/(r['output_tokens']-1) for r in completed if r['output_tokens']>1]
    e2e=[r['end_monotonic']-r['start_monotonic'] for r in completed]
    window=max((r['end_monotonic'] for r in rows),default=0)-min((r['start_monotonic'] for r in rows),default=0)
    out=sum(r['output_tokens'] for r in completed);inp=sum(r['input_tokens'] for r in completed);cached=sum(r['cache_read_tokens'] for r in completed)
    result=dict(case_id=case['id'],passed=not errors,errors=sorted(set(errors)),planned=expected,terminal=len(rows),success=len(completed),failed=len(rows)-len(completed),
                ttft_ms=stats(ttft),tpot_ms=stats(tpot),e2e_seconds=stats(e2e),itl=dict(status='not_measured',reason='SSE events can contain multiple tokens; server ITL histogram is recorded separately'),
                measurement_basis='first/last generated reasoning, content, text or tool event; actual completion_tokens includes reasoning; no event-token equivalence assumed',
                window_seconds=window,output_tokens=out,input_tokens=inp,cache_read_tokens=cached,
                output_tokens_per_second=out/window if window>0 else None,total_tokens_per_second=(out+inp)/window if window>0 else None,
                uncached_input_tokens_per_second=(inp-cached)/window if window>0 else None,
                tpgs=(inp+out)/window/gpu_count if window>0 else None,gpu_count=gpu_count,gpu_hours=window*gpu_count/3600,
                reference_status='not_configured',accuracy_status='not_evaluated')
    result['latency_slo_pass'] = bool(ttft and tpot and result['ttft_ms']['mean'] <= 10000 and result['tpot_ms']['mean'] <= 50)
    if references:
        result['reference_status']={name:{mouth:('met' if value is not None and value<=limit else 'not_met') for mouth,value in result[name].items() if mouth == 'mean'} for name,limit in references.items()}
    return result


def snapshot_metrics(url, directory, name):
    record=dict(url=url,wall_start=time.time(),monotonic_start=time.perf_counter(),passed=False)
    try:
        with urllib.request.urlopen(url,timeout=30) as response:
            body=response.read();record.update(http_status=response.status,headers=dict(response.headers))
            path=directory/(name+'.prom');path.write_bytes(body)
            record.update(passed=response.status==200 and bool(body),path=path.name,sha256=file_digest(path))
    except Exception as exc:record['error_type']=type(exc).__name__
    record['wall_end']=time.time();write_json(directory/(name+'.json'),record)
    return record


def run_case(case, dataset_root, output, endpoint, *, fixed_output=True, references=None, gpu_count=1, timeout=3600, identity=None, metrics_url=None):
    protocol = case.get('protocol', 'openai_completions_v1')
    if protocol not in ('openai_completions_v1', 'kseo_messages_v1'):
        raise KSEOError('未知速度测试协议')
    if protocol == 'kseo_messages_v1':
        if not endpoint.rstrip('/').endswith(('/v1/completions', '/v1/messages')):
            raise KSEOError('Messages测速不能替换未知服务地址')
        endpoint = endpoint.rsplit('/v1/', 1)[0] + '/v1/messages'
    output.mkdir(parents=True,exist_ok=True)
    raw=output/'requests.jsonl'
    if raw.exists():raise KSEOError('raw 已存在；不静默重放或覆盖，创建明确的新 attempt')
    path=dataset_root/case['file']
    if file_digest(path)!=case['sha256']:raise KSEOError('frozen payload digest mismatch')
    before=snapshot_metrics(metrics_url,output,'metrics-before') if metrics_url else None
    lock=threading.Lock();rows=[];prepared=payloads(path)
    # Only C workers consume the shared iterator: closed loop, bounded memory, no open-loop submission queue.
    input_lock=threading.Lock()
    with raw.open('x',encoding='utf-8') as stream:
        def worker():
            while True:
                with input_lock:
                    try:row=next(prepared)
                    except StopIteration:return
                measured_row = {**row, 'protocol': protocol} if protocol == 'kseo_messages_v1' else row
                result=measure(measured_row,endpoint,timeout=timeout);result['case_id']=case['id'];result.update(identity or {})
                with lock:
                    rows.append(result);stream.write(json.dumps(result,ensure_ascii=False)+'\n');stream.flush()
        with ThreadPoolExecutor(max_workers=case['concurrency']) as pool:
            futures=[pool.submit(worker) for _ in range(case['concurrency'])]
            for future in futures:future.result()
    result=summarize(rows,case,fixed_output=fixed_output,references=references,gpu_count=gpu_count)
    if metrics_url:
        after=snapshot_metrics(metrics_url,output,'metrics-after')
        result['backend_metrics']=dict(before=before,after=after)
        if not before['passed'] or not after['passed']:
            result['passed']=False;result['errors'].append('backend_metrics_unavailable')
    result['raw_sha256']=file_digest(raw);result['payload_sha256']=case['sha256'];write_json(output/'summary.json',result)
    return result


def audit_case(directory,case,**kwargs):
    rows=list(payloads(directory/'requests.jsonl'))
    summary=summarize(rows,case,**kwargs)
    summary['raw_sha256']=file_digest(directory/'requests.jsonl')
    return summary


def audit_observation(directory,expected_uuids):
    """只读重算NVML采样与模型日志片段；不使用observer的passed字段。"""
    import re
    saved=read_json(directory/'summary.json');raw=directory/'gpu.jsonl';fragment=directory/'model_log_fragment.txt'
    if file_digest(raw)!=saved['gpu_raw_sha256'] or file_digest(fragment)!=saved['model_log_fragment_sha256']:raise KSEOError('GPU observation raw changed')
    rows=list(payloads(raw));errors=[];peak={}
    for row in rows:
        if row['returncode']!=0 or {d['uuid'] for d in row['devices']}!=set(expected_uuids):errors.append('gpu_sample_invalid')
        for device in row['devices']:peak[device['uuid']]=max(peak.get(device['uuid'],0),device['memory_used_mib'])
    patterns=re.findall(r'OutOfMemoryError|CUDA out of memory|EngineCore[^\n]*(?:died|failed)|illegal memory access|Xid\s+\d+',fragment.read_text(),flags=re.I)
    return dict(passed=bool(rows) and not errors and not patterns and peak==saved['sampled_peak_memory_mib'],samples=len(rows),sampled_peak_memory_mib=peak,errors=errors,model_error_patterns=patterns)
