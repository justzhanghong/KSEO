"""服务交付合同和独立证据审计；不启动模型，不将技术完成等同上线通过。"""
from __future__ import annotations
import argparse
import base64
import hashlib
from collections import Counter
import json
import math
from pathlib import Path

from .util import KSEOError, digest, file_digest, read_json, write_json

AREAS = ('deployment', 'standard_load', 'input_buckets', 'concurrency_ladder', 'replay',
         'protocol', 'long_context', 'multimodal', 'capability', 'attachments', 'rollout')
PROTOCOL = ('messages_nonstream', 'messages_sse', 'tool_roundtrip', 'thinking', 'usage',
            'stop_reason', 'cancel_release', 'context_error', 'rate_limit_error', 'internal_error',
            'dual_metrics', 'native_timing', 'cache_reuse', 'claude_text', 'claude_image',
            'claude_tool', 'claude_cache', 'claude_stream')
STATUSES = ('success', 'timeout', 'http_429', 'http_5xx', 'context_rejected', 'cancelled', 'other_error')
BUCKETS = (8192, 32768, 65536, 131072, 262144)
REPLAY_EITHER_COMPLETION = 'all_requests_or_deadline_v1'

def positive(value, name):
    if type(value) is not int or value < 1:
        raise KSEOError('业务合同需要正整数: ' + name)
    return value

def validate_contract(value):
    if value.get('schema') != 'service_acceptance_v1':
        raise KSEOError('需要service_acceptance_v1业务合同')
    for key in ('context_tokens', 'input_tokens', 'output_tokens', 'concurrency', 'steady_seconds'):
        positive(value['standard'].get(key), key)
    standard = value['standard']
    if standard['input_tokens'] + standard['output_tokens'] > standard['context_tokens']:
        raise KSEOError('标准输入加输出超出声明上下文')
    for key in ('concurrency', 'seconds', 'source_workdays', 'source_peak_hours'):
        positive(value['replay'].get(key), key)
    if value['replay'].get('completion_policy') not in (None, REPLAY_EITHER_COMPLETION):
        raise KSEOError('未知回放结束策略')
    if value.get('required_areas') != list(AREAS):
        raise KSEOError('不得省略交付要求覆盖清单')
    if value.get('protocol_cases') != list(PROTOCOL):
        raise KSEOError('不得省略完整协议与真实客户端清单')
    thresholds = value['thresholds']
    for key in ('cold_c261_ttft_reference_only', 'cold_c261_tpot_reference_only'):
        if type(thresholds.get(key, False)) is not bool:
            raise KSEOError('C261 零缓存时延参考线策略须为布尔值: ' + key)
    for key in ('ttft_seconds', 'tpot_ms', 'success_rate'):
        n = thresholds.get(key)
        if type(n) not in (float, int) or not math.isfinite(n) or n <= 0:
            raise KSEOError('无效业务门槛: ' + key)
    if thresholds['success_rate'] > 1 or value.get('percentiles_are_gates') is not False:
        raise KSEOError('成功率无效或将分位数误作门槛')
    if value.get('rate_denominator') not in ('all_sent', 'eligible_sent'):
        raise KSEOError('必须冻结成功率分母')
    cache = value.get('standard_cache_speed')
    if cache is not None:
        if (cache.get('input_tokens') != standard['input_tokens']
                or cache.get('output_tokens') != standard['output_tokens']
                or cache.get('cache_hit_ratios') != [0, .8, .95]
                or cache.get('concurrencies') != [standard['concurrency'], value['replay']['concurrency']]
                or cache.get('requests_per_concurrency') != 3):
            raise KSEOError('业务shape缓存测速必须覆盖0%/80%/95%、冻结标准／回放对应入口并发及3倍样本')
        tolerance = cache.get('cache_hit_tolerance_tokens')
        if type(tolerance) is not int or not 0 <= tolerance <= standard['input_tokens'] * .02:
            raise KSEOError('缓存命中容差须按运行时粒度冻结，最大为完整输入的2%')
    return value

def artifact(root, record):
    path = (root / record['path']).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file() or file_digest(path) != record['sha256']:
        raise KSEOError('业务验收附件路径或SHA256不符')
    return path

def distribution(values):
    values = sorted(values)
    if not values:
        return dict(n=0, mean=None, p50=None, p90=None, p99=None, max=None)
    def percentile(p):
        i=(len(values)-1)*p; lo=math.floor(i); hi=math.ceil(i)
        return values[lo]+(values[hi]-values[lo])*(i-lo)
    return dict(n=len(values), mean=sum(values)/len(values), p50=percentile(.5),
                p90=percentile(.9), p99=percentile(.99), max=values[-1])

def context_error_body_verified(row):
    """只按真实HTTP错误字节判定上下文拒绝；普通400不豁免。"""
    try:
        if type(row.get('http_status')) is not int or row['http_status']!=400:return False
        if (row.get('http_error_content_type') or '').split(';')[0].strip().lower()!='application/json':return False
        raw=base64.b64decode(row['http_error_body_base64'],validate=True)
        if hashlib.sha256(raw).hexdigest()!=row['http_error_body_sha256']:return False
        value=json.loads(raw);error=value['error']
        return (value.get('type')=='error' and error.get('type')=='invalid_request_error'
            and error.get('code')=='context_length_exceeded'
            and isinstance(error.get('message'),str) and bool(error['message']))
    except (ValueError,KeyError,TypeError,AttributeError):return False

def requests_summary(path, contract, *, standard=False, expected_identity=None, target_concurrency=None):
    rows=[json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if not rows or len({r['id'] for r in rows}) != len(rows):
        raise KSEOError('逐请求记录为空或ID重复')
    counts=Counter(); metrics={k:[] for k in ['ttft_seconds','tpot_ms','e2e_seconds','input_tokens','output_tokens','output_tps']}
    excluded=0; fixed=0; buckets=[[] for _ in range(6)]; bucket_counts=[Counter() for _ in range(6)]; hours={}; hours_excluded=Counter(); events=[]
    cache=0; inputs=0
    for row in rows:
        if expected_identity is not None and row.get('identity')!=expected_identity:
            raise KSEOError('逐请求交付版本身份不符')
        status=row['status']
        if status not in STATUSES:
            raise KSEOError('未知请求结果分类')
        counts[status]+=1
        if type(row.get('input_tokens')) is int and row['input_tokens']>=0:
            bucket_counts[sum(row['input_tokens']>=edge for edge in BUCKETS)][status]+=1
        for key in ('start_seconds', 'end_seconds'):
            if type(row.get(key)) not in (float,int) or not math.isfinite(row[key]) or row[key]<0:
                raise KSEOError('缺少真实请求单调时间')
        if row['end_seconds'] < row['start_seconds']:
            raise KSEOError('请求结束早于开始')
        events.extend([(row['start_seconds'],1),(row['end_seconds'],-1)])
        h=int(row['start_seconds']//3600); hours.setdefault(h,Counter())[status]+=1
        expected_reject = (status=='context_rejected' and type(row.get('http_status')) is int
            and context_error_body_verified(row)
            and row.get('tokenizer_verified') is True and type(row.get('input_tokens')) is int
            and type(row.get('output_budget')) is int
            and row['input_tokens']+row['output_budget']>contract['standard']['context_tokens'])
        if status=='context_rejected' and not expected_reject:
            raise KSEOError('超限排除缺少真实长度和明确4xx证明')
        excluded+=int(expected_reject);hours_excluded[h]+=int(expected_reject)
        if status!='success':continue
        n=row['output_tokens']; inp=row['input_tokens']; e2e=row['e2e_seconds'];ttft=row['ttft_seconds']
        if (row.get('tokenizer_verified') is not True or type(n) is not int or n<1 or type(inp) is not int or inp<1
            or inp+n>contract['standard']['context_tokens'] or
            any(type(x) not in (int,float) or not math.isfinite(x) for x in [ttft,e2e])
            or not 0<=ttft<=e2e or not math.isclose(e2e,row['end_seconds']-row['start_seconds'],rel_tol=1e-6,abs_tol=.001)):
            raise KSEOError('成功请求长度或计时未经核对')
        cached=row['cache_read_tokens']
        if type(cached) is not int or not 0<=cached<=inp:raise KSEOError('缓存usage无效或未知')
        cache+=cached;inputs+=inp
        fixed+=int(inp==contract['standard']['input_tokens'] and n==contract['standard']['output_tokens'])
        for k,v in [('ttft_seconds',ttft),('e2e_seconds',e2e),('input_tokens',inp),('output_tokens',n)]:metrics[k].append(v)
        if n>1:
            decode=e2e-ttft;metrics['tpot_ms'].append(decode*1000/(n-1))
            if decode>0:metrics['output_tps'].append((n-1)/decode)
        bucket=sum(inp>=edge for edge in BUCKETS);buckets[bucket].append(row)
    changes=Counter()
    for stamp,delta in events:changes[stamp]+=delta
    sorted_events=sorted(changes.items());active=0;peak=0;area=0;last=sorted_events[0][0]
    for stamp,delta in sorted_events:
        area+=active*(stamp-last);last=stamp;active+=delta;peak=max(peak,active)
    elapsed=last-sorted_events[0][0]
    denominator=len(rows)-(excluded if contract['rate_denominator']=='eligible_sent' else 0)
    rate=counts['success']/denominator if denominator else None
    stats={k:distribution(v) for k,v in metrics.items()}
    thresholds=contract['thresholds']
    requested_concurrency = contract['standard']['concurrency'] if target_concurrency is None else target_concurrency
    cold_c261 = standard and requested_concurrency == peak == 261 and inputs > 0 and cache == 0
    ttft_enforced = not (cold_c261 and thresholds.get('cold_c261_ttft_reference_only', False))
    shape = contract['standard']
    tpot_enforced = not (cold_c261 and (shape['input_tokens'], shape['output_tokens']) == (100000, 768)
                         and thresholds.get('cold_c261_tpot_reference_only', False))
    ttft_mean = stats['ttft_seconds']['mean']
    ttft_reference_met = ttft_mean is not None and ttft_mean < thresholds['ttft_seconds']
    tpot_mean = stats['tpot_ms']['mean']
    tpot_reference_met = tpot_mean is not None and tpot_mean < thresholds['tpot_ms']
    passed = (rate is not None and rate >= thresholds['success_rate'] and ttft_mean is not None
              and (ttft_reference_met or not ttft_enforced) and tpot_mean is not None
              and (tpot_reference_met or not tpot_enforced))
    if standard:passed=passed and fixed==counts['success'] and counts['success']>0
    bucket_stats=[]
    for index,bucket in enumerate(buckets):
        quantiles=distribution([r['ttft_seconds'] for r in bucket])
        tpot=distribution([(r['e2e_seconds']-r['ttft_seconds'])*1000/(r['output_tokens']-1) for r in bucket if r['output_tokens']>1])
        e2e=distribution([r['e2e_seconds'] for r in bucket]);total=sum(bucket_counts[index].values())
        bucket_stats.append(dict(index=index,total_requests=total,success_samples=len(bucket),
            success_rate=len(bucket)/total if total else None,sample_insufficient=len(bucket)<100,
            ttft_mean=quantiles['mean'],ttft_p90=quantiles['p90'] if len(bucket)>=100 else None,
            tpot_p90=tpot['p90'] if tpot['n']>=100 else None,e2e_p90=e2e['p90'] if len(bucket)>=100 else None))
    hourly=[]
    for h,counts_h in sorted(hours.items()):
        total=sum(counts_h.values());eligible=total-hours_excluded[h]
        frozen_denominator=eligible if contract['rate_denominator']=='eligible_sent' else total
        hourly.append(dict(hour=h,total=total,success=counts_h['success'],expected_context_rejections=hours_excluded[h],eligible=eligible,denominator=frozen_denominator,success_rate_all=counts_h['success']/total,success_rate_eligible=counts_h['success']/eligible if eligible else None,success_rate=counts_h['success']/frozen_denominator if frozen_denominator else None))
    hour_rates=[h['success_rate'] for h in hourly]
    hourly_passed=bool(hour_rates and all(rate is not None and rate>=thresholds['success_rate'] for rate in hour_rates))
    return dict(sent=len(rows),counts=dict(counts),expected_context_rejections=excluded,denominator=denominator,
        success_rate=rate,success_rate_all=counts['success']/len(rows),statistics=stats,
        fixed_length_success=fixed,tpot_excluded_short_output=counts['success']-stats['tpot_ms']['n'],
        cache_hit_ratio_total=cache/inputs if inputs else None,peak_inflight=peak,
        time_weighted_mean_inflight=area/elapsed if elapsed else None,elapsed_seconds=elapsed,
        input_buckets=bucket_stats,hourly_all_requests=hourly,
        worst_hour_success_rate_all=min(h['success_rate_all'] for h in hourly),
        hourly_requests=hourly,worst_hour_success_rate=min(hour_rates) if all(r is not None for r in hour_rates) else None,
        hourly_success_threshold_passed=hourly_passed,thresholds_passed=passed,
        ttft_mean_enforced=ttft_enforced,ttft_mean_meets_reference=ttft_reference_met,
        tpot_mean_enforced=tpot_enforced,tpot_mean_meets_reference=tpot_reference_met)

def audit_standard_cache(contract, record, root, identity):
    """独立复算业务shape有限缓存档；完成测速与满足性能SLO分别记账。"""
    if not record:
        return dict(verdict='证据不足', cases=[])
    receipt = read_json(artifact(root, record))
    if (receipt.get('role') != 'evaluator' or receipt.get('kind') != 'measured'
            or receipt.get('identity') != identity):
        raise KSEOError('业务缓存测速缺少独立measured身份')
    policy = contract['standard_cache_speed']
    cases = receipt.get('cases', [])
    expected = {(c, r) for c in policy['concurrencies'] for r in policy['cache_hit_ratios']}
    keys = [(c.get('concurrency'), c.get('target_cache_hit_ratio')) for c in cases]
    if len(keys) != len(expected) or set(keys) != expected:
        raise KSEOError('业务shape缓存测速档位缺失或重复')
    results = []
    for case in cases:
        proofs = case.get('evidence', [])
        if not proofs:
            raise KSEOError('缓存测速须保留清空、预热、原始响应及全体成员证据')
        for proof in proofs:
            artifact(root, proof)
        path = artifact(root, case['requests'])
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        summary = requests_summary(path, contract, standard=True, expected_identity=identity,
                                   target_concurrency=case['concurrency'])
        target = case['target_cache_hit_ratio']
        success = [r for r in rows if r['status'] == 'success']
        tolerance = 0 if target == 0 else policy['cache_hit_tolerance_tokens']
        cache_ok = bool(success) and all(
            abs(r['cache_read_tokens'] - policy['input_tokens'] * target) <= tolerance for r in success)
        shape_ok = all(r.get('input_tokens') == policy['input_tokens']
                       and r.get('output_budget') == policy['output_tokens'] for r in rows)
        evidence_ok = all(case.get(k) is True for k in (
            'gateway_topology_verified', 'all_members_cache_reset_verified', 'warmup_excluded'))
        complete = (summary['sent'] == 3 * case['concurrency'] and shape_ok and cache_ok
                    and summary['fixed_length_success'] == len(success)
                    and summary['peak_inflight'] == case['concurrency'] and evidence_ok)
        results.append(dict(concurrency=case['concurrency'], target_cache_hit_ratio=target,
                            coverage_complete=complete, cache_target_verified=cache_ok,
                            statistics=summary, slo_passed=summary['thresholds_passed']))
    return dict(verdict='通过' if all(c['coverage_complete'] for c in results) else '证据不足',
                cases=results, finite_speed_tests_only=True, replaces_900s_standard=False)


def replay_completion_verified(schedule, sent, duration):
    """Check the independent audit's counts and observed interval."""
    planned, attempted, unsent = (schedule.get(key) for key in ('planned', 'attempted', 'unsent'))
    window = schedule.get('load_window_seconds')
    if (any(type(n) is not int for n in (planned, attempted, unsent))
            or not 0 < attempted == sent <= planned or attempted + unsent != planned
            or type(window) not in (float, int) or not math.isfinite(window) or window <= 0):
        return False
    reason = schedule.get('completion_reason')
    if reason == 'all_requests_completed':
        return attempted == planned and unsent == 0 and window < duration
    return reason == 'deadline_reached' and math.isclose(window, duration, rel_tol=0, abs_tol=1e-6)


def audit_bundle(contract, bundle, root, *, expected_identity=None):
    validate_contract(contract)
    if bundle.get('schema')!='service_acceptance_evidence_v1' or bundle.get('contract_sha256')!=digest(contract):
        raise KSEOError('业务证据合同摘要不符')
    identity=bundle.get('identity',{})
    if any(not identity.get(k) for k in ['deployment_id','model_revision','source_sha256','image','effective_config_sha256','gpu_uuids']):
        raise KSEOError('业务证据缺少交付版本身份')
    if expected_identity is not None:
        required=('deployment_id','model_revision','source_sha256','image','effective_config_sha256','gpu_uuids')
        if any(not expected_identity.get(k) or identity.get(k)!=expected_identity[k] for k in required):
            raise KSEOError('业务证据不是父Workflow冻结的当前交付部署')
    results={}
    for area in AREAS:
        record=bundle.get('areas',{}).get(area)
        if not record:
            results[area]={'verdict':'证据不足'};continue
        receipt=read_json(artifact(root,record))
        if receipt.get('role')!='evaluator' or receipt.get('kind')!='measured' or receipt.get('identity')!=identity:
            raise KSEOError('业务独立验收身份不符: '+area)
        if receipt.get('status') not in ('通过','不通过','证据不足'):
            raise KSEOError('业务验收状态无效: '+area)
        proofs=receipt.get('evidence',[])
        if receipt['status']=='通过' and not proofs:raise KSEOError('通过项无原始证据: '+area)
        for proof in proofs:artifact(root,proof)
        result={'verdict':receipt['status'],'receipt_sha256':record['sha256']}
        if area in ('standard_load','replay') and receipt['status']!='证据不足':
            raw=artifact(root,receipt['requests']);summary=requests_summary(raw,contract,standard=area=='standard_load',expected_identity=identity)
            result['independent_statistics']=summary
            target=contract['standard'] if area=='standard_load' else contract['replay']
            duration=target['steady_seconds'] if area=='standard_load' else target['seconds']
            either = area == 'replay' and target.get('completion_policy') == REPLAY_EITHER_COMPLETION
            if either:
                schedule = receipt.get('schedule', {})
                result['schedule'] = schedule
                if (not replay_completion_verified(schedule, summary['sent'], duration)
                        or receipt.get('data_binding', {}).get('requests') != schedule.get('planned')
                        or receipt.get('load_window_seconds') != schedule.get('load_window_seconds')
                        or schedule.get('peak_inflight') != summary['peak_inflight']
                        or receipt.get('native_accounting', {}).get('complete') is not True):
                    if result['verdict'] == '通过':
                        result['verdict'] = '证据不足'
                if summary['peak_inflight'] > target['concurrency']:
                    result['verdict'] = '不通过'
            elif receipt.get('load_window_seconds',0)<duration or summary['peak_inflight']!=target['concurrency']:
                result['verdict']='不通过'
            if result['verdict']!='不通过' and (receipt.get('concurrency_target_verified') is not True or receipt.get('monitoring_covered') is not True):
                result['verdict']='证据不足'
            if area=='standard_load' and not summary['thresholds_passed']:result['verdict']='不通过'
            if summary['success_rate'] is None or summary['success_rate']<contract['thresholds']['success_rate']:
                result['verdict']='不通过'
            if area=='replay':
                if (not summary['hourly_success_threshold_passed']
                        or (not either and {h['hour'] for h in summary['hourly_requests']}!=set(range(math.ceil(duration/3600))))):result['verdict']='不通过'
                if any(receipt.get(k)!=0 for k in ['oom','process_restarts','hangs','leaks']):result['verdict']='不通过'
                if result['verdict']!='不通过' and (receipt.get('source_manifest_verified') is not True or receipt.get('all_trace_requests_accounted') is not True):
                    result['verdict']='证据不足'
        if area=='protocol' and receipt['status']=='通过':
            if set(receipt.get('cases',{}))!=set(PROTOCOL) or any(receipt['cases'][k]!='通过' for k in PROTOCOL):
                raise KSEOError('完整协议和五类客户端清单未通过')
        if area=='capability' and receipt['status']=='通过':
            if receipt.get('frozen_platform_contract_verified') is not True or set(receipt.get('datasets',[]))!=set(contract['capability_datasets']):
                raise KSEOError('能力评测集和阈值未冻结或未完成')
        results[area]=result
    if contract.get('standard_cache_speed') is not None:
        cache = audit_standard_cache(contract, bundle.get('areas', {}).get('standard_cache_speed'), root, identity)
        results['standard_load']['cache_speed'] = cache
        if cache['verdict'] != '通过' and results['standard_load']['verdict'] != '不通过':
            results['standard_load']['verdict'] = '证据不足'
    verdicts=[r['verdict'] for r in results.values()]
    overall='不通过' if '不通过' in verdicts else '证据不足' if '证据不足' in verdicts else '通过'
    if overall=='通过' and expected_identity is None:overall='证据不足'
    return dict(schema='service_acceptance_audit_v1',role='evaluator',contract_sha256=digest(contract),
        evidence_valid=True,production_verdict=overall,areas=results,
        identity=identity,parent_deployment_identity_verified=expected_identity is not None,
        technical_acceptance_unchanged=True,platform_approval_not_generated=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--contract',type=Path,required=True)
    parser.add_argument('--bundle',type=Path)
    parser.add_argument('--identity',type=Path,help='来自独立父部署步骤的冻结交付身份；审计bundle时必填')
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args();contract=validate_contract(read_json(args.contract))
    if args.bundle:
        if not args.identity:raise KSEOError('审计业务bundle须提供独立父部署--identity')
        result=audit_bundle(contract,read_json(args.bundle),args.bundle.parent.resolve(),expected_identity=read_json(args.identity))
    else:
        result=dict(contract_valid=True,contract_sha256=digest(contract),production_verdict='证据不足',
                    required_areas=list(AREAS),no_model_requests=True)
    write_json(args.out,result)
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
