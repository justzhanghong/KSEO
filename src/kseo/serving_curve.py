"""固定20分钟TPGS–Interactivity数值复算；不启动模型、不替代物理冷缓存审计。"""
from __future__ import annotations
import argparse
import json
import math
from pathlib import Path
from .util import KSEOError, read_json, write_json


def percentile(values, q=.9):
    if not values:
        return None
    values = sorted(values)
    position = (len(values) - 1) * q
    lo = int(position)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (position - lo)


def point_statistics(rows, *, window_start, window_end, gpu_count, concurrency):
    """同一单调时钟；全部窗口内POST含自然排空，吞吐只取窗口内完成。"""
    if (not all(type(v) in (int, float) and math.isfinite(v) for v in (window_start, window_end))
            or not math.isclose(window_end - window_start, 1200, rel_tol=0, abs_tol=1e-6)
            or type(gpu_count) is not int or gpu_count < 1
            or type(concurrency) is not int or concurrency < 1):
        raise KSEOError('每点必须为固定1200秒及实际正整数GPU/并发')
    ids = set()
    valid, completed = [], []
    failures = {}
    for row in rows:
        rid = row['id']
        if rid in ids:
            raise KSEOError('重复请求ID')
        ids.add(rid)
        start = row['start_monotonic']
        end = row['end_monotonic']
        if (not all(type(v) in (int, float) and math.isfinite(v) for v in (start, end))
                or not window_start <= start < window_end or end < start):
            raise KSEOError('请求不属于本窗口或非单调终态')
        if row['status'] != 'success':
            failures[row['status']] = failures.get(row['status'], 0) + 1
            continue
        i, o, c = (row[k] for k in ('input_tokens', 'output_tokens', 'cache_read_tokens'))
        first = row['first_output_monotonic']
        if (any(type(v) is not int for v in (i, o, c)) or i <= 0 or o < 1 or not 0 <= c <= i
                or type(first) not in (int, float) or not math.isfinite(first)
                or not start <= first <= end):
            raise KSEOError('成功请求缺少实际usage或首内容token时刻')
        valid.append(row)
        if end <= window_end:
            completed.append(row)
    ratios = [(r['end_monotonic'] - r['start_monotonic']) / r['output_tokens'] for r in valid]
    qratio = percentile(ratios)
    ttft = percentile([r['first_output_monotonic'] - r['start_monotonic'] for r in valid])
    tpots = [1000 * (r['end_monotonic'] - r['first_output_monotonic']) / (r['output_tokens'] - 1)
             for r in valid if r['output_tokens'] >= 2]
    tpot = percentile(tpots)
    inputs = sum(r['input_tokens'] for r in completed)
    outputs = sum(r['output_tokens'] for r in completed)
    all_inputs = sum(r['input_tokens'] for r in valid)
    return dict(concurrency=concurrency, gpu_count=gpu_count, window_seconds=1200,
        posted_requests=len(rows), valid_requests=len(valid), window_completed_requests=len(completed),
        late_completed_requests=len(valid)-len(completed), failures=failures,
        tpot_samples=len(tpots), output_lt2_excluded=len(valid)-len(tpots),
        p90_full_request_seconds_per_output_token=qratio,
        p90_interactivity_tokens_s_user=1/qratio if qratio and qratio > 0 else None,
        p90_ttft_seconds=ttft, p90_tpot_ms=tpot,
        latency_slo_pass=(ttft is not None and tpot is not None and ttft <= 10 and tpot <= 50),
        total_tpgs=(inputs+outputs)/(gpu_count*1200), output_tpgs=outputs/(gpu_count*1200),
        output_tokens_per_second=outputs/1200,
        cache_hit_ratio=sum(r['cache_read_tokens'] for r in valid)/all_inputs if all_inputs else None,
        success_rate=len(valid)/len(rows) if rows else None,
        scope='numeric recomputation only; raw protocol, identities, all-layer cold start and resource window require independent audit',
        measurement_verified=False)


def capacity_observation(points):
    """数值SLO边界候选；不把全部达标或局部峰值称为已找到饱和点。"""
    points = sorted(points, key=lambda p: p['concurrency'])
    if len({p['concurrency'] for p in points}) != len(points):
        raise KSEOError('每点身份必须唯一；重复轮次需单独分组复算')
    passing = [p for p in points if p['latency_slo_pass'] and not p['failures']]
    failing = [p for p in points if not p['latency_slo_pass'] or p['failures']]
    first_fail = failing[0]['concurrency'] if failing else None
    lower = [p['concurrency'] for p in passing if first_fail is not None and p['concurrency'] < first_fail]
    return dict(status='NUMERIC_BOUNDARY_CANDIDATE' if lower and first_fail else 'SATURATION_NOT_ESTABLISHED',
        slo_bracket=[max(lower), first_fail] if lower else None,
        best_observed_passing_concurrency=max(passing, key=lambda p: p['total_tpgs'])['concurrency'] if passing else None,
        note='独立物理冷缓存及raw审计通过后才可形成正式容量结论；全部通过继续加压，全部失败向更低并发补点。非单调结果全部保留。')


def scan_has_technical_failure(point):
    """Only independently classified, predeclared admission429 is normal overload.

    The original failure map is never reduced. An overload point still fails
    the capacity gate even if its successful requests meet both latency SLOs.
    """
    failures = point.get('failures', {})
    normal = point.get('normal_overload_rejections', {})
    policy = point.get('failure_policy', 'stop_on_any_error_v1')
    if policy not in ('stop_on_any_error_v1', 'kseo_admission_429_v1'):
        return True
    if not isinstance(failures, dict) or not isinstance(normal, dict):
        return True
    if any(not isinstance(k, str) or type(v) is not int or v <= 0 for k, v in failures.items()):
        return True
    if normal:
        if (policy != 'kseo_admission_429_v1' or set(normal) != {'http_429'}
                or type(normal['http_429']) is not int or normal['http_429'] <= 0
                or normal['http_429'] > failures.get('http_429', 0)):
            return True
    technical = {name: count-normal.get(name, 0) for name, count in failures.items()
                 if count-normal.get(name, 0) > 0}
    if point.get('technical_failures', technical) != technical:
        return True
    return bool(technical)


def next_concurrency(points, *, initial_step):
    """预冻结最大步长，先粗扫再二分细化；每个并发只测一轮，最小步长4。"""
    if (type(initial_step) is not int or initial_step < 4
            or initial_step % 4 or (initial_step//4) & (initial_step//4-1)):
        raise KSEOError('最大步长须预冻结为4的2次幂倍数，例如64；最小步长4')
    by_c = {p['concurrency']: p for p in points}
    if len(by_c) != len(points) or any(type(c) is not int or c < 4 or c % 4 for c in by_c):
        raise KSEOError('每并发只测一轮，并发必须落在不小于4的4步长网格')
    if any(scan_has_technical_failure(p) or p.get('measurement_verified') is not True for p in points):
        return dict(status='EVIDENCE_OR_TECHNICAL_FAILURE',next_concurrency=None,
                    reason='先独立核对原始证据，不能将技术错误或仅CPU数值当成SLO饱和点')
    failed = sorted(c for c,p in by_c.items() if not p['latency_slo_pass'] or p.get('failures'))
    passed = sorted(c for c,p in by_c.items() if p['latency_slo_pass'] and not p.get('failures'))
    if not failed:
        return dict(status='COARSE_SCAN',next_concurrency=(max(by_c) if by_c else 0)+initial_step,step=initial_step)
    upper=failed[0]
    if any(c > upper for c in passed):
        return dict(status='NON_MONOTONIC_REVIEW',next_concurrency=None,
                    reason='保留全部单轮点；不能把非单调证据压成唯一饱和边界')
    lower=max([c for c in passed if c < upper],default=0)
    if upper-lower <= 4:
        return dict(status='BRACKETED' if lower else 'NO_PASSING_POINT_AT_MINIMUM',
                    next_concurrency=None,slo_bracket=[lower,upper] if lower else None,step=4)
    step=initial_step
    while step >= upper-lower:
        step//=2
    step=max(4,step)
    target=lower+step
    if target in by_c:
        raise KSEOError('细化计划不得重复已测并发')
    return dict(status='REFINE',next_concurrency=target,step=step,slo_bracket=[lower,upper])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', type=Path, required=True); p.add_argument('--out', type=Path, required=True)
    args=p.parse_args(); source=read_json(args.input)
    result=point_statistics(source['requests'], **source['window'])
    if args.out.exists():
        raise KSEOError('不覆盖已有复算结果')
    write_json(args.out, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__=='__main__':
    main()
