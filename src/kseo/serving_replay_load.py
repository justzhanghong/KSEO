"""冻结源画像/独立数据审计驱动的Messages回放；不启动模型，不改网关。"""
from __future__ import annotations
import argparse
from collections import Counter
from contextlib import closing
import datetime as dt
import gzip
from zoneinfo import ZoneInfo
import json
import hashlib
import math
import os
from pathlib import Path
import sqlite3
import threading
import time
import zlib

from . import serving_messages,serving_messages_measure,serving_replay_scheduler,serving_replay_request_audit,serving_replay_data_audit,serving_replay_drain
from .serving_business import validate_contract as validate_business
from .serving_business import REPLAY_EITHER_COMPLETION
from .serving_business_load import MailboxObserver,capture_metrics,process_live
from .util import KSEOError,digest,file_digest,read_json,write_json


def pointer(value,path):
    if not isinstance(path,list) or not path or any(not isinstance(k,str) or not k for k in path):raise KSEOError('父状态绑定须明确给JSON字段路径')
    for key in path:value=value[key]
    return value


def frozen_files(config):
    for name,record in config['files'].items():
        path=Path(record['path'])
        if not path.is_absolute() or not path.is_file() or file_digest(path)!=record['sha256']:raise KSEOError('回放冻结文件变更: '+name)
    modules={'executor_source':Path(__file__),'scheduler_source':Path(serving_replay_scheduler.__file__),
        'collector_source':Path(serving_messages_measure.__file__),'request_auditor_source':Path(serving_replay_request_audit.__file__),
        'data_auditor_source':Path(serving_replay_data_audit.__file__),'messages_conversion_source':Path(serving_messages.__file__)}
    for name,path in modules.items():
        if config['files'].get(name,{}).get('sha256')!=file_digest(path):raise KSEOError('实际执行源码与冻结身份不符: '+name)


def api_evidence_files(api_directory):
    """完整协议证据清单；仅排除真实客户端的私有配置和临时目录。"""
    root=Path(api_directory).resolve()
    def failed(error):
        raise KSEOError('无法枚举API协议证据: '+str(error)) from error
    paths=[]
    for folder,dirs,files in os.walk(root,topdown=True,onerror=failed,followlinks=False):
        base=Path(folder);parts=base.relative_to(root).parts
        if len(parts)==3 and parts[0]=='clients':
            dirs[:]=[name for name in dirs if name not in ('config','tmp')]
        for name in dirs+files:
            path=base/name
            if path.is_symlink():raise KSEOError('API协议证据不能含符号链接')
        paths.extend(base/name for name in files)
    return sorted(paths)


def parent_binding(config,identity):
    """独立父状态与当前API/进程共同绑定；不从READY字符串推断存活。"""
    files=config['files'];task=read_json(Path(files['parent_task']['path']));snapshot=read_json(Path(files['parent_state_snapshot']['path']))
    proof=read_json(Path(files['parent_process_snapshot']['path']));binding=config['parent_binding']
    expected_hash=files['parent_task']['sha256'] if binding['task_hash_method']=='file_sha256' else digest(task) if binding['task_hash_method']=='canonical_sha256' else None
    if expected_hash is None or pointer(snapshot,binding['task_hash_path'])!=expected_hash:raise KSEOError('父状态未绑定此任务合同')
    runtime=pointer(snapshot,binding['runtime_path']);run_id=pointer(snapshot,binding['run_id_path'])
    if task['workflow'] not in ('day0','best') or task.get('execution_phase','full')!='full':raise KSEOError('三小时回放仅Day0上线结论或Best最终阶段')
    if config['workflow']!=task['workflow'] or identity.get('workflow')!=task['workflow'] or identity.get('parent_run_id')!=run_id:raise KSEOError('回放与父Workflow身份不符')
    for name in ('model_revision','source_sha256','image'):
        if identity.get(name)!=task['inputs'][name]:raise KSEOError('回放运行版本不属于父部署: '+name)
    for name in ('deployment_id','image','gpu_uuids','effective_config_sha256'):
        if not runtime.get(name) or runtime[name]!=identity.get(name):raise KSEOError('父部署runtime与交付身份不符: '+name)
    if (len(set(identity['gpu_uuids']))!=config['gpu_count'] or runtime['active_gpu_count']!=config['gpu_count']
            or config['endpoint'].rstrip('/')!=runtime['endpoint'].rsplit('/v1/',1)[0]+'/v1/messages'):
        raise KSEOError('回放入口/GPU分母与父部署不符')
    if any(config['parent_process'][key]!=proof[key] for key in ('pid','start_ticks')) or not process_live(proof):raise KSEOError('父控制进程已结束或PID/start不符')
    api_path=Path(files['parent_api_result']['path']);api=read_json(api_path);api_directory=Path(config['api_directory']).resolve()
    if api_path.resolve()!=api_directory/'result.json' or api.get('kind')!='measured' or api.get('passed') is not True:raise KSEOError('需要同部署真实API原始验收')
    if api['identity'].get('run_id')!=run_id or any(api['identity'].get(k)!=identity[k] for k in ('model_revision','source_sha256','image')):raise KSEOError('API记录来自不同父任务/运行版本')
    evidence=read_json(Path(files['api_evidence_manifest']['path']))['files']
    actual={str(p.relative_to(api_directory)) for p in api_evidence_files(api_directory)}
    if set(evidence)!=actual:raise KSEOError('API原始证据覆盖不完整')
    for name,expected in evidence.items():
        path=(api_directory/name).resolve()
        if not path.is_relative_to(api_directory) or file_digest(path)!=expected:raise KSEOError('API原始材料SHA不符')
    api_contract=read_json(api_directory/'api_contract.json')
    if api_contract.get('context_length')!=read_json(Path(files['business_contract']['path']))['standard']['context_tokens']:raise KSEOError('API与业务上下文合同不一致')
    if api_contract.get('input_scope','full')!='full' or api_contract.get('context_budget_policy')!='reject_without_clipping_v1':raise KSEOError('回放前需要保留原预算的完整API验收')
    from .serving_acceptance import audit_api
    if not audit_api(api_directory)['passed']:raise KSEOError('父API原始证据独立复算未通过')
    if task['workflow']=='best':
        selected=read_json(Path(files['search_selection']['path']))
        if (runtime.get('candidate_id')!=selected['candidate_id'] or runtime.get('platform_config_sha256')!=selected['platform_sha256']):raise KSEOError('Best回放不是已选最终配置')
    return dict(parent_run_id=run_id,deployment_id=runtime['deployment_id'],api_result_sha256=file_digest(api_path),parent_process_live=True)


def data_binding(config):
    files=config['files'];manifest=Path(files['dataset_manifest']['path']);source=Path(files['source_manifest']['path']);index=Path(files['index']['path']);receipt=Path(files['index_receipt']['path'])
    if receipt.parent/'requests.sqlite'!=index or receipt.name!='index_receipt.json':raise KSEOError('需明确绑定可重建索引及收据')
    binding,source_rows=serving_replay_data_audit.verify_index(manifest,source,receipt.parent)
    del source_rows
    certificate=read_json(Path(files['dataset_audit']['path']));proof=Path(files['per_request_audit']['path'])
    if certificate.get('passed') is not True or certificate.get('verified_requests')!=binding['requests']:raise KSEOError('缺完整独立tokenizer审计')
    if any(certificate.get(key)!=value for key,value in binding.items()):raise KSEOError('数据审计证书不属于此源画像/索引/完整shards')
    if (certificate.get('per_request_audit_sha256')!=file_digest(proof)
            or certificate.get('independent_auditor_sha256')!=files['data_auditor_source']['sha256']):raise KSEOError('逐请求token证明或审计器身份不符')
    if config['mode']=='measured' and certificate.get('kind')!='independent_full_cpu_tokenizer_audit_not_model_measurement':raise KSEOError('实测拒绝synthetic fixture数据证书')
    plan=[];counts=0
    with closing(sqlite3.connect(index.resolve().as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        cursor=db.execute('SELECT ordinal,request_id,session,scheduled_seconds,input_tokens,output_budget,payload_sha256,prompt_sha256 FROM requests ORDER BY ordinal')
        with proof.open() as stream:
            for line in stream:
                token=json.loads(line);record=cursor.fetchone()
                if record is None or (token['ordinal'],token['request_id'],token['input_tokens'],token['output_budget'],token['payload_sha256'],token['prompt_tokens_sha256'])!=(record[0],record[1],record[4],record[5],record[6],record[7]):raise KSEOError('逐请求token证明与索引不符')
                plan.append(dict(ordinal=record[0],request_id=record[1],session=record[2],scheduled_seconds=record[3],input_tokens=record[4],output_budget=record[5],payload_sha256=record[6],prompt_sha256=record[7]));counts+=1
        if cursor.fetchone() is not None or counts!=binding['requests']:raise KSEOError('tokenizer证书缺请求或重复请求')
    return binding,plan


def verify_source_selection(config,source,requests):
    """从完整小时排名独立重选8峰时；用冻结cutoff核对最近15个周一至周五。"""
    path=Path(config['files']['source_selection']['path']);selection=read_json(path)
    if file_digest(path)!=source['source_selection_sha256']:raise KSEOError('源峰时选择记录SHA不符')
    zone=ZoneInfo(source['source_timezone']);cutoff_raw=dt.datetime.fromisoformat(source['source_cutoff_utc'])
    if cutoff_raw.tzinfo is None:raise KSEOError('源cutoff必须包含时区')
    cutoff=cutoff_raw.astimezone(zone)
    expected=[];day=cutoff.date()
    while len(expected)<15:
        if day.weekday()<5:expected.append(day.isoformat())
        day-=dt.timedelta(days=1)
    expected.reverse()
    if (source['source_window_workdays']!=expected or selection['workdays']!=expected
            or selection['timezone']!=source['source_timezone'] or selection['cutoff_utc']!=source['source_cutoff_utc']
            or selection.get('request_stage')!='client_request' or selection.get('model_filter') is not None):raise KSEOError('源工作日/时区/计数范围不符')
    ranking=selection['hour_ranking'];identifiers=set()
    for hour in ranking:
        stamp=dt.datetime.strptime(hour['_id'],'%Y-%m-%dT%H:%M:%S%z')
        if (type(hour['count']) is not int or hour['count']<1 or hour['_id'] in identifiers
                or stamp.minute!=0 or stamp.second!=0 or stamp.microsecond!=0
                or stamp.utcoffset()!=stamp.astimezone(zone).utcoffset() or stamp.astimezone(zone).date().isoformat() not in expected
                or stamp>=cutoff):raise KSEOError('完整小时排名数据不合法')
        identifiers.add(hour['_id'])
    chosen=sorted(ranking,key=lambda h:(-h['count'],h['_id']))[:8]
    if (len(chosen)!=8 or selection['selected_eight']!=chosen
            or selection['total_request_documents']!=sum(h['count'] for h in ranking)
            or [(h['hour'],h['requests']) for h in source['selected_hours_chronological']]!=[(h['_id'],h['count']) for h in sorted(chosen,key=lambda h:h['_id'])]
            or sum(h['count'] for h in chosen)!=requests):raise KSEOError('不是完整排名中的请求最多8小时')
    manifest_path=Path(config['files']['source_manifest']['path']);profile=serving_replay_data_audit.confined(manifest_path.parent,source['profile_file'])
    if file_digest(profile)!=source['source_profile_sha256']:raise KSEOError('源画像字节变更')
    counts=Counter()
    with gzip.open(profile,'rt') as stream:
        for line in stream:
            row=json.loads(line);hour=row['source_hour_index'];offset=row['source_offset_seconds'];replay=row['replay_offset_seconds']
            if (type(hour) is not int or not 0<=hour<8 or type(offset) not in (int,float)
                    or not hour*3600<=offset<(hour+1)*3600 or type(replay) not in (int,float)
                    or not math.isclose(replay,offset*3/8,abs_tol=1e-9,rel_tol=1e-12)):raise KSEOError('源到达偏移未按8小时拼接/3小时压缩')
            counts[hour]+=1
    if [counts[i] for i in range(8)]!=[h['requests'] for h in source['selected_hours_chronological']]:raise KSEOError('逐小时请求覆盖不符')
    return dict(workdays=15,ranked_hours=len(ranking),selected_hours=8,requests=requests,source_selection_sha256=file_digest(path))


def verify(config):
    if config.get('schema')!='service_replay_load_v1' or config.get('mode') not in ('measured','synthetic'):raise KSEOError('需要显式service_replay_load_v1及mode')
    for key in ('concurrency','request_timeout_seconds','gpu_count'):
        if type(config.get(key)) is not int or config[key]<1:raise KSEOError('回放参数无效: '+key)
    duration=config.get('duration_seconds')
    if type(duration) not in (int,float) or not math.isfinite(duration) or duration<=0:raise KSEOError('无效回放窗口')
    if not config['endpoint'].rstrip('/').endswith('/v1/messages'):raise KSEOError('回放必须使用Messages服务入口')
    frozen_files(config);identity=read_json(Path(config['files']['identity']['path']));business=validate_business(read_json(Path(config['files']['business_contract']['path'])))
    binding,plan=data_binding(config);source=read_json(Path(config['files']['source_manifest']['path']))
    if any(r['scheduled_seconds']>=duration for r in plan):raise KSEOError('源计划到达时间越过冻结负载窗口')
    if read_json(Path(config['files']['index_receipt']['path']))['native_context_length']!=business['standard']['context_tokens']:raise KSEOError('目标数据与业务原生上下文不一致')
    parent=None
    if config['mode']=='measured':
        replay=business['replay']
        if config['concurrency']!=replay['concurrency'] or duration!=10800 or replay['seconds']!=10800:raise KSEOError('真实回放须匹配冻结业务并发、固定10800秒')
        if (source.get('source_timezone')!=replay['timezone'] or len(source.get('source_window_workdays',[]))!=15
                or len(source.get('selected_hours_chronological',[]))!=8 or source.get('source_span_seconds')!=28800
                or source.get('replay_seconds')!=10800 or source.get('replay_concurrency')!=replay['concurrency']
                or sum(h['requests'] for h in source['selected_hours_chronological'])!=binding['requests']):raise KSEOError('需要冻结最近15工作日/8峰小时完整源画像')
        if not config.get('observer') or not {'native','frontend','v1'}<=set(config.get('metrics_urls',{})):raise KSEOError('真实回放需要独立资源和原生/双入口metrics快照')
        binding['source_selection_verified']=verify_source_selection(config,source,binding['requests'])
        model_asset=config['files']['model_manifest']
        if model_asset['sha256']!=identity['model_revision']:raise KSEOError('模型清单与父模型revision不符')
        model_files={row['path']:row['sha256'] for row in read_json(Path(model_asset['path']))['files']}
        certificate=read_json(Path(config['files']['dataset_audit']['path']))
        if set(certificate.get('tokenizer_files',{}))!={'tokenizer.json','tokenizer_config.json','chat_template.jinja','config.json'} or any(model_files.get(name)!=sha for name,sha in certificate['tokenizer_files'].items()):raise KSEOError('目标tokenizer证书与实际模型revision不符')
        if certificate.get('messages_conversion_sha256')!=config['files']['messages_conversion_source']['sha256']:raise KSEOError('tokenizer审计与当前Messages模板转换不一致')
        parent=parent_binding(config,identity)
        if config.get('cache_profile') not in ('vllm_automatic_prefix_cache_v1','vllm_prefix_creation_v1'):raise KSEOError('真实回放必须冻结实际缓存计量profile')
        if config['files'].get('drain_source',{}).get('sha256')!=file_digest(Path(serving_replay_drain.__file__)):raise KSEOError('实际排空工具源码未冻结')
        serving_replay_drain.validate(config['drain_policy'],config,read_json(Path(config['files']['parent_task']['path'])))
        scope=read_json(Path(config['files']['resource_contract']['path']))
        if ({scope['host']+':'+gpu for gpu in scope['gpu_uuids']}!=set(identity['gpu_uuids'])
                or scope['owner']!=config['observer']['owner'] or scope['observer_source_sha256']!=config['files']['observer_source']['sha256']
                or any(scope['identity'].get(key)!=identity.get(key) for key in ('deployment_id','model_revision','source_sha256','image','effective_config_sha256','gpu_uuids'))):raise KSEOError('资源合同未覆盖当前完整部署；多机需逐节点聚合审计')
    return identity,business,binding,plan,parent


def run(config_path,out):
    if out.exists():raise FileExistsError('不覆盖已有回放目录: '+str(out))
    config=read_json(config_path);identity,business,binding,plan,parent=verify(config)
    out.mkdir(parents=True,exist_ok=False);write_json(out/'task.json',config);write_json(out/'identity.json',identity)
    for name in ('raw','raw_not_sent'): (out/name).mkdir()
    with (out/'plan.jsonl').open('x') as stream:
        for row in plan:stream.write(json.dumps(row,sort_keys=True,separators=(',',':'))+'\n')
    tls=threading.local();connections=[];lock=threading.RLock();wire={};completed=0;origin=None;deadline=None
    observer=MailboxObserver(config['observer'],out/'observation') if config.get('observer') else None
    result=dict(schema='service_replay_result_v1',kind=config['mode'],identity=identity,contract_sha256=digest(config),status='PREPARING',data_binding=binding,parent_binding=parent,
        configured_concurrency=config['concurrency'],requested_window_seconds=config['duration_seconds'],production_verdict='证据不足',independent_whole_run_audit='pending',http_request_phase_started=False)
    write_json(out/'result.json',result)
    def append(name,value):
        with lock:
            with (out/name).open('a') as stream:stream.write(json.dumps(value,ensure_ascii=False,separators=(',',':'))+'\n');stream.flush()
    def load(meta):
        if not hasattr(tls,'db'):
            tls.db=sqlite3.connect(Path(config['files']['index']['path']).resolve().as_uri()+'?mode=ro&immutable=1',uri=True,check_same_thread=False)
            with lock:connections.append(tls.db)
        record=tls.db.execute('SELECT body,row_sha256 FROM requests WHERE ordinal=?',(meta['ordinal'],)).fetchone();encoded=zlib.decompress(record[0])
        if hashlib.sha256(encoded).hexdigest()!=record[1]:raise KSEOError('索引payload字节变更')
        row=json.loads(encoded)
        if row['request_id']!=meta['request_id'] or digest(row['payload'])!=meta['payload_sha256'] or row['input_tokens']!=meta['input_tokens']:raise KSEOError('当前payload与完整索引证明不符')
        with lock:wire[meta['ordinal']]=digest({**row['payload'],'stream':True})
        return row
    def event(value):
        nonlocal origin,deadline
        value={**value,'wire_payload_sha256':wire[value['ordinal']]}
        with lock:
            if origin is None:
                origin=value['origin_monotonic'];deadline=value['deadline_monotonic']
                write_json(out/'window.json',dict(origin_monotonic=origin,deadline_monotonic=deadline))
            append('events.jsonl',value)
    def post(row,transport,not_after):
        record=serving_messages_measure.measure_messages({**row,'request_id':transport},config['endpoint'],timeout=config['request_timeout_seconds'],deadline_monotonic=not_after)
        if record.get('dispatch_not_started') is True:
            path=out/'raw_not_sent'/(str(row['ordinal']).zfill(6)+'.json');write_json(path,record)
            return dict(dispatch_not_started=True,raw_not_sent=dict(path=str(path.relative_to(out)),sha256=file_digest(path)))
        return record
    def terminal(value):
        nonlocal completed
        raw_path=out/'raw'/(str(value['ordinal']).zfill(6)+'.json');write_json(raw_path,value['response'])
        append('terminal.jsonl',{key:val for key,val in value.items() if key!='response'}|dict(raw_file=str(raw_path.relative_to(out)),raw_sha256=file_digest(raw_path)))
        with lock:
            completed+=1
            if completed%100==0:write_json(out/'progress.json',dict(completed=completed,planned=len(plan),elapsed_seconds=time.perf_counter()-origin))
    error=None;before={};after={}
    try:
        if observer:
            result['observer_start']=observer.start();result['observer_start']['controller_ready_monotonic']=time.perf_counter()
            write_json(out/'observation/controller_start.json',result['observer_start'])
            if config['mode']=='measured':
                from .serving_replay_resource_audit import audit_initial
                result['initial_resource_verification']=audit_initial(config,out/'observation')
        for name,url in config.get('metrics_urls',{}).items():before[name]=capture_metrics(url,out/(name+'_before.prom'))
        result.update(status='RUNNING',started_wall=time.time(),http_request_phase_started=True);write_json(out/'result.json',result)
        schedule=serving_replay_scheduler.run(plan,concurrency=config['concurrency'],duration_seconds=config['duration_seconds'],load_payload=load,post=post,emit_event=event,emit_result=terminal,
            allow_early_completion=business['replay'].get('completion_policy')==REPLAY_EITHER_COMPLETION)
        write_json(out/'schedule.json',schedule)
        with (out/'unsent.jsonl').open('x') as stream:
            for row in schedule['unsent']:stream.write(json.dumps(row,sort_keys=True,separators=(',',':'))+'\n')
        result.update(schedule={key:value for key,value in schedule.items() if key!='unsent'},coverage_complete=schedule['coverage_complete'],unattempted_requests=len(schedule['unsent']))
        if config.get('drain_policy'):result['drain']=serving_replay_drain.capture(config['drain_policy'],out/'drain')
        for name,url in config.get('metrics_urls',{}).items():after[name]=capture_metrics(url,out/(name+'_after.prom'))
    except BaseException as exc:error=exc;result.update(error_type=type(exc).__name__,error=str(exc))
    finally:
        for db in connections:db.close()
        if observer:
            try:
                stop_requested=time.perf_counter();result['observation']=observer.stop()
                write_json(out/'observation/controller_stop.json',dict(command=observer.key,controller_stop_requested_monotonic=stop_requested,summary_sha256=file_digest(out/'observation/summary.json')))
            except BaseException as exc:
                result['observer_stop_error']=type(exc).__name__
                if error is None:error=exc
        result.update(completed_raw_requests=completed,metrics_before=before,metrics_after=after)
        result['parent_process_verified_after']=process_live(config['parent_process']) if config.get('parent_process') else None
        try:frozen_files(config)
        except BaseException as exc:
            result['frozen_files_after_error']=str(exc)
            if error is None:error=exc
        recorded_schedule = result.get('schedule', {})
        ended = recorded_schedule.get('completion_reason') in ('all_requests_completed', 'deadline_reached')
        parent_live = config['mode'] == 'synthetic' or result['parent_process_verified_after'] is True
        result['execution_completed'] = bool(error is None and ended and recorded_schedule['complete_evidence'] and parent_live)
        result['status']='COMPLETED' if result['execution_completed'] else 'INCOMPLETE'
        result.update(production_verdict='证据不足',independent_whole_run_audit='required; executor does not issue acceptance',retries=0)
        write_json(out/'result.json',result)
    if error is not None:raise error
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--config',type=Path,required=True);parser.add_argument('--out',type=Path,required=True);args=parser.parse_args()
    result=run(args.config,args.out);print(json.dumps(result,ensure_ascii=False,indent=2));return 0 if result['execution_completed'] else 2

if __name__=='__main__':raise SystemExit(main())
