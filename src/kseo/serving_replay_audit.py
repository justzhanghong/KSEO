"""从整轮原始协议、调度和资源材料独立重算回放；不采信采集器通过标志。"""
from __future__ import annotations
import argparse
from collections import Counter,defaultdict
from contextlib import closing
import hashlib,json,math,re,sqlite3,zlib
from pathlib import Path

from . import serving_replay_load as load
from .serving_replay_request_audit import audit_request
from .serving_business import REPLAY_EITHER_COMPLETION, requests_summary, distribution
from .util import KSEOError,digest,file_digest,read_json,write_json

def finite(value):return type(value) in (int,float) and math.isfinite(value)

def rows(path):
    with path.open() as stream:
        for line in stream:
            if line.strip():yield json.loads(line)

def local(root,name):
    path=(root/name).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():raise KSEOError('回放原件路径越界或丢失')
    return path

def ledger(plan,events,terminals,unsent,clock,config,raw_loader,*,allow_early_completion=False):
    """重新构建计划覆盖与时序；返回真实HTTP终态，忽略schedule计数/PASS。"""
    origin=clock['origin_monotonic'];deadline=clock['deadline_monotonic'];window_end=clock['observed_window_end_monotonic'];drained=clock['drained_monotonic']
    if (not all(finite(x) for x in (origin,deadline,window_end,drained)) or
            not math.isclose(deadline-origin,config['duration_seconds'],abs_tol=1e-6,rel_tol=0)
            or not origin<window_end<=drained
            or (window_end<deadline and not allow_early_completion)):raise KSEOError('负载窗口/排空时序不符')
    early = window_end < deadline
    load_end = min(window_end, deadline)
    states=defaultdict(list);previous=origin;transports=set()
    sequences={('dispatch_intent','http_attempt','http_terminal'),
        ('dispatch_intent','intent_aborted_before_attempt'),
        ('dispatch_intent','http_attempt','attempt_aborted_before_client_call'),
        ('dispatch_intent','http_attempt','http_not_dispatched')}
    for event in events:
        ordinal=event['ordinal']
        if type(ordinal) is not int or not 0<=ordinal<len(plan):raise KSEOError('事件ordinal越界')
        item=plan[ordinal];stamp=event['monotonic']
        if (not finite(stamp) or not previous<=stamp<=drained or stamp<origin+item['scheduled_seconds']
                or event['origin_monotonic']!=origin or event['deadline_monotonic']!=deadline
                or event['source_request_id']!=item['request_id'] or event['source_session']!=item['session']
                or event['scheduled_seconds']!=item['scheduled_seconds']):raise KSEOError('调度事件源身份/时间不符')
        previous=stamp;states[ordinal].append(event)
    for ordinal,items in states.items():
        if tuple(e['kind'] for e in items) not in sequences:raise KSEOError('重复尝试、丢失终态或非法事件顺序')
        transport=items[0]['transport_request_id']
        if not transport or transport in transports:raise KSEOError('transport ID不唯一')
        transports.add(transport)
        if any(e.get('transport_request_id',transport)!=transport for e in items):raise KSEOError('事件transport ID不一致')
        if any(e['wire_payload_sha256']!=items[0]['wire_payload_sha256'] for e in items):raise KSEOError('事件wire payload摘要不一致')
    by_terminal={r['ordinal']:r for r in terminals};by_unsent={r['ordinal']:r for r in unsent}
    if len(by_terminal)!=len(terminals) or len(by_unsent)!=len(unsent):raise KSEOError('HTTP终态或未发送ID重复')
    sent={n for n,items in states.items() if items[-1]['kind']=='http_terminal'}
    if set(by_terminal)!=sent or sent&set(by_unsent) or sent|set(by_unsent)!=set(range(len(plan))):raise KSEOError('完整计划不等于HTTP终态加未发送')
    if early and (len(sent)!=len(plan) or any(states[n][-1]['monotonic']>load_end for n in sent)):
        raise KSEOError('提前结束须在实际窗口内完成全部计划请求并落盘终态')
    actual=[];attempts={};delays=[];intervals=[];sessions=defaultdict(list);session_ordinals=defaultdict(list);late=0
    for item in plan:session_ordinals[item['session']].append(item['ordinal'])
    for ordinal,item in enumerate(plan):
        if ordinal not in sent:
            missing=by_unsent[ordinal]
            if (missing['source_request_id']!=item['request_id'] or missing['source_session']!=item['session']
                    or missing['scheduled_seconds']!=item['scheduled_seconds']
                    or missing.get('dispatch_intent_exists')!=(ordinal in states)):raise KSEOError('未发送清单身份/意图不符')
            if ordinal in states and states[ordinal][-1]['kind']=='http_not_dispatched':
                record=raw_loader(states[ordinal][-1]['raw_not_sent'])
                if (record.get('dispatch_not_started') is not True or record.get('http_status') is not None
                        or record.get('sse_lines') or record.get('end_monotonic',0)<deadline):raise KSEOError('未发送证明存在HTTP或未到截止时间')
            continue
        terminal=by_terminal[ordinal];items=states[ordinal];attempt=items[1];transport=items[0]['transport_request_id']
        if (terminal['source_request_id']!=item['request_id'] or terminal['source_session']!=item['session']
                or terminal['transport_request_id']!=transport):raise KSEOError('终态源/transport映射不符')
        raw=raw_loader(dict(path=terminal['raw_file'],sha256=terminal['raw_sha256']))
        start=raw['start_monotonic'];end=raw['end_monotonic']
        if (not finite(start) or not finite(end) or not origin<=attempt['monotonic']<=start<deadline
                or not start<=end<=items[-1]['monotonic']<=drained):raise KSEOError('HTTP实际窗口或终态时序不符')
        delays.append(start-origin-item['scheduled_seconds']);intervals.extend([(start,1),(end,-1)])
        sessions[item['session']].append((ordinal,start,end));attempts[ordinal]=attempt
        actual.append((ordinal,dict(path=terminal['raw_file'],sha256=terminal['raw_sha256'])))
        late+=end>deadline
    for session,items in sessions.items():
        ordinals=session_ordinals[session]
        if [n for n,_,_ in items]!=ordinals[:len(items)]:raise KSEOError('同一会话跳过未发送请求')
        if any(right[1]<left[2] for left,right in zip(items,items[1:])):raise KSEOError('同会话HTTP重叠')
    changes=Counter()
    for stamp,delta in intervals:changes[stamp]+=delta
    active=peak=0;area=0;last=origin
    for stamp,delta in sorted(changes.items()):
        area+=active*max(0,min(stamp,load_end)-min(max(last,origin),load_end));active+=delta;peak=max(peak,active);last=stamp
        if active<0 or active>config['concurrency']:raise KSEOError('实际HTTP并发越界')
    if active!=0:raise KSEOError('HTTP未完整排空')
    schedule=dict(planned=len(plan),attempted=len(actual),unsent=len(unsent),coverage_complete=len(actual)==len(plan),
        peak_inflight=peak,time_weighted_mean_inflight=area/(load_end-origin),queue_delay_seconds=distribution(delays),
        load_window_seconds=load_end-origin,drained_seconds=drained-origin,
        late_completions=late,
        no_new_http_at_deadline=True,session_order_verified=True,retries=0)
    if allow_early_completion:
        schedule['completion_reason'] = 'all_requests_completed' if early else 'deadline_reached'
    return actual,attempts,schedule

def metric_values(text):
    totals=Counter()
    for line in text.splitlines():
        if not line or line.startswith('#'):continue
        match=re.match(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{.*\})?\s+([^\s]+)',line)
        if not match:raise KSEOError('metrics原文格式错误')
        name,_,value=match.groups();number=float(value)
        totals[name]+=number
    return totals

def native_accounting(config,run,result,canonical):
    """完整请求histogram sum；未知失败的后端usage不臆造为0。"""
    success=[r for r in canonical if r['status']=='success'];known=all(r['status'] in ('success','context_rejected','http_429') for r in canonical)
    expected={'vllm:request_success_total':len(success),'vllm:request_prompt_tokens_sum':sum(r['input_tokens'] for r in success),
        'vllm:request_generation_tokens_sum':sum(r['output_tokens'] for r in success)}
    snapshots={};issues=[]
    for name in config.get('metrics_urls',{}):
        pair={}
        for phase in ('before','after'):
            meta=result.get('metrics_'+phase,{}).get(name);path=run/(name+'_'+phase+'.prom')
            if not meta or meta.get('status')!=200 or not path.is_file() or file_digest(path)!=meta.get('sha256'):raise KSEOError('metrics原件覆盖/SHA不符')
            pair[phase]=metric_values(path.read_text())
        before,after=pair['before'],pair['after'];deltas={}
        for key,value in expected.items():
            if key not in before or key not in after:issues.append(name+':missing:'+key);continue
            if not finite(before[key]) or not finite(after[key]):issues.append(name+':nonfinite:'+key);continue
            delta=after[key]-before[key];deltas[key]=delta
            if delta<0:issues.append(name+':counter_reset:'+key)
            if known and not math.isclose(delta,value,rel_tol=0,abs_tol=1e-6):issues.append(name+':raw_usage_delta:'+key)
        for key in ('vllm:num_requests_running','vllm:num_requests_waiting'):
            if key not in after:issues.append(name+':drain_metric_missing:'+key)
            elif not finite(after[key]) or after[key]!=0:issues.append(name+':not_drained:'+key)
        snapshots[name]=dict(deltas=deltas,post_running=after.get('vllm:num_requests_running'),post_waiting=after.get('vllm:num_requests_waiting'))
    required={'native','frontend','v1'}
    return dict(complete=required<=set(snapshots) and known and not issues,issues=issues,backend_failure_usage_complete=known,
        expected_success_native_totals=expected,observed=snapshots,
        scope='E2E completed-request counters; PD phase-specific counter maps require their own frozen oracle')

def resource_observation(config,run,result,clock=None):
    """重读NVML及原日志；没有PID/内存归因原件时保持未知。"""
    directory=run/'observation';summary=directory/'summary.json'
    if not summary.is_file():return dict(complete=False,oom=None,process_restarts=None,hangs=None,leaks=None,issues=['resource_observation_missing'])
    saved=read_json(summary);gpu=directory/'gpu.jsonl';fragment=directory/'model_log_fragment.txt'
    if saved.get('schema')=='replay_resource_capture_v1':
        from . import serving_replay_resource_audit as resource_audit,serving_replay_drain as drain_audit
        if clock is None or not config.get('drain_policy'):raise KSEOError('新资源证明缺全轮窗口/排空合同')
        if config['files']['drain_source']['sha256']!=file_digest(Path(drain_audit.__file__)):raise KSEOError('实际排空审计代码未冻结')
        drain=drain_audit.audit(config['drain_policy'],run/'drain',not_before=clock['drained_monotonic'])
        return resource_audit.audit(config,run,result,clock,drain)
    if file_digest(gpu)!=saved['gpu_raw_sha256'] or file_digest(fragment)!=saved['model_log_fragment_sha256']:raise KSEOError('资源原件SHA不符')
    samples=list(rows(gpu));wanted=set(config['observer']['gpu_uuids']);issues=[];peaks={}
    for sample in samples:
        if sample.get('returncode')!=0 or {d['uuid'] for d in sample['devices']}!=wanted:issues.append('gpu_identity_or_query')
        for device in sample['devices']:
            used=device['memory_used_mib']
            if not finite(used) or used<0:raise KSEOError('NVML显存数值无效')
            peaks[device['uuid']]=max(peaks.get(device['uuid'],0),used)
    text=fragment.read_text();oom=len(re.findall(r'OutOfMemoryError|CUDA out of memory',text,re.I))
    errors=re.findall(r'EngineCore[^\n]*(?:died|failed)|illegal memory access|Xid\s+\d+',text,re.I)
    if not samples:issues.append('gpu_samples_missing')
    if errors:issues.append('model_error_patterns')
    return dict(complete=False,oom=oom,process_restarts=None,hangs=None,leaks=None,samples=len(samples),sampled_peak_memory_mib=peaks,
        issues=sorted(set(issues)),model_error_patterns=errors,
        scope='NVML and bounded log fragment only; process continuity, hang and memory/resource-release proofs remain required')

def session_prefixes(plan, proof_path):
    """Bind the independently tokenized adjacent-session LCP to each ordinal."""
    prefixes = []
    previous_by_session = {}
    for item, proof in zip(plan, rows(proof_path), strict=True):
        if (proof['ordinal'], proof['request_id']) != (item['ordinal'], item['request_id']):
            raise KSEOError('缓存理论值的逐请求token证明与当前计划不符')
        previous = previous_by_session.get(item['session'])
        prefix = proof.get('lcp')
        limit = min(previous['input_tokens'], item['input_tokens']) if previous is not None else 0
        if prefix is not None and (type(prefix) is not int or not 0 <= prefix <= limit):
            raise KSEOError('同会话公共前缀长度超出实际输入范围')
        prefixes.append((previous['ordinal'] if previous is not None else None, prefix))
        previous_by_session[item['session']] = item
    return prefixes


def audit(config_path,run,out):
    if out.exists():raise FileExistsError('不覆盖独立整轮审计目录')
    config=read_json(config_path)
    frozen=config.get('files',{}).get('whole_run_auditor_source',{})
    if frozen.get('sha256')!=file_digest(Path(__file__)):raise KSEOError('独立整轮审计器源码未冻结')
    # Shared guards validate only external immutable inputs; all measured
    # protocol/schedule/statistics below are reconstructed from raw files.
    identity,business,binding,plan,parent=load.verify(config)
    if read_json(run/'task.json')!=config or read_json(run/'identity.json')!=identity:raise KSEOError('回放保存合同/身份不符')
    recorded=list(rows(run/'plan.jsonl'))
    if recorded!=plan:raise KSEOError('落盘计划不等于完整冻结索引')
    before={str(p.relative_to(run)):file_digest(p) for p in run.rglob('*') if p.is_file()}
    events=list(rows(run/'events.jsonl'));terminal=list(rows(run/'terminal.jsonl'));unsent=list(rows(run/'unsent.jsonl'));clock=read_json(run/'schedule.json');window=read_json(run/'window.json')
    if any(window[key]!=clock[key] for key in ('origin_monotonic','deadline_monotonic')):raise KSEOError('落盘窗口不一致')
    def raw_loader(record):
        p=local(run,record['path'])
        if file_digest(p)!=record['sha256']:raise KSEOError('原HTTP/SSE文件SHA不符')
        return read_json(p)
    either = business['replay'].get('completion_policy')==REPLAY_EITHER_COMPLETION
    actual,attempts,schedule=ledger(plan,events,terminal,unsent,clock,config,raw_loader,allow_early_completion=either)
    prefixes = session_prefixes(plan, Path(config['files']['per_request_audit']['path'])) if config['workflow']=='day0' else None
    successful_input_tokens = {}
    if {p.resolve() for p in (run/'raw').glob('*.json')}!={local(run,r['raw_file']) for r in terminal}:raise KSEOError('原始HTTP文件有缺失/多余项')
    out.mkdir(parents=True,exist_ok=False);canonical=[];request_issues=[];path=out/'requests.jsonl'
    with closing(sqlite3.connect(Path(config['files']['index']['path']).resolve().as_uri()+'?mode=ro&immutable=1',uri=True)) as db,path.open('x') as stream:
        for ordinal,raw_reference in actual:
            raw=raw_loader(raw_reference)
            record=db.execute('SELECT body,row_sha256 FROM requests WHERE ordinal=?',(ordinal,)).fetchone();encoded=zlib.decompress(record[0])
            if hashlib.sha256(encoded).hexdigest()!=record[1]:raise KSEOError('SQLite当前行字节SHA不符')
            item=json.loads(encoded)
            if (raw.get('request_id')!=attempts[ordinal]['transport_request_id'] or raw.get('payload_sha256')!=digest(item['payload'])
                    or raw.get('planned_output_tokens')!=item['payload']['max_tokens']
                    or attempts[ordinal]['wire_payload_sha256']!=digest({**item['payload'],'stream':True})):raise KSEOError('实际HTTP身份/原预算/payload不符')
            previous=raw['start_monotonic']
            for line in raw.get('sse_lines',[]):
                stamp=line['receive_monotonic']
                if not finite(stamp) or not previous<=stamp<=raw['end_monotonic']:raise KSEOError('原始SSE接收时间无效')
                previous=stamp
            try:
                value=audit_request(item,raw,attempts[ordinal],origin=clock['origin_monotonic'],deadline=clock['deadline_monotonic'],context=business['standard']['context_tokens'],cache_profile=config['cache_profile'])
            except (ValueError,KeyError,TypeError) as error:
                value=dict(id=item['request_id'],status='other_error',http_status=raw.get('http_status'),error_type='MalformedProtocol',
                    audit_issue=str(error),start_seconds=raw['start_monotonic']-clock['origin_monotonic'],end_seconds=raw['end_monotonic']-clock['origin_monotonic'],
                    e2e_seconds=raw['end_monotonic']-raw['start_monotonic'],ttft_seconds=None,input_tokens=item['input_tokens'],
                    input_token_count_basis='independent_dataset_tokenizer_audit_not_backend_usage',output_tokens=None,cache_read_tokens=None,
                    expected_input_tokens=item['input_tokens'],output_budget=item['payload']['max_tokens'],tokenizer_verified=True)
            if value.get('audit_issue'):request_issues.append(dict(ordinal=ordinal,issue=value['audit_issue']))
            if prefixes is not None and value['status']=='success':
                predecessor, prefix = prefixes[ordinal]
                value['theoretical_cache_read_tokens'] = min(
                    prefix, value['input_tokens'], successful_input_tokens.get(predecessor, 0))
                successful_input_tokens[ordinal] = value['input_tokens']
            value['identity']=identity;canonical.append(value);stream.write(json.dumps(value,ensure_ascii=False,separators=(',',':'))+'\n')
    statistics=requests_summary(path,business,expected_identity=identity) if canonical else None
    result=read_json(run/'result.json');native=native_accounting(config,run,result,canonical);resources=resource_observation(config,run,result,clock)
    required_hours=set(range(math.ceil(config['duration_seconds']/3600)))
    hourly=bool(statistics and statistics['hourly_success_threshold_passed']
                and (either or {h['hour'] for h in statistics['hourly_requests']}==required_hours))
    rates=bool(statistics and statistics['success_rate'] is not None and statistics['success_rate']>=business['thresholds']['success_rate'])
    complete_resources=resources['complete'] and all(resources.get(key)==0 for key in ('oom','process_restarts','hangs','leaks'))
    native_failure=any(any(marker in issue for marker in (':counter_reset:',':raw_usage_delta:',':not_drained:')) for issue in native['issues'])
    resource_failure=bool(resources.get('failure_observed') or resources.get('model_error_patterns') or any(resources.get(key) not in (0,None) for key in ('oom','process_restarts','hangs','leaks')))
    failed = native_failure or resource_failure or ((not rates or not hourly) and (statistics is not None or not either))
    complete = bool(statistics) and (either or schedule['coverage_complete']) and native['complete'] and complete_resources
    status = '不通过' if failed else '通过' if complete else '证据不足'
    report=dict(schema='replay_whole_run_audit_v1',kind=config['mode'],role='evaluator',identity=identity,
        raw_evidence_valid=True,status=status,passed=status=='通过',request_audit_issues=request_issues,
        contract_sha256=digest(config),auditor_sha256=file_digest(Path(__file__)),data_binding=binding,parent_binding=parent,
        schedule=schedule,independent_statistics=statistics,native_accounting=native,resource_observation=resources,
        all_planned_requests_accounted=True,concurrency_target_verified=(schedule['peak_inflight']<=config['concurrency'] if either else schedule['peak_inflight']==config['concurrency']),
        load_window_seconds=schedule['load_window_seconds'],monitoring_covered=resources['complete'],
        source_manifest_verified=True,all_trace_requests_accounted=True,
        oom=resources.get('oom'),process_restarts=resources.get('process_restarts'),hangs=resources.get('hangs'),leaks=resources.get('leaks'),
        leak_scope=resources.get('leak_scope'),generic_memory_leaks=resources.get('generic_memory_leaks'),
        requests=dict(path='requests.jsonl',sha256=file_digest(path)),
        production_verdict='证据不足',replay_verdict=status,
        scope='Replay area only; overall production/capability approval requires the full business bundle. Synthetic has no model credit; missing resource dimensions remain unknown')
    after={str(p.relative_to(run)):file_digest(p) for p in run.rglob('*') if p.is_file()}
    if before!=after:raise KSEOError('审计期间原始回放材料变更')
    load.frozen_files(config)
    write_json(out/'source_evidence.json',dict(run=str(run.resolve()),files=before,contract=dict(path=str(config_path.resolve()),sha256=file_digest(config_path))))
    report['evidence']=[dict(path=name,sha256=file_digest(out/name)) for name in ('requests.jsonl','source_evidence.json')]
    write_json(out/'audit.json',report);return report

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);p.add_argument('--run',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    result=audit(a.config,a.run,a.out);print(json.dumps(result,ensure_ascii=False,indent=2));return 0 if result['raw_evidence_valid'] else 2

if __name__=='__main__':raise SystemExit(main())
