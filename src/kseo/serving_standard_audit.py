"""标准持续负载独立审计：重读原HTTP/SSE、窗口和进程资源证明。"""
from pathlib import Path
from collections import Counter
import argparse,gzip,json,math

from .util import KSEOError,digest,file_digest,read_json,write_json
from . import serving_business_load as load
from .serving_business import requests_summary
from .serving_replay_request_audit import audit_request
from .serving_replay_audit import native_accounting,resource_observation


def rows(path):
    with Path(path).open() as stream:
        return [json.loads(line) for line in stream if line.strip()]


def checked(root,record):
    path=(root/record['path']).resolve()
    if not path.is_relative_to(root.resolve()) or file_digest(path)!=record['sha256']:
        raise KSEOError('标准负载原件路径或SHA不符')
    return path


def verify(config):
    frozen=config['files']['whole_run_auditor_source']
    if Path(frozen['path']).resolve()!=Path(__file__).resolve() or frozen['sha256']!=file_digest(Path(__file__)):
        raise KSEOError('标准负载Validator未独立冻结')
    from . import serving_replay_request_audit,serving_replay_audit
    for key,module in (('executor_source',load),('request_auditor_source',serving_replay_request_audit),('resource_router_source',serving_replay_audit)):
        a=config['files'][key]
        if Path(a['path']).resolve()!=Path(module.__file__).resolve() or a['sha256']!=file_digest(Path(module.__file__)):
            raise KSEOError('标准实际采集/独立审计模块未冻结: '+key)
    identity,business,manifest=load.verify(config)
    if config.get('standard_audit_profile')!='raw_protocol_process_window_v2':
        raise KSEOError('需要明确的v2标准负载审计口径')
    if config.get('cache_profile') not in ('vllm_prefix_creation_v1','vllm_automatic_prefix_cache_v1'):
        raise KSEOError('缓存统计profile未冻结')
    if config['mode']=='measured':
        if config['concurrency']!=business['standard']['concurrency'] or config['duration_seconds']<900:
            raise KSEOError('真实标准负载须匹配冻结业务并发且持续至少900秒')
        proof=read_json(Path(config['files']['tokenizer_audit']['path']))
        files=read_json(Path(config['files']['model_manifest']['path']))['files']
        model_files={p['path']:p['sha256'] for p in files}
        if (config['files']['model_manifest']['sha256']!=identity['model_revision']
                or proof.get('role')!='evaluator' or proof.get('kind')!='synthetic_payload_validation_not_model_measurement'
                or proof.get('passed') is not True or proof.get('payload_sha256')!=config['files']['payloads']['sha256']
                or proof.get('manifest_sha256')!=config['files']['payload_manifest']['sha256']
                or proof.get('requests')!=manifest['requests']
                or proof.get('actual_input_tokens')!=100000 or proof.get('output_budget_tokens')!=768
                or any(model_files.get(k)!=v for k,v in manifest['tokenizer_files'].items())):
            raise KSEOError('标准payload全量tokenizer证明与当前模型不一致')
    return identity,business,manifest


def audit(config_path,run,out):
    run=Path(run).resolve();out=Path(out).resolve()
    if out.exists() or out.is_relative_to(run):raise KSEOError('独立结果不得覆盖或写入原始运行')
    config=read_json(Path(config_path));identity,business,manifest=verify(config)
    if read_json(run/'task.json')!=config:raise KSEOError('原运行未绑定冻结标准负载合同')
    initial={str(p.relative_to(run)):file_digest(p) for p in sorted(run.rglob('*')) if p.is_file()}
    result=read_json(run/'result.json')
    if result['identity']!=identity or result['contract_sha256']!=digest(config):raise KSEOError('标准运行身份不符')
    origin=result['origin_monotonic'];deadline=result['deadline_monotonic'];end=result['finished_monotonic'];closed=result['observed_window_close_monotonic']
    if (any(type(n) not in (int,float) or not math.isfinite(n) for n in (origin,deadline,end,closed))
            or not math.isclose(deadline-origin,config['duration_seconds'],abs_tol=1e-6,rel_tol=0)
            or not origin<=deadline<=closed<=end):raise KSEOError('标准负载窗口或自然排空时序不符')
    with gzip.open(config['files']['payloads']['path'],'rt') as stream:pool=[json.loads(line) for line in stream if line.strip()]
    if len(pool)!=manifest['requests'] or len({r['request_id'] for r in pool})!=len(pool):raise KSEOError('标准源pool不完整')
    terminal=rows(run/'requests.jsonl');posted=[];ordinals=set();ids=set();raw_paths=set();issues=[]
    reuse=config.get('payload_reuse','none')=='cycle_original_pool_with_unique_ids_v1'
    for c in terminal:
        ordinal=c['ordinal'];index=c['source_pool_index']
        if (type(ordinal) is not int or ordinal<0 or ordinal in ordinals or type(index) is not int
                or index!=ordinal%len(pool) or not reuse and ordinal>=len(pool)
                or c['id'] in ids or c['identity']!=identity or c['source_request_id']!=pool[index]['request_id']):
            raise KSEOError('标准请求、pool索引或版本身份不唯一/不符')
        ordinals.add(ordinal);ids.add(c['id']);source=pool[index]
        path=checked(run,dict(path=c['raw_file'],sha256=c['raw_sha256']));raw_paths.add(path);raw=read_json(path)
        if raw['request_id']!=c['id'] or not reuse and c['id']!=source['request_id']:
            raise KSEOError('实际HTTP请求ID与源pool映射不符')
        if (raw.get('payload_sha256')!=digest(source['payload']) or raw.get('planned_output_tokens')!=source['payload']['max_tokens']
                or c.get('payload_sha256')!=digest(source['payload']) or c.get('prompt_tokens_sha256')!=source['prompt_tokens_sha256']):
            raise KSEOError('标准请求原payload或输出预算发生改变')
        call=raw.get('client_call_monotonic')
        if type(call) not in (int,float) or not raw['start_monotonic']<=call<deadline or call>raw['end_monotonic']:
            raise KSEOError('实际HTTP操作在截止之后开始或缺独立时刻')
        row={**source,'request_id':c['id'],'source_profile':dict(session=c['id'],replay_offset_seconds=0)}
        dispatch=dict(source_request_id=c['id'],source_session=c['id'],transport_request_id=c['id'],monotonic=raw['start_monotonic'],wire_payload_sha256=digest({**source['payload'],'stream':True}))
        try:
            canonical=audit_request(row,raw,dispatch,origin=origin,deadline=deadline,context=business['standard']['context_tokens'],cache_profile=config['cache_profile'])
        except (ValueError,KeyError,TypeError) as error:
            canonical=dict(id=c['id'],status='other_error',http_status=raw.get('http_status'),start_seconds=raw['start_monotonic']-origin,end_seconds=raw['end_monotonic']-origin,e2e_seconds=raw['end_monotonic']-raw['start_monotonic'],input_tokens=source['input_tokens'],output_tokens=None,cache_read_tokens=None,output_budget=source['payload']['max_tokens'],tokenizer_verified=True)
            issues.append(dict(id=c['id'],error_type=type(error).__name__,error=str(error)))
        canonical['identity']=identity;canonical['raw_file']=str(path);canonical['raw_sha256']=file_digest(path)
        canonical.update(source_request_id=source['request_id'],source_pool_index=index,ordinal=ordinal)
        posted.append(canonical)
    not_sent=[]
    for p in sorted((run/'raw_not_sent').glob('*.json')):
        n=read_json(p);ordinal=n['ordinal'];raw=n['raw'];index=n['source_pool_index']
        if (ordinal in ordinals or type(ordinal) is not int or ordinal<0 or index!=ordinal%len(pool)
                or n['source_request_id']!=pool[index]['request_id'] or raw.get('dispatch_not_started') is not True
                or raw.get('http_status') is not None or raw.get('client_call_monotonic') is not None
                or raw.get('sse_lines') or raw['end_monotonic']<deadline
                or raw.get('payload_sha256')!=digest(pool[index]['payload']) or raw.get('planned_output_tokens')!=pool[index]['payload']['max_tokens']):raise KSEOError('未发送请求缺原始截止证明或出现真实HTTP')
        ordinals.add(ordinal);not_sent.append(ordinal)
    if ordinals!=set(range(len(ordinals))) or not posted or raw_paths!={p.resolve() for p in (run/'raw').glob('*.json')}:
        raise KSEOError('标准意图序号或完整原HTTP覆盖有缺失/多余项')
    if any(r['end_seconds']>end-origin or r['start_seconds']<0 for r in posted):raise KSEOError('实际HTTP越过已声明自然排空')
    out.mkdir(parents=True);canonical_path=out/'requests.jsonl'
    with canonical_path.open('x') as stream:
        for row in sorted(posted,key=lambda r:r['ordinal']):stream.write(json.dumps(row,ensure_ascii=False,separators=(',',':'))+'\n')
    summary=requests_summary(canonical_path,business,standard=True,expected_identity=identity)
    clock=dict(origin_monotonic=origin,deadline_monotonic=deadline,drained_monotonic=end)
    native=native_accounting(config,run,result,posted)
    physical=resource_observation(config,run,result,clock)
    if summary['peak_inflight']>config['concurrency']:raise KSEOError('实际HTTP并发超过冻结上限')
    immutable=initial=={str(p.relative_to(run)):file_digest(p) for p in sorted(run.rglob('*')) if p.is_file()}
    if not immutable:raise KSEOError('独立审计期间原始标准负载文件发生变化')
    concurrency=summary['peak_inflight']==config['concurrency']
    integrity=not issues
    status=('不通过' if not summary['thresholds_passed'] or not concurrency or physical.get('failure_observed') or issues else
            '通过' if native['complete'] and physical['complete'] else '证据不足')
    evidence=[dict(path=str(run/name),sha256=h) for name,h in initial.items()]
    receipt=dict(schema='service_standard_audit_v2',kind=config['mode'],role='evaluator',identity=identity,raw_evidence_valid=True,protocol_evidence_valid=integrity,request_audit_issues=issues,status=status,passed=status=='通过',thresholds_passed=summary['thresholds_passed'],contract_sha256=digest(config),auditor_sha256=file_digest(Path(__file__)),load_window_seconds=deadline-origin,concurrency_target_verified=concurrency,monitoring_covered=physical['complete'],native_accounting=native,resource_observation=physical,independent_statistics=summary,requests=dict(path=str(canonical_path),sha256=file_digest(canonical_path)),all_source_attempts_accounted=True,actual_http_requests=len(posted),not_dispatched_at_deadline=len(not_sent),payload_reuse_policy=config.get('payload_reuse','none'),evidence=evidence,production_verdict='证据不足',scope='Original standard payloads, HTTP/SSE and actual client-call deadline; full process/GPU/native drain proof. Area verdict only, no platform approval.')
    write_json(out/'audit.json',receipt);return receipt


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);p.add_argument('--run',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();r=audit(a.config,a.run,a.out);print(json.dumps(dict(status=r['status'],actual_http_requests=r['actual_http_requests'],production_verdict='证据不足'),ensure_ascii=False),flush=True)
if __name__=='__main__':main()
