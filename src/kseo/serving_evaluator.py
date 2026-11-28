"""Independent raw evaluator. Never invokes the developer's summarize/stats code."""
from __future__ import annotations
import gzip
import hashlib
import json
import math
from pathlib import Path
import statistics
from .util import KSEOError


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
    protocol=case.get('protocol','openai_completions_v1')
    if protocol not in ('openai_completions_v1','kseo_messages_v1'):issues.append('unknown_measurement_protocol')
    expected={};expected_models={}
    if dataset_root is not None:
        payload_path=dataset_root/case['file']
        if hashlib.sha256(payload_path.read_bytes()).hexdigest()!=case['sha256']:issues.append('frozen_payload_file_changed')
        for item in _rows(payload_path):
            encoded=json.dumps(item['payload'],sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
            expected[item['request_id']]=(item['input_tokens'],hashlib.sha256(encoded).hexdigest())
            expected_models[item['request_id']]=item['payload'].get('model')
        if set(expected)!=set(identifiers):issues.append('request_manifest_identity')
    completed=[]
    for row in rows:
        if row.get('protocol','openai_completions_v1')!=protocol:issues.append('measurement_protocol_mismatch')
        if expected_identity and any(row.get(k)!=v for k,v in expected_identity.items()):issues.append('request_run_identity')
        if row.get('status')!='completed':issues.append('request_failed');continue
        if require_protocol and case.get('protocol') == 'kseo_messages_v1':
            from .serving_messages_evaluator import audit_messages_record
            issues.extend(audit_messages_record(row, expected_models.get(row.get('request_id'))))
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


def audit_next_token_oracle(result_path,contract_path,expected_identity=None):
    """Re-read both HTTP response sets, ignoring all developer comparison flags."""
    from .serving_cache_probe import cache_engine_count,cache_phases,validate_response_counts
    contract=json.loads(contract_path.read_text());phases=cache_phases(contract);dataset=Path(contract['dataset'])
    if hashlib.sha256(dataset.read_bytes()).hexdigest()!=contract['dataset_sha256']:raise ValueError('oracle data drift')
    expected={};expected_tokens={}
    for row in _rows(dataset):
        encoded=json.dumps(row['payload'],sort_keys=True,separators=(',',':')).encode()
        for phase in phases:
            key=row['request_id']+'-'+phase
            expected[key]=(len(row['payload']['prompt']),hashlib.sha256(encoded).hexdigest(),phase)
            if 'expected_first_token' in row:expected_tokens[key]=row['expected_first_token']
    if cache_engine_count(contract)>1:validate_response_counts(contract,len(expected)//len(phases))
    control_expected={key:value for key,value in expected.items() if value[2] in ('cold','warm')}
    control_path=Path(contract['control'])
    if hashlib.sha256(control_path.read_bytes()).hexdigest()!=contract['control_sha256']:raise ValueError('oracle control drift')
    def load(path,is_control=False):
        target_expected=control_expected if is_control else expected
        result=json.loads(path.read_text());issues=[];observed={};evidence={e['path']:e['sha256'] for e in result['raw_evidence']}
        if result.get('protocol')!='next-token-distribution-v1':issues.append('oracle_protocol')
        if not is_control and expected_identity and result.get('identity')!=expected_identity:issues.append('oracle_trial_identity')
        for record in result['records']:
            key=record['request_id']
            if key in observed or key not in target_expected:issues.append('oracle_coverage');continue
            incoming,payload_sha,phase=target_expected[key];files={}
            for field in ('response','metadata'):
                raw=(path.parent/record[field]).resolve()
                if not raw.is_relative_to(path.parent.resolve()) or hashlib.sha256(raw.read_bytes()).hexdigest()!=evidence.get(record[field]):raise ValueError('oracle raw integrity')
                files[field]=json.loads(raw.read_text())
            meta=files['metadata'];response=files['response'];usage=response['usage'];choice=response['choices'][0];probs=choice['logprobs'];cached=(usage.get('prompt_tokens_details') or {}).get('cached_tokens',usage.get('prompt_cache_hit_tokens'))
            if not is_control and expected_identity and (meta.get('identity')!=expected_identity or not meta.get('http_request_id')):issues.append('oracle_response_trial_identity')
            if meta['http_status']!=200 or meta['request_id']!=key or meta['payload_sha256']!=payload_sha or meta['end_monotonic']<meta['start_monotonic']:issues.append('oracle_http_identity')
            if usage.get('prompt_tokens')!=incoming or usage.get('completion_tokens')!=1 or choice.get('finish_reason')!='length' or type(cached) is not int or not 0<=cached<=incoming:issues.append('oracle_usage')
            if phase=='cold' and cached!=0 or phase=='warm' and incoming>8192 and cached==0:issues.append('oracle_cache_control')
            tokens=probs['tokens'];scores=probs['token_logprobs'];tops=probs['top_logprobs']
            if len(tokens)!=1 or len(scores)!=1 or len(tops)!=1 or not all(type(x) in (float,int) and math.isfinite(x) for x in [scores[0],*tops[0].values()]):raise ValueError('oracle logprob schema')
            observed[key]=(tokens[0],scores[0],tops[0])
        if set(observed)!=set(target_expected):issues.append('oracle_sample_coverage')
        return observed,issues
    control,issues=load(control_path,True);observed,more=load(result_path);issues+=more;differences=[];mismatches=0
    if 'min_expected_fraction' in contract:
        if set(expected_tokens)!=set(expected):issues.append('oracle_functional_dataset_coverage')
        primary_expected={key:expected_tokens[key] for key in control_expected if key in expected_tokens}
        for values in (control,observed):
            fraction=sum(key in values and values[key][0]==token for key,token in primary_expected.items())/len(control_expected)
            if fraction<contract['min_expected_fraction']:issues.append('oracle_retrieval_failure')
        for phase in phases[1:-1]:
            subset={key:token for key,token in expected_tokens.items() if expected[key][2]==phase}
            fraction=sum(key in observed and observed[key][0]==token for key,token in subset.items())/len(subset)
            if fraction<contract['min_expected_fraction']:issues.append('oracle_priming_retrieval_failure')
        if len({value[0] for value in control.values()})<contract['min_unique_control_tokens']:issues.append('oracle_constant_control')
    for key,(token,score,_) in control.items():
        if key not in observed:continue
        actual,_,top=observed[key]
        if token not in top:issues.append('oracle_topk_miss');continue
        differences.append(abs(top[token]-score));mismatches+=actual!=token
    if not differences:issues.append('no_oracle_observations')
    else:
        if max(differences)>contract['max_abs_logprob_delta'] or math.fsum(differences)/len(differences)>contract['mean_abs_logprob_delta'] or mismatches/len(control_expected)>contract['max_top1_mismatch_fraction']:issues.append('oracle_distribution_regression')
    for phase in phases[1:-1]:
        extra=[];different=0;reference={key:value for key,value in control.items() if key.endswith('-cold')}
        for key,(token,score,_) in reference.items():
            prime=observed.get(key.removesuffix('-cold')+'-'+phase)
            if prime is None or token not in prime[2]:issues.append('oracle_priming_topk_miss');continue
            extra.append(abs(prime[2][token]-score));different+=prime[0]!=token
        if (len(extra)!=len(reference) or not extra or max(extra)>contract['max_abs_logprob_delta']
                or math.fsum(extra)/len(extra)>contract['mean_abs_logprob_delta']
                or different/len(reference)>contract['max_top1_mismatch_fraction']):
            issues.append('oracle_priming_distribution_regression')
    return dict(passed=not issues,issues=sorted(set(issues)),samples=len(observed),primary_samples=len(control_expected),priming_samples=len(expected)-len(control_expected),role='evaluator',basis='independent HTTP/logprob/cache recomputation; primary gates unchanged, each priming phase separately gated; accuracy not evaluated')


def audit_search_point(root,profile,runtime,case_id,record,identity,*,profile_sha256):
    """独立核验候选冷点及同控制器时钟上的逐点监控窗口。"""
    from .serving_cache_evaluator import audit_cache_start,audit_point_requests
    from .serving_measure import audit_observation
    from .util import KSEOError
    root=Path(root).resolve()
    def inside(value):
        path=(root/value).resolve()
        if not path.is_relative_to(root):raise KSEOError('候选冷点证据超出本运行')
        return path
    detail=record.get('cache_start',{});cold_dir=inside(detail.get('directory',''))
    proof=audit_cache_start(cold_dir,case_id=case_id,runtime=runtime,policy=profile['benchmark_cache_start'])
    if proof!=detail.get('independent'):raise KSEOError('候选冷点保存结果与独立证据不一致')
    directory=inside(record['directory']);linked=audit_point_requests(directory,proof,runtime)
    requests=list(_rows(directory/'requests.jsonl'))
    observation=record.get('observation',{})
    start_dir=inside(observation.get('start_directory',''));stop_dir=inside(observation.get('stop_directory',''))
    expected_phase='search-'+case_id;captured=[];timings=[]
    for stage,path in [('observe_start',start_dir),('observe_stop',stop_dir)]:
        raw=json.loads((path/'result.json').read_text());timing=json.loads((path/'lifecycle_timing.json').read_text())
        if (raw.get('kind')!='measured' or raw.get('passed') is not True or raw.get('identity')!=identity
            or timing.get('identity')!=identity or timing.get('stage')!=stage or timing.get('phase')!=expected_phase
            or timing.get('cache_point')!=case_id or timing.get('returncode')!=0
            or timing.get('platform_config_sha256')!=profile_sha256):
            raise KSEOError('候选逐点监控身份或阶段不匹配')
        for name in ('started_wall_time','finished_wall_time','started_monotonic','finished_monotonic'):
            value=timing.get(name)
            if type(value) not in (int,float) or not math.isfinite(value):raise KSEOError('候选逐点监控缺少真实时间窗口')
        if timing['finished_monotonic']<timing['started_monotonic']:raise KSEOError('候选监控时序无效')
        captured.append(raw['runtime']);timings.append(timing)
    first,last=captured;start,stop=timings
    if (first.get('phase')!=expected_phase or last.get('phase')!=expected_phase
        or first.get('key')!=last.get('key') or not first.get('key')
        or first.get('stopped') is not False or last.get('stopped') is not True
        or Path(first.get('directory','')).resolve()!=(start_dir/'observation').resolve()
        or first.get('directory')!=last.get('directory')):
        raise KSEOError('候选逐点监控复用了其他点的采样器或目录')
    if (start['started_wall_time']<proof['ready_wall_time']
        or start['finished_monotonic']>min(row['start_monotonic'] for row in requests)
        or stop['started_monotonic']<max(row['end_monotonic'] for row in requests)):
        raise KSEOError('候选监控窗口未完整包围空KV后的请求')
    observed=audit_observation(Path(last['directory']),[key.split(':',1)[1] for key in runtime['gpu_uuids']])
    if not observed['passed']:raise KSEOError('候选逐点GPU采样或模型日志独立验收失败')
    return dict(passed=True,cache_start=proof,request_binding=linked,observation=observed,
                observer_key=last['key'],observer_directory=last['directory'],
                controller_start=start,controller_stop=stop,
                timing_basis='同一控制器主机的monotonic窗口；不假设远端NVML墙钟同步')


def audit_optimization_oracle_inputs(config):
    """独立重读oracle合同与原始token ID，不调用搜索器的输入检查。"""
    issues = []
    if config.get('execution_phase', 'legacy_full') != 'optimization':
        return issues
    for candidate in config.get('candidates', []):
        if not candidate.get('oracle'):
            continue
        try:
            path = Path(candidate['oracle_contract'])
            if hashlib.sha256(path.read_bytes()).hexdigest() != candidate['oracle_contract_sha256']:
                raise ValueError('oracle contract digest')
            contract = json.loads(path.read_text())
            dataset = Path(contract['dataset'])
            if hashlib.sha256(dataset.read_bytes()).hexdigest() != contract['dataset_sha256']:
                raise ValueError('oracle data digest')
            rows = list(_rows(dataset))
            if (not rows or len(rows) != contract['samples']
                    or 2 * len(rows) != contract['cold_warm_responses']):
                raise ValueError('oracle coverage')
            from .serving_cache_probe import validate_response_counts
            validate_response_counts(contract,len(rows))
            identifiers = set()
            for row in rows:
                key, tokens = row['request_id'], row['payload']['prompt']
                if not isinstance(key, str) or not key or key in identifiers:
                    raise ValueError('oracle request identity')
                identifiers.add(key)
                if (not isinstance(tokens, list) or not 1 <= len(tokens) <= 100000
                        or any(type(token) is not int or token < 0 for token in tokens)):
                    raise ValueError('oracle full input')
        except (OSError, ValueError, KeyError, TypeError):
            issues.append('optimization_oracle_input:' + candidate['id'])
    return issues


def audit_optimization_api_inputs(config):
    """独立重读候选API文件与前缀；不用producer范围检查。"""
    issues=[]
    if config.get('execution_phase','legacy_full')!='optimization':return issues
    for candidate in config.get('candidates',[]):
        try:
            path=Path(candidate['platform_config'])
            if hashlib.sha256(path.read_bytes()).hexdigest()!=candidate['platform_sha256']:raise ValueError('profile digest')
            profile=json.loads(path.read_text());api=json.loads(Path(profile['api_acceptance_config']).read_text())
            prefix=api['load_probe_prefix_ids']
            if (api.get('input_scope')!='optimization' or api.get('max_generation_input_tokens')!=100000
                    or not isinstance(prefix,list) or not prefix or any(type(t) is not int or t<0 for t in prefix)):raise ValueError('scope')
            for name in ('short','long'):
                data=Path(api[name+'_payload_file'])
                if hashlib.sha256(data.read_bytes()).hexdigest()!=api.get(name+'_payload_sha256'):raise ValueError('payload digest')
                with __import__('gzip').open(data,'rt') as stream:tokens=json.loads(next(stream))['payload']['prompt']
                if (not isinstance(tokens,list) or not tokens or any(type(t) is not int or t<0 for t in tokens)
                        or not 0<len(prefix)+len(tokens)<=min(100000,api['context_length']-2)
                        or prefix[0]==tokens[0]):raise ValueError('actual complete input')
        except (OSError,ValueError,KeyError,TypeError,StopIteration):issues.append('optimization_api_input:'+candidate['id'])
    return issues


def audit_search(root,config,task,result,*,archive_evidence=None):
    """独立读取全部候选 raw；不调用搜索器的聚合、排名或统计实现。"""
    if archive_evidence is not None:
        # Only the external handoff contract may provide these assets. It does
        # not replace any original performance/API/oracle/cold/GPU evidence.
        if set(archive_evidence) != {'review','selection'}:raise ValueError('invalid archived review assets')
        for asset in archive_evidence.values():
            path=Path(asset['path'])
            if not path.is_absolute() or hashlib.sha256(path.read_bytes()).hexdigest()!=asset['sha256']:
                raise ValueError('archived review asset changed')
    manifest_path=Path(task['dataset_manifest']);data=json.loads(manifest_path.read_text());by_id={c['id']:c for c in data['cases']}
    case_ids=config['representative_cases'];issues=[];audited=[]
    isolated=config.get('point_cache_isolation',False)
    if type(isolated) is not bool:issues.append('invalid_point_cache_isolation')
    if task.get('mode')=='measured' or config.get('require_post_measurement_review',False):
        # 独立计算绑定摘要，不调用搜索器的复盘门禁。
        try:
            evidence=result.get('terminal_review',{}).get('evidence',{})
            path=(root/evidence.get('path','')).resolve()
            if archive_evidence is None:
                if not path.is_relative_to(root.resolve()) or not path.is_file():raise ValueError('review path')
            elif evidence!=archive_evidence['review'] or path!=Path(archive_evidence['review']['path']).resolve():
                raise ValueError('review is not the frozen external archive asset')
            raw=path.read_bytes();review=json.loads(raw)
            canonical=json.dumps(dict(identity=result['identity'],config_sha256=hashlib.sha256(json.dumps(config,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest(),candidates=result['candidates']),sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
            if (hashlib.sha256(raw).hexdigest()!=evidence.get('sha256')
                or result['terminal_review']!={**review,'evidence':evidence}
                or review.get('kind')!='measured_review' or review.get('identity')!=result['identity']
                or review.get('measurements_sha256')!=hashlib.sha256(canonical).hexdigest()
                or review.get('decision')!='accept_cohort' or review.get('unresolved_high_value')!=[]
                or not isinstance(review.get('rationale'),str) or not review['rationale'].strip()
                or not isinstance(review.get('directions'),list) or not review['directions']):raise ValueError('review binding')
        except (OSError,ValueError,KeyError,TypeError):issues.append('post_measurement_review')
    require_api=config.get('require_candidate_api',True)
    if type(require_api) is not bool or (task.get('mode')=='measured' and require_api is not True):issues.append('candidate_api_disabled_for_measured')
    if config['repeat_groups']<3:issues.append('representative_repeat_groups')
    if config.get('execution_phase','legacy_full')=='optimization':
        # 独立读取完整payload，不调用候选搜索器的范围验证。
        issues.extend(audit_optimization_oracle_inputs(config))
        issues.extend(audit_optimization_api_inputs(config))
        if config.get('max_input_tokens')!=100000 or config['final_selection']['case_id'] not in case_ids:issues.append('optimization_policy')
        for cid in case_ids:
            case=by_id[cid];path=manifest_path.parent/case['file']
            try:
                if hashlib.sha256(path.read_bytes()).hexdigest()!=case['sha256']:raise ValueError('digest')
                with __import__('gzip').open(path,'rt') as stream:payloads=[json.loads(line) for line in stream]
                if len(payloads)!=case['requests'] or case['capability']!='SUPPORTED':raise ValueError('coverage')
                for row in payloads:
                    n=row['input_tokens'];tokens=row['payload']['prompt']
                    if type(n) is not int or not 0<n<=100000 or not isinstance(tokens,list) or len(tokens)!=n or any(type(t) is not int or t<0 for t in tokens):raise ValueError('actual input')
            except (OSError,ValueError,KeyError,TypeError):issues.append('optimization_actual_input:'+cid)
    elif config.get('execution_phase','legacy_full')!='legacy_full' or not {65536,131072}<={by_id[c]['body_tokens'] for c in case_ids}:issues.append('representative_coverage')
    profiles={c['id']:c for c in config['candidates']}
    if {c['id'] for c in result['candidates']}!=set(profiles):issues.append('candidate_coverage')
    for candidate in result['candidates']:
        cid=candidate['id'];profile=profiles[cid];trials=candidate.get('trials',[]);groups=[];fresh_trials=[];valid=True
        if hashlib.sha256(Path(profile['platform_config']).read_bytes()).hexdigest()!=profile['platform_sha256']:issues.append('candidate_config_drift')
        for trial in trials:
            if trial['candidate_id']!=cid:issues.append('trial_candidate_identity')
            if trial['status']!='COMPLETED':valid=False;continue
            groups.append(trial['group']);summaries={}
            if not trial.get('cleaned') or set(trial['cases'])!=set(case_ids):valid=False
            if require_api:
                from .serving_acceptance import audit_api
                api_record=trial.get('api',{});api_directory=(root/api_record.get('directory','')).resolve()
                try:
                    if not api_directory.is_relative_to(root.resolve()):raise ValueError('candidate API raw escapes run directory')
                    evidence=api_record.get('evidence',[])
                    integrity=bool(evidence) and len({item['path'] for item in evidence})==len(evidence)
                    integrity=integrity and {item['path'] for item in evidence}=={str(path.relative_to(api_directory)) for path in api_directory.rglob('*') if path.is_file()}
                    for item in evidence:
                        path=(api_directory/item['path']).resolve()
                        integrity=integrity and path.is_relative_to(api_directory) and hashlib.sha256(path.read_bytes()).hexdigest()==item['sha256']
                    if not integrity:raise ValueError('candidate API raw integrity')
                    profile_config=json.loads(Path(profile['platform_config']).read_text());api_result_path=api_directory/'result.json'
                    expected_api_config=json.loads(Path(profile_config['api_acceptance_config']).read_text());captured_contract=json.loads((api_directory/'api_contract.json').read_text())
                    expected_cache_profile=expected_api_config.get('cache_usage_profile','vllm_automatic_prefix_cache_v1')
                    expected_api_identity={**result['identity'],'trial_id':f"group-{trial['group']}-{cid}",'candidate_id':cid,'group':trial['group'],'deployment_id':trial['deployment']['deployment_id'],'role':'candidate-api-capture'}
                    correct=(api_directory.is_relative_to(root.resolve())
                             and integrity
                             and hashlib.sha256(api_result_path.read_bytes()).hexdigest()==api_record.get('result_sha256')
                             and json.loads(api_result_path.read_text()).get('identity')==expected_api_identity
                             and json.loads((api_directory/'api_input_config.json').read_text())==expected_api_config
                             and captured_contract.get('input_scope','full')==('optimization' if config.get('execution_phase')=='optimization' else 'full')
                             and captured_contract.get('input_scope','full')==expected_api_config.get('input_scope','full')
                             and captured_contract['cache_profile']==expected_cache_profile
                             and captured_contract.get('require_backend_usage_evidence',False)==expected_api_config.get('require_backend_usage_evidence',expected_cache_profile=='vllm_prefix_creation_v1')
                             and all(captured_contract[key]==expected_api_config[key] for key in ('context_length','max_requests','max_reserved_tokens'))
                             and trial['deployment']['endpoint']==profile_config['frontend']['base_url'].rstrip('/')+'/v1/completions'
                             and audit_api(api_directory)['passed'])
                except (OSError,ValueError,KeyError,TypeError):correct=False
                if not correct:valid=False;issues.append('candidate_api:'+cid+':'+str(trial['group']))
            from .serving_measure import audit_observation
            epochs=set();commands=set();processes=set();observers=set();previous_command=None
            if not isolated:
                observation=trial.get('observation',{}).get('runtime',{});directory=Path(observation.get('directory','')).resolve()
                if not directory.is_relative_to(root.resolve()) or not audit_observation(directory,[k.split(':',1)[1] for k in trial['deployment']['gpu_uuids']])['passed']:valid=False
            for case_id,record in trial['cases'].items():
                directory=(root/record['directory']).resolve()
                if not directory.is_relative_to(root.resolve()):raise ValueError('search raw escapes run directory')
                deployment=trial['deployment'];gpu_count=deployment['active_gpu_count']
                identity=dict(run_id=result['identity']['run_id'],trial_id=f"group-{trial['group']}-{cid}",candidate_id=cid,group=trial['group'],deployment_id=deployment['deployment_id'],contract_sha256=result['identity']['contract_sha256'])
                if isolated:
                    try:
                        profile_config=json.loads(Path(profile['platform_config']).read_text())
                        point=audit_search_point(root,profile_config,deployment,case_id,record,result['identity'],profile_sha256=profile['platform_sha256'])
                        cold=point['cache_start'];process=(cold['new_process']['pid'],cold['new_process']['start_ticks'])
                        if cold['epoch'] in epochs or cold['model_command'] in commands or process in processes or point['observer_key'] in observers:
                            raise ValueError('reused point process/epoch/observer')
                        manifest=json.loads((root/record['cache_start']['directory']/'manifest.json').read_text())
                        if previous_command is not None and manifest['previous_model_command']!=previous_command:raise ValueError('broken backend chain')
                        epochs.add(cold['epoch']);commands.add(cold['model_command']);processes.add(process);observers.add(point['observer_key']);previous_command=cold['model_command']
                        identity.update(cache_epoch=cold['epoch'],cache_start_sha256=cold['manifest_sha256'])
                    except (OSError,ValueError,KeyError,TypeError,KSEOError):
                        valid=False;issues.append('candidate_cold_point:'+cid+':'+str(trial['group'])+':'+case_id)
                fresh=audit_case(directory,by_id[case_id],dataset_root=manifest_path.parent,gpu_count=gpu_count,expected_identity=identity,require_protocol=True,require_metrics=True)
                if not fresh['passed'] or not matches_report(fresh,record['summary']):valid=False
                summaries[case_id]=fresh
            if profile.get('oracle'):
                record=trial.get('oracle',{});path=(root/record.get('path','')).resolve()
                if not path.is_relative_to(root.resolve()) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=record.get('sha256'):valid=False
                else:
                    oracle=json.loads(path.read_text())
                    if not oracle.get('raw_evidence'):valid=False
                    for evidence in oracle.get('raw_evidence',[]):
                        raw=(path.parent/evidence['path']).resolve()
                        if not raw.is_relative_to(path.parent.resolve()) or hashlib.sha256(raw.read_bytes()).hexdigest()!=evidence['sha256']:valid=False
                    validation=trial.get('validation_deployment',{});benchmark=trial['deployment']
                    if not trial.get('validation_cleanup',{}).get('passed') or not validation.get('deployment_id') or validation.get('deployment_id')==benchmark['deployment_id'] or validation.get('effective_config_sha256')!=benchmark['effective_config_sha256']:valid=False
                    oracle_identity={**result['identity'],'trial_id':f"group-{trial['group']}-{cid}",'deployment_id':validation.get('deployment_id'),'role':'local-evaluator'}
                    if not profile.get('oracle_contract') or not audit_next_token_oracle(path,Path(profile['oracle_contract']),oracle_identity)['passed']:valid=False
            fresh_trials.append(summaries)
        valid=valid and len(groups)>=config['repeat_groups'] and len(set(groups))==len(groups) and set(groups)==set(range(config['repeat_groups']))
        if valid!=candidate.get('valid'):issues.append('candidate_validity:'+cid)
        metrics={}
        if valid:
            for case_id in case_ids:
                values=[t[case_id] for t in fresh_trials]
                metrics[case_id]=dict(ttft_mean=math.fsum(t['ttft_ms']['mean'] for t in values)/len(values),ttft_p90=math.fsum(t['ttft_ms']['p90'] for t in values)/len(values),tpot_mean=math.fsum(t['tpot_ms']['mean'] for t in values)/len(values),tpot_p90=math.fsum(t['tpot_ms']['p90'] for t in values)/len(values),output_tps=math.fsum(t['output_tokens_per_second'] for t in values)/len(values),gpu_efficiency=math.fsum(t['output_tokens_per_second']/t['gpu_count'] for t in values)/len(values))
                if set(candidate['measurements'].get(case_id,{}))!=set(metrics[case_id]) or any(not math.isclose(value,candidate['measurements'][case_id][key],rel_tol=1e-12,abs_tol=1e-9) for key,value in metrics[case_id].items()):issues.append('candidate_aggregate:'+cid)
        audited.append(dict(id=cid,valid=valid,measurements=metrics,groups=groups))
    baseline=next(c for c in audited if c['id']=='baseline')
    if not baseline['valid']:issues.append('paired_baseline_invalid')
    if not any(c['id']!='baseline' and c['valid'] for c in audited):issues.append('no_valid_distinct_measured_candidate')
    if baseline['valid']:
        directions=dict(ttft_mean=-1,ttft_p90=-1,tpot_mean=-1,tpot_p90=-1,output_tps=1,gpu_efficiency=1)
        def dominates(a,b):
            deltas=[(a['measurements'][case][metric]-b['measurements'][case][metric])*direction for case in case_ids for metric,direction in directions.items()]
            return all(x>=0 for x in deltas) and any(x>0 for x in deltas)
        valid=[c for c in audited if c['valid']];frontier=[c for c in valid if not any(dominates(other,c) for other in valid if c['id']!=other['id'])]
        policy=config['final_selection'];case_id=policy['case_id'];metric=policy['metric'];direction=policy['direction']
        if metric not in directions or direction not in ('min','max'):raise ValueError('invalid frozen scenario selection')
        selected=sorted(frontier,key=lambda c:((1 if direction=='min' else -1)*c['measurements'][case_id][metric],c['id']))[0]['id']
        saved_path=Path(archive_evidence['selection']['path']) if archive_evidence is not None else root/'search_selection.json'
        saved=json.loads(saved_path.read_text())
        if result.get('selected')!=selected or saved.get('candidate_id')!=selected or set(saved.get('pareto',[]))!={c['id'] for c in frontier}:issues.append('threshold_free_selection_mismatch')
    return dict(passed=not issues,issues=sorted(set(issues)),candidates=audited,role='evaluator',
                cache_start_protocol='independent_per_case_owned_volatile_group' if isolated else 'original_contract_not_relabelled_cold',
                basis='independent raw and inclusive statistics; independent per-round aggregation, Pareto and single-scenario selection; no cross-scenario weights')


def main():
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--search-run',type=Path,required=True);parser.add_argument('--config',type=Path,required=True);parser.add_argument('--out',type=Path,required=True);args=parser.parse_args()
    root=args.search_run;task=json.loads((root/'task.json').read_text());result=json.loads((root/'steps/search/result.json').read_text())
    report=audit_search(root,json.loads(args.config.read_text()),task,result);args.out.write_text(json.dumps(report,indent=2));return 0 if report['passed'] else 2

if __name__=='__main__':raise SystemExit(main())
