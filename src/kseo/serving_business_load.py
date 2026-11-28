"""冻结合同驱动的持续Messages负载；复用已验收流式采集，不启动或修改模型。"""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
import os
from pathlib import Path
import threading
import time
import urllib.request
import uuid

from .serving_business import requests_summary, validate_contract as validate_business
from .serving_messages_measure import measure_messages
from .util import KSEOError, digest, file_digest, read_json, write_json

def process_live(record):
    try:
        fields=Path('/proc',str(record['pid']),'stat').read_text().rsplit(') ',1)[1].split()
        return fields[19]==str(record['start_ticks']) and fields[0]!='Z'
    except (OSError,KeyError):return False

def verify(config):
    if config.get('schema')!='service_duration_load_v1' or config.get('mode') not in ('measured','synthetic'):
        raise KSEOError('需要显式持续负载合同及测量类型')
    for key in ['concurrency','duration_seconds','request_timeout_seconds','gpu_count']:
        if type(config.get(key)) is not int or config[key]<1:raise KSEOError('负载参数无效: '+key)
    for name,record in config['files'].items():
        if not Path(record['path']).is_absolute() or file_digest(Path(record['path']))!=record['sha256']:
            raise KSEOError('持续负载冻结资产不符: '+name)
    if config.get('payload_reuse','none') not in ('none','cycle_original_pool_with_unique_ids_v1'):
        raise KSEOError('未知标准负载pool复用策略')
    identity=read_json(Path(config['files']['identity']['path']))
    business=validate_business(read_json(Path(config['files']['business_contract']['path'])))
    manifest=read_json(Path(config['files']['payload_manifest']['path']))
    if manifest.get('tokenizer_verified') is not True or file_digest(Path(config['files']['payloads']['path']))!=manifest['payload_sha256']:
        raise KSEOError('实际tokenizer或负载摘要尚未验证')
    if config['mode']=='measured':
        if not process_live(config['parent_process']) or not config.get('observer'):
            raise KSEOError('实测需要当前存活的父部署归属及独立资源监控')
        if config['concurrency']!=business['standard']['concurrency'] or config['duration_seconds']<business['standard']['steady_seconds']:
            raise KSEOError('标准负载并发/时长与业务合同不符')
        if manifest['input_tokens']!=business['standard']['input_tokens'] or manifest['output_tokens']!=business['standard']['output_tokens']:
            raise KSEOError('标准输入/输出与业务合同不符')
        if len(identity['gpu_uuids'])!=config['gpu_count']:raise KSEOError('GPU分母与父部署不符')
    if not config['endpoint'].rstrip('/').endswith('/v1/messages'):
        raise KSEOError('标准负载必须经过本部署Messages入口')
    if config.get('drain_policy'):
        from .serving_replay_drain import validate
        validate(config['drain_policy'],config,read_json(Path(config['files']['parent_task']['path'])))
    if config['mode']=='measured' and config.get('standard_audit_profile')=='raw_protocol_process_window_v2':
        from .serving_replay_load import parent_binding
        parent_binding(config,identity)
        if not config.get('drain_policy') or 'resource_contract' not in config['files']:
            raise KSEOError('v2标准负载需要原始进程/GPU窗口及排空合同')
    return identity,business,manifest

class MailboxObserver:
    def __init__(self,config,directory):
        self.config=config;self.directory=directory;self.box=Path(config['mailbox'])
        worker=read_json(self.box/'worker.json')
        if worker['owner']!=config['owner']:raise KSEOError('资源监控mailbox归属不符')
        self.key='command-business-observe-'+uuid.uuid4().hex
    def start(self):
        self.directory.mkdir(parents=True,exist_ok=False)
        argv=self.config['argv']+['--out',str(self.directory),'--stop-file',str(self.directory/'stop.request'),
            '--devices',','.join(self.config['gpu_uuids']),'--model-log',self.config['model_log']]
        path=self.box/(self.key+'.json')
        if path.exists():raise KSEOError('不得覆盖资源监控命令')
        write_json(path,dict(owner=self.config['owner'],argv=argv,env=self.config.get('env',{})))
        self.wait(lambda:(self.directory/'ready.json').exists(),120)
        return dict(command=self.key,request_sha256=file_digest(path),ready_sha256=file_digest(self.directory/'ready.json'))
    def wait(self,predicate,timeout):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            status_path=self.box/(self.key+'.status.json')
            if predicate():return
            if status_path.exists() and read_json(status_path)['status'] in ('FAILED','REJECTED'):
                raise KSEOError('资源监控命令失败；保留原命令和状态')
            time.sleep(.2)
        raise KSEOError('资源监控观测超时；原命令状态保留，不自动重启')
    def stop(self):
        (self.directory/'stop.request').touch()
        self.wait(lambda:(self.directory/'summary.json').exists(),120)
        self.wait(lambda:read_json(self.box/(self.key+'.status.json'))['status']=='COMPLETED',120)
        return read_json(self.directory/'summary.json')

def capture_metrics(url,path):
    started=time.perf_counter()
    with urllib.request.urlopen(url,timeout=30) as response:
        content=response.read();status=response.status
    path.write_bytes(content)
    return dict(status=status,start_monotonic=started,end_monotonic=time.perf_counter(),sha256=file_digest(path))

def normalized(row,record,identity,origin,raw_relative,raw_sha):
    status='success' if record['status']=='completed' else 'other_error'
    code=record.get('http_status');error=record.get('error_type','')
    if status!='success':
        if code==429:status='http_429'
        elif type(code) is int and code>=500:status='http_5xx'
        elif error in ('TimeoutError','TimeoutException','timeout'):status='timeout'
    if status=='success' and record['input_tokens']!=row['input_tokens']:status='other_error'
    start=record['start_monotonic'];end=record['end_monotonic'];first=record.get('first_output_monotonic')
    return dict(id=row['request_id'],identity=identity,status=status,http_status=code,error_type=error,
        start_seconds=start-origin,end_seconds=end-origin,e2e_seconds=end-start,
        ttft_seconds=first-start if first is not None else None,
        input_tokens=record.get('input_tokens'),output_tokens=record.get('output_tokens'),
        cache_read_tokens=record.get('cache_read_tokens'),output_budget=row['payload']['max_tokens'],
        tokenizer_verified=row.get('tokenizer_verified') is True,
        expected_input_tokens=row['input_tokens'],backend_input_matches_payload=record.get('input_tokens')==row['input_tokens'],
        raw_file=raw_relative,raw_sha256=raw_sha,payload_sha256=record['payload_sha256'],
        prompt_tokens_sha256=row['prompt_tokens_sha256'],finish_reason=record.get('finish_reason'),
        sse_output_events=len(record.get('output_events',[])))

def run(config_path,out):
    config=read_json(config_path);identity,business,manifest=verify(config)
    out.mkdir(parents=True,exist_ok=False);write_json(out/'task.json',config)
    raw_dir=out/'raw';raw_dir.mkdir();(out/'raw_not_sent').mkdir()
    observer=MailboxObserver(config['observer'],out/'observation') if config.get('observer') else None
    result=dict(schema='service_duration_result_v1',kind=config['mode'],identity=identity,
        contract_sha256=digest(config),status='PREPARING',requests=0,requested_concurrency=config['concurrency'],
        requested_load_seconds=config['duration_seconds'],fixed_output_required=manifest['output_tokens'],
        actual_model_requests_started=False,retries=0,
        parent_process_verified_before=process_live(config['parent_process']) if config.get('parent_process') else None)
    write_json(out/'result.json',result)
    pool_rows=[]
    with gzip.open(config['files']['payloads']['path'],'rt',encoding='utf-8') as stream:
        for line in stream:
            if line.strip():pool_rows.append(json.loads(line))
    if len(pool_rows)!=manifest['requests'] or len({r['request_id'] for r in pool_rows})!=len(pool_rows):
        raise KSEOError('持续负载请求数或ID不符')
    if any(r.get('tokenizer_verified') is not True or r['input_tokens']!=manifest['input_tokens'] or r['payload']['max_tokens']!=manifest['output_tokens'] for r in pool_rows):
        raise KSEOError('逐请求输入/输出合同不符')
    lock=threading.Lock();barrier=threading.Barrier(config['concurrency']+1);index=0;written=0;exhausted_at=None
    origin=None;deadline=None;metrics_before={};metrics_after={};execution_error=None
    reuse=config.get('payload_reuse','none')=='cycle_original_pool_with_unique_ids_v1'
    transport_namespace=uuid.uuid4().hex
    def worker():
        nonlocal index,written,exhausted_at
        barrier.wait()
        while True:
            with lock:
                if time.perf_counter()>=deadline:return
                if not reuse and index==len(pool_rows):
                    if exhausted_at is None:exhausted_at=time.perf_counter()-origin
                    return
                ordinal=index;pool_index=index%len(pool_rows);source_row=pool_rows[pool_index];index+=1
                row={**source_row,'request_id':'standard-'+transport_namespace+'-'+str(ordinal)} if reuse else source_row
            record=measure_messages(row,config['endpoint'],timeout=config['request_timeout_seconds'],deadline_monotonic=deadline)
            if record.get('dispatch_not_started') is True:
                write_json(out/'raw_not_sent'/(str(ordinal).zfill(6)+'.json'),dict(ordinal=ordinal,source_pool_index=pool_index,source_request_id=source_row['request_id'],raw=record))
                return
            raw_path=raw_dir/(str(ordinal).zfill(6)+'.json')
            write_json(raw_path,record)
            canonical=normalized(row,record,identity,origin,str(raw_path.relative_to(out)),file_digest(raw_path))
            canonical.update(ordinal=ordinal,source_pool_index=pool_index,source_request_id=source_row['request_id'])
            with lock:
                with (out/'requests.jsonl').open('a',encoding='utf-8') as stream:
                    stream.write(json.dumps(canonical,ensure_ascii=False,separators=(',',':'))+'\n');stream.flush()
                written+=1
                write_json(out/'progress.json',dict(started=index,completed=written,
                    elapsed_seconds=time.perf_counter()-origin,source_pool_requests=len(pool_rows)))
                if written%config['concurrency']==0:
                    print(json.dumps(dict(completed=written,elapsed_seconds=time.perf_counter()-origin)),flush=True)
    try:
        if observer:
            result['observer_start']=observer.start()
            result['observer_start']['controller_ready_monotonic']=time.perf_counter()
            write_json(out/'observation/controller_start.json',result['observer_start'])
            if config['mode']=='measured' and config.get('standard_audit_profile')=='raw_protocol_process_window_v2':
                from .serving_replay_resource_audit import audit_initial
                result['initial_resource_verification']=audit_initial(config,out/'observation')
        for key,url in config.get('metrics_urls',{}).items():metrics_before[key]=capture_metrics(url,out/(key+'_before.prom'))
        with ThreadPoolExecutor(max_workers=config['concurrency']) as executor:
            futures=[executor.submit(worker) for _ in range(config['concurrency'])]
            origin=time.perf_counter();deadline=origin+config['duration_seconds']
            result.update(status='RUNNING',origin_monotonic=origin,deadline_monotonic=deadline,
                started_wall=time.time(),actual_model_requests_started=True)
            write_json(out/'result.json',result);barrier.wait()
            while time.perf_counter()<deadline:
                time.sleep(min(.05,max(0,deadline-time.perf_counter())))
            result['observed_window_close_monotonic']=time.perf_counter()
            for future in futures:future.result()
        result['finished_monotonic']=time.perf_counter()
        if config.get('drain_policy'):
            from .serving_replay_drain import capture
            result['drain']=capture(config['drain_policy'],out/'drain')
        for key,url in config.get('metrics_urls',{}).items():metrics_after[key]=capture_metrics(url,out/(key+'_after.prom'))
    except BaseException as exc:
        execution_error=exc;result.update(status='FAILED',error_type=type(exc).__name__)
    finally:
        if observer:
            try:
                stop_requested=time.perf_counter();result['observation']=observer.stop()
                write_json(out/'observation/controller_stop.json',dict(command=observer.key,controller_stop_requested_monotonic=stop_requested,summary_sha256=file_digest(out/'observation/summary.json')))
            except BaseException as exc:
                result['observer_stop_error']=type(exc).__name__
                if execution_error is None:execution_error=exc
        result.update(requests=written,payloads_used=index,payload_pool_requests=len(pool_rows),
            payload_pool_exhausted_at_seconds=exhausted_at,metrics_before=metrics_before,metrics_after=metrics_after,
            payload_reuse_policy=config.get('payload_reuse','none'),source_pool_cycles_used=(index-1)//len(pool_rows)+1 if index else 0)
        if (out/'requests.jsonl').exists():
            result['requests_sha256']=file_digest(out/'requests.jsonl')
            try:result['independent_statistics']=requests_summary(out/'requests.jsonl',business,standard=True,expected_identity=identity)
            except BaseException as exc:
                result['raw_statistics_error']=type(exc).__name__
                if execution_error is None:execution_error=exc
        result['parent_process_verified_after']=process_live(config['parent_process']) if config.get('parent_process') else None
        result['measurement_completed']=(execution_error is None and exhausted_at is None
            and (config['mode']=='synthetic' or result['parent_process_verified_after'] is True)
            and (observer is None or result.get('observation',{}).get('passed') is True
                or result.get('observation',{}).get('capture_complete') is True))
        result['status']='COMPLETED' if result['measurement_completed'] else 'INCOMPLETE'
        result['thresholds_are_separate_from_execution']=True
        write_json(out/'result.json',result)
    if execution_error is not None:raise execution_error
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    a=p.parse_args();value=run(a.config,a.out)
    print(json.dumps(value,ensure_ascii=False,indent=2));raise SystemExit(0 if value['measurement_completed'] else 2)
if __name__=='__main__':main()
