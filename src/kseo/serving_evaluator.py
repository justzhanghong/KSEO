"""Independent raw evaluator. Never invokes the developer's summarize/stats code."""
from __future__ import annotations
import gzip
import hashlib
import json
import math
from pathlib import Path
import statistics


def _rows(path):
    opener=gzip.open if path.suffix=='.gz' else open
    with opener(path,'rt',encoding='utf-8') as stream:
        for line in stream:
            if line.strip():yield json.loads(line)


def _distribution(values):
    if not values:return dict(mean=None,p50=None,p90=None,p99=None)
    cuts=statistics.quantiles(values,n=100,method='inclusive') if len(values)>1 else [values[0]]*99
    return dict(mean=math.fsum(values)/len(values),p50=cuts[49],p90=cuts[89],p99=cuts[98])


def audit_case(directory,case,*,dataset_root=None,fixed_output=True,gpu_count=1,expected_identity=None,require_protocol=False,require_metrics=False):
    """Recompute validity, counts and inclusive percentiles from raw request records.

    dataset_root additionally verifies the frozen payload identity of every sample.
    Input/output tokens come from actual backend usage. SSE events are not tokens.
    """
    path=directory/'requests.jsonl';rows=list(_rows(path));issues=[];identifiers=[r.get('request_id') for r in rows]
    if require_metrics:
        for name in ('metrics-before','metrics-after'):
            metadata=json.loads((directory/(name+'.json')).read_text());raw=directory/(name+'.prom')
            if metadata.get('http_status')!=200 or not raw.is_file() or not raw.stat().st_size or hashlib.sha256(raw.read_bytes()).hexdigest()!=metadata.get('sha256'):issues.append('backend_metrics_evidence')
    if len(rows)!=case['requests'] or len(set(identifiers))!=case['requests']:issues.append('request_coverage_or_duplicates')
    expected={}
    if dataset_root is not None:
        payload_path=dataset_root/case['file']
        if hashlib.sha256(payload_path.read_bytes()).hexdigest()!=case['sha256']:issues.append('frozen_payload_file_changed')
        for item in _rows(payload_path):
            encoded=json.dumps(item['payload'],sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
            expected[item['request_id']]=(item['input_tokens'],hashlib.sha256(encoded).hexdigest())
        if set(expected)!=set(identifiers):issues.append('request_manifest_identity')
    completed=[]
    for row in rows:
        if expected_identity and any(row.get(k)!=v for k,v in expected_identity.items()):issues.append('request_run_identity')
        if row.get('status')!='completed':issues.append('request_failed');continue
        if require_protocol:
            usage=row.get('usage') or {};cache=(usage.get('prompt_tokens_details') or {}).get('cached_tokens',usage.get('prompt_cache_hit_tokens'))
            if row.get('http_status')!=200 or row.get('stream_done') is not True or not row.get('finish_reason'):issues.append('stream_protocol_incomplete')
            if (usage.get('prompt_tokens'),usage.get('completion_tokens'),cache)!=(row.get('input_tokens'),row.get('output_tokens'),row.get('cache_read_tokens')):issues.append('raw_usage_disagrees')
            events=row.get('output_events',[])
            if not events or events!=sorted(events) or (events[0],events[-1])!=(row.get('first_output_monotonic'),row.get('last_output_monotonic')):issues.append('output_event_times')
            if not row.get('output_content') or not row.get('output_sha256'):issues.append('missing_output_evidence')
        completed.append(row)
        if any(type(row.get(k)) is not int or row[k]<0 for k in ('input_tokens','output_tokens','cache_read_tokens')):issues.append('unknown_token_counter');continue
        if row['output_tokens']<1 or fixed_output and row['output_tokens']!=256:issues.append('generation_length')
        if row['input_tokens']!=row['expected_input_tokens'] or row['cache_read_tokens']>row['input_tokens']:issues.append('input_or_cache_counter')
        if case.get('shared_prefix_ratio')==0 and row['cache_read_tokens']:issues.append('zero_prefix_unexpected_reuse')
        if expected and expected[row['request_id']]!=(row['input_tokens'],row['payload_sha256']):issues.append('actual_payload_identity')
        times=[row.get(k) for k in ('start_monotonic','first_output_monotonic','last_output_monotonic','end_monotonic')]
        if any(type(v) not in (int,float) or not math.isfinite(v) for v in times) or times!=sorted(times):issues.append('invalid_monotonic_times')
        if 'output_content' in row and not row['output_content']:issues.append('empty_visible_output')
        if 'output_content' in row and hashlib.sha256(row['output_content'].encode()).hexdigest()!=row.get('output_sha256'):issues.append('output_integrity')
    valid_times=[r for r in completed if all(type(r.get(k)) in (int,float) and math.isfinite(r[k]) for k in ('start_monotonic','first_output_monotonic','last_output_monotonic','end_monotonic'))]
    start=min((r['start_monotonic'] for r in rows),default=0);end=max((r['end_monotonic'] for r in rows),default=0);duration=end-start
    generated=sum(r.get('output_tokens',0) for r in completed if type(r.get('output_tokens')) is int)
    incoming=sum(r.get('input_tokens',0) for r in completed if type(r.get('input_tokens')) is int)
    cached=sum(r.get('cache_read_tokens',0) for r in completed if type(r.get('cache_read_tokens')) is int)
    return dict(case_id=case['id'],passed=not issues,issues=sorted(set(issues)),planned=case['requests'],terminal=len(rows),success=len(completed),failed=len(rows)-len(completed),
                ttft_ms=_distribution([(r['first_output_monotonic']-r['start_monotonic'])*1000 for r in valid_times]),
                tpot_ms=_distribution([(r['last_output_monotonic']-r['first_output_monotonic'])*1000/(r['output_tokens']-1) for r in valid_times if r.get('output_tokens',0)>1]),
                e2e_seconds=_distribution([r['end_monotonic']-r['start_monotonic'] for r in valid_times]),
                window_seconds=duration,output_tokens=generated,input_tokens=incoming,cache_read_tokens=cached,
                output_tokens_per_second=generated/duration if duration>0 else None,total_tokens_per_second=(incoming+generated)/duration if duration>0 else None,
                uncached_input_tokens_per_second=(incoming-cached)/duration if duration>0 else None,tpgs=(incoming+generated)/duration/gpu_count if duration>0 else None,
                gpu_count=gpu_count,gpu_hours=duration*gpu_count/3600,raw_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                evaluator='independent implementation; statistics.quantiles inclusive; no developer PASS fields used')


def matches_report(recomputed,reported):
    """Compare required metrics with a rounding allowance for independent formulas."""
    def equal(a,b):
        if a is None or b is None:return a is b
        if type(a) is bool or type(b) is bool:return type(a) is type(b) and a==b
        if isinstance(a,(int,float)) and isinstance(b,(int,float)):return math.isclose(a,b,rel_tol=1e-12,abs_tol=1e-9)
        if isinstance(a,dict) and isinstance(b,dict):return set(a)==set(b) and all(equal(a[k],b[k]) for k in a)
        return a==b
    fields=('case_id','passed','planned','terminal','success','failed','ttft_ms','tpot_ms','e2e_seconds','window_seconds','output_tokens','input_tokens','cache_read_tokens','output_tokens_per_second','total_tokens_per_second','uncached_input_tokens_per_second','tpgs','gpu_count','gpu_hours','raw_sha256')
    return all(k in reported and equal(recomputed[k],reported[k]) for k in fields)
