"""停止业务发送后的只读排空证明；不重试业务请求、不清KV或改网关。"""
import hashlib,json,math,re,time,urllib.error,urllib.request
from pathlib import Path
from .util import KSEOError,read_json,write_json,file_digest

def validate(policy,config,parent_task=None):
    if policy.get('schema')!='replay_drain_policy_v1':raise KSEOError('需要显式排空合同')
    for key in ('quiet_seconds','max_wait_seconds','sample_interval_seconds'):
        value=policy.get(key)
        if type(value) not in (float,int) or not math.isfinite(value) or value<=0:raise KSEOError('无效排空时间参数')
    if policy['max_wait_seconds']<policy['quiet_seconds']:raise KSEOError('排空观察上限小于连续空闲窗口')
    targets=policy.get('targets',{})
    if not targets or any(v.get('type') not in ('admission','prometheus') for v in targets.values()):raise KSEOError('缺排空观测入口')
    base=config['endpoint'].rsplit('/v1/',1)[0]
    if not any(v['type']=='admission' and v['url']==base+'/admission' for v in targets.values()):raise KSEOError('缺当前对外入口的准入释放证明')
    for name,url in config.get('metrics_urls',{}).items():
        if targets.get(name)!={'url':url,'type':'prometheus'}:raise KSEOError('排空metrics不等于负载原生/双入口')
    if config['mode']=='measured':
        if policy['quiet_seconds']<60 or policy['sample_interval_seconds']>5:raise KSEOError('真实回放至少连续60秒空闲观测，采样间隔至多5秒')
        platform_file=config['files']['parent_platform'];platform=read_json(Path(platform_file['path']))
        if (parent_task is None or parent_task['platform_config']!=platform_file['path']
                or not any(v.get('path')==platform_file['path'] and v.get('sha256')==platform_file['sha256'] for v in parent_task['assets'].values())):raise KSEOError('排空平台配置未绑定父任务冻结资产')
        backends=platform['frontend']['gateway_config']['backends']['backends']
        expected={b['root_url'].rstrip('/')+'/admission' for b in backends}
        if not expected<={v['url'] for v in targets.values() if v['type']=='admission'}:raise KSEOError('缺模型服务层准入释放证明')
    return policy

def values(text,kind):
    if kind=='admission':
        value=json.loads(text)
        keys=('active_requests','reserved_tokens','acquired_total','released_total')
        if any(type(value.get(k)) is not int or value[k]<0 for k in keys):raise ValueError('invalid admission counters')
        return dict(value=value,idle=value['active_requests']==value['reserved_tokens']==0 and value['acquired_total']==value['released_total'])
    keys=('vllm:num_requests_running','vllm:num_requests_waiting');value={}
    for line in text.splitlines():
        if not line or line.startswith('#'):continue
        match=re.match(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{.*\})?\s+([^\s]+)',line)
        if not match:raise ValueError('invalid Prometheus sample')
        if match[1] in keys:value[match[1]]=value.get(match[1],0)+float(match[3])
    if any(k not in value or not math.isfinite(value[k]) or value[k]<0 for k in keys):raise ValueError('invalid running/waiting counters')
    selected={key:value[key] for key in keys}
    return dict(value=selected,idle=all(value[k]==0 for k in keys))

def capture(policy,directory):
    directory.mkdir(parents=True,exist_ok=False);start=time.perf_counter();deadline=start+policy['max_wait_seconds'];quiet=None;n=0
    with (directory/'probes.jsonl').open('x') as stream:
        while True:
            sample=dict(start_monotonic=time.perf_counter(),targets={})
            for name,target in policy['targets'].items():
                request_start=time.perf_counter();body=b'';observed=dict(url=target['url'],type=target['type'],start_monotonic=request_start)
                try:
                    try:response=urllib.request.urlopen(target['url'],timeout=10)
                    except urllib.error.HTTPError as error:response=error
                    with response:body=response.read();observed['http_status']=response.status
                except OSError as error:observed.update(http_status=None,error_type=type(error).__name__)
                observed['end_monotonic']=time.perf_counter();path=directory/(str(n).zfill(5)+'-'+name+'.body');path.write_bytes(body)
                observed.update(body=path.name,body_sha256=file_digest(path));sample['targets'][name]=observed
            sample['end_monotonic']=time.perf_counter();idle=True
            for name,target in sample['targets'].items():
                try:okay=target['http_status']==200 and values((directory/target['body']).read_text(),target['type'])['idle']
                except (ValueError,KeyError,TypeError):okay=False
                idle=idle and okay
            if idle:
                if quiet is None:quiet=sample['end_monotonic']
            else:quiet=None
            stream.write(json.dumps(sample,separators=(',',':'))+'\n');stream.flush();n+=1
            now=time.perf_counter()
            if quiet is not None and sample['end_monotonic']-quiet>=policy['quiet_seconds']:break
            if now>=deadline:break
            time.sleep(min(policy['sample_interval_seconds'],max(0,deadline-now)))
    result=dict(schema='replay_drain_capture_v1',samples=n,start_monotonic=start,end_monotonic=time.perf_counter(),
        continuous_idle_seconds=sample['end_monotonic']-quiet if quiet is not None else None,
        probes_sha256=file_digest(directory/'probes.jsonl'),scope='capture metadata only; independently re-read probe bodies')
    write_json(directory/'capture.json',result);return result

def audit(policy,directory,*,not_before):
    path=directory/'probes.jsonl'
    if not path.is_file():return dict(complete=False,request_resource_leaks=None,issues=['drain_proof_missing'])
    previous=not_before;quiet=None;last_idle=False;first=None;samples=0;issues=[]
    with path.open() as stream:
        for line in stream:
            sample=json.loads(line);start=sample['start_monotonic'];end=sample['end_monotonic']
            if not all(type(x) in (int,float) and math.isfinite(x) for x in (start,end)) or not previous<=start<=end:raise KSEOError('排空探针时序无效')
            if first is None:first=start
            if samples and start-previous>policy['sample_interval_seconds']+30:issues.append('drain_sampling_gap')
            previous=end
            if set(sample['targets'])!=set(policy['targets']):raise KSEOError('排空探针覆盖不完整')
            idle=True
            for name,expected in policy['targets'].items():
                row=sample['targets'][name];body=(directory/row['body']).resolve()
                if not body.is_relative_to(directory.resolve()) or file_digest(body)!=row['body_sha256'] or row['url']!=expected['url'] or row['type']!=expected['type']:raise KSEOError('排空原件身份/SHA不符')
                if not start<=row['start_monotonic']<=row['end_monotonic']<=end:raise KSEOError('排空HTTP时序无效')
                try:okay=row['http_status']==200 and values(body.read_text(),row['type'])['idle']
                except (ValueError,KeyError,TypeError):okay=False
                idle=idle and okay
            if idle:
                if quiet is None:quiet=end
            else:quiet=None
            last_idle=idle;samples+=1
    seconds=previous-quiet if quiet is not None else None
    complete=bool(samples and seconds is not None and seconds>=policy['quiet_seconds'] and not issues)
    return dict(complete=complete,samples=samples,continuous_idle_seconds=seconds,
        end_monotonic=previous,
        request_resource_leaks=0 if complete else None if last_idle else 1,
        issues=sorted(set(issues)),scope='Frozen continuous idleness of request/admission slots and backend running/waiting; retained KV cache and generic memory leaks are separate')
