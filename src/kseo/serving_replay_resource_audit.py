"""独立解析kernel/NVML/health原件和控制端时序，不消费采集器PASS字段。"""
import base64,csv,gzip,hashlib,json,math,re
from pathlib import Path
from .util import KSEOError,file_digest,read_json

def process_value(value):
    if value.get('present') is not True:return None
    stat=value['stat_raw'];fields=stat.rsplit(') ',1)[1].split();pid=int(stat.split(' ',1)[0]);status={}
    for line in value['status_raw'].splitlines():
        key,text=line.split(':',1);status[key]=text.strip()
    def memory(name):
        text=status.get(name)
        return int(text.split()[0])*1024 if text and text.endswith('kB') else None
    cmd=base64.b64decode(value['cmdline_base64'],validate=True);fds=value['fd_names']
    if len(fds)!=len(set(fds)) or any(not name.isdigit() for name in fds):raise KSEOError('kernel FD原件无效')
    result=dict(pid=pid,state=fields[0],ppid=int(fields[1]),pgid=int(fields[2]),start_ticks=fields[19],cmdline_sha256=hashlib.sha256(cmd).hexdigest(),
        rss_bytes=memory('VmRSS'),rss_anon_bytes=memory('RssAnon'),vm_size_bytes=memory('VmSize'),threads=int(status['Threads']) if status.get('Threads') else None,fd_count=len(fds))
    if any(value.get(key)!=expected for key,expected in result.items()):raise KSEOError('kernel原件与采集列不一致')
    return result

def progress_value(row):
    if row.get('http_status')!=200:return None
    body=gzip.decompress(base64.b64decode(row['body_gzip_base64'],validate=True))
    if hashlib.sha256(body).hexdigest()!=row['body_sha256']:raise KSEOError('原生进展metrics原文SHA不符')
    keys=('vllm:prompt_tokens_total','vllm:generation_tokens_total','vllm:num_requests_running','vllm:num_requests_waiting');values={}
    for line in body.decode().splitlines():
        if not line or line.startswith('#'):continue
        match=re.match(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{.*\})?\s+([^\s]+)',line)
        if match and match[1] in keys:values[match[1]]=values.get(match[1],0)+float(match[3])
    if any(k not in values or not math.isfinite(values[k]) or values[k]<0 for k in keys):return None
    return dict(counters=(values[keys[0]],values[keys[1]]),active=values[keys[2]]+values[keys[3]])

def progress_step(state,row,threshold):
    """按端点分别观察native进展；健康200不能掩盖持续无进展的在途请求。"""
    value=progress_value(row);stamp=row['end_monotonic']
    if value is None:state.pop('stall_start',None);return dict(known=False,stalled=False,counter_reset=False)
    before=state.get('counters');current=value['counters'];reset=before is not None and any(r<l for l,r in zip(before,current))
    changed=before is None or current!=before
    if value['active']<=0:state.pop('stall_start',None)
    elif changed or 'stall_start' not in state:state['stall_start']=stamp
    state['counters']=current
    return dict(known=True,stalled=state.get('stall_start') is not None and stamp-state['stall_start']>=threshold,
        stall_start=state.get('stall_start'),counter_reset=reset)

def audit_initial(config,directory):
    """计时及业务POST前验证首个实际样本；不从ready=True推断服务可用。"""
    scope_file=config['files']['resource_contract'];scope=read_json(Path(scope_file['path']))
    if file_digest(Path(__file__))!=config['files']['resource_auditor_source']['sha256']:raise KSEOError('实际资源初检代码未冻结')
    with (directory/'resource_samples.jsonl').open() as stream:row=json.loads(next(stream))
    if row['resource_contract_sha256']!=scope_file['sha256'] or row['observer_source_sha256']!=config['files']['observer_source']['sha256']:raise KSEOError('初始资源样本来源不符')
    expected={p['pid']:p for p in scope['processes']}
    if len(row['processes'])!=len(expected) or {p['pid'] for p in row['processes']}!=set(expected):raise KSEOError('初始模型进程覆盖不完整')
    for record in row['processes']:
        p=process_value(record);baseline=expected[record['pid']]
        if p is None or p['state'] in ('Z','X') or any(p[key]!=baseline[key] for key in ('start_ticks','pgid','cmdline_sha256')):raise KSEOError('初始模型进程已失效或被替换')
    queries={p['kind']:p for p in row['queries']}
    if set(queries)!={'gpu','apps'} or any(p.get('returncode')!=0 or hashlib.sha256(p['stdout'].encode()).hexdigest()!=p['stdout_sha256'] for p in queries.values()):raise KSEOError('初始NVML原件无效')
    wanted=set(scope['gpu_uuids']);apps={(p['gpu_uuid'],p['pid']) for p in scope['gpu_compute_apps']}
    observed={(v[0],int(v[1])) for v in csv.reader(queries['apps']['stdout'].splitlines(),skipinitialspace=True) if v[0] in wanted}
    gpus={v[0] for v in csv.reader(queries['gpu']['stdout'].splitlines(),skipinitialspace=True) if v[0] in wanted}
    if observed!=apps or gpus!=wanted:raise KSEOError('初始GPU计算进程/设备不符')
    endpoints={p['id']:p['url'] for p in scope['health_endpoints']}
    if len(row['health'])!=len(endpoints) or {p['id'] for p in row['health']}!=set(endpoints) or any(p['url']!=endpoints[p['id']] or p['http_status']!=200 for p in row['health']):raise KSEOError('初始实际服务健康检查失败')
    progress={p['id']:p['url'] for p in scope.get('progress_endpoints',[])}
    if (not progress or len(row.get('progress',[]))!=len(progress) or {p['id'] for p in row['progress']}!=set(progress)
            or any(p['url']!=progress[p['id']] or progress_value(p) is None for p in row['progress'])):raise KSEOError('初始原生进展计数覆盖不完整')
    return dict(initial_process_gpu_health_verified=True,first_sample_sha256=hashlib.sha256(json.dumps(row,sort_keys=True,separators=(',',':')).encode()).hexdigest(),scope='Pre-load read-only proof, no model warmup')

def audit(config,run,result,clock,drain,*,observation_directory=None):
    if file_digest(Path(__file__))!=config['files']['resource_auditor_source']['sha256']:raise KSEOError('实际资源审计器源码未冻结')
    root=Path(observation_directory) if observation_directory is not None else run/'observation'
    summary=read_json(root/'summary.json');scope_file=config['files']['resource_contract'];scope=read_json(Path(scope_file['path']))
    if (file_digest(Path(scope_file['path']))!=scope_file['sha256'] or read_json(root/'resource_contract_snapshot.json')!=scope
            or summary['resource_contract_sha256']!=scope_file['sha256']
            or summary['observer_source_sha256']!=config['files']['observer_source']['sha256']):raise KSEOError('资源合同/实际observer源码身份不符')
    identity=read_json(Path(config['files']['identity']['path']))
    if any(scope['identity'].get(key)!=identity.get(key) for key in ('deployment_id','model_revision','source_sha256','image','effective_config_sha256','gpu_uuids')):raise KSEOError('资源观测不属于当前模型部署')
    if scope['leak_scope']!='request_admission_and_running_waiting_only':raise KSEOError('资源释放门禁范围必须预冻结，不能声称通用内存无泄漏')
    source=config['files']['observer_source'];raw=root/'resource_samples.jsonl';fragment=root/'model_log_fragment.txt'
    if file_digest(raw)!=summary['raw_sha256'] or file_digest(fragment)!=summary['model_log_fragment_sha256']:raise KSEOError('资源原件SHA不符')
    if (scope['owner']!=config['observer']['owner'] or set(scope['gpu_uuids'])!=set(config['observer']['gpu_uuids'])
            or scope['host'] not in {v.split(':',1)[0] for v in identity['gpu_uuids']}):raise KSEOError('资源归属host/GPU/owner不符')
    if {scope['host']+':'+uuid for uuid in scope['gpu_uuids']}!=set(identity['gpu_uuids']):raise KSEOError('单节点观测不能冒充全局多机GPU覆盖；须提供逐节点聚合审计')
    start=read_json(root/'controller_start.json');stop=read_json(root/'controller_stop.json')
    if not start['controller_ready_monotonic']<=clock['origin_monotonic']<=clock['drained_monotonic']<=stop['controller_stop_requested_monotonic']:raise KSEOError('资源控制端未覆盖完整负载及排空窗口')
    box=Path(config['observer']['mailbox']);key=start['command'];request=box/(key+'.json');worker_status=read_json(box/(key+'.status.json'))
    if file_digest(request)!=start['request_sha256'] or file_digest(root/'ready.json')!=start['ready_sha256']:raise KSEOError('资源命令/ready原件SHA不符')
    command=read_json(request);argv=command['argv']
    if (worker_status['owner']!=scope['owner'] or worker_status['host']!=scope['host'] or worker_status['status']!='COMPLETED' or worker_status['exit_code']!=0
            or worker_status['argv_sha256']!=hashlib.sha256(json.dumps(argv).encode()).hexdigest()
            or command['owner']!=scope['owner'] or source['path'] not in argv
            or argv[argv.index('--out')+1]!=str(root) or argv[argv.index('--process-contract')+1]!=scope_file['path']):raise KSEOError('资源命令实际终态/argv不符')
    expected={p['pid']:p for p in scope['processes']};wanted=set(scope['gpu_uuids']);apps={(p['gpu_uuid'],p['pid']) for p in scope['gpu_compute_apps']}
    if not expected or {v[0] for v in apps}!=wanted:raise KSEOError('资源合同缺稳定进程或GPU进程映射')
    issues=[];identity_losses=set();replacements=set();rss={};gpu_peaks={};health_starts={};hang_episodes=set();last_health={};native_stalls=set();progress_states={}
    if drain.get('end_monotonic') is not None and stop['controller_stop_requested_monotonic']<drain['end_monotonic']:issues.append('resource_does_not_cover_post_drain')
    samples=0;first=None;previous=None;max_gap=0;last_end=None;query_failures=0
    health_ids={p['id']:p['url'] for p in scope['health_endpoints']}
    progress_ids={p['id']:p['url'] for p in scope.get('progress_endpoints',[])}
    if not progress_ids:issues.append('native_progress_proof_missing')
    stall_threshold=scope.get('max_no_native_progress_seconds',180)
    if stall_threshold<180:raise KSEOError('持续无原生进展门槛须至少180秒并提前冻结')
    threshold=scope['health_failure_threshold_seconds'];gap_limit=scope['max_sample_gap_seconds']
    if threshold<60 or not 0<gap_limit<=30:raise KSEOError('资源健康故障及采样间隔须预冻结')
    with raw.open() as stream:
        for line in stream:
            row=json.loads(line);stamp=row['monotonic'];end=row['end_monotonic']
            if not all(type(x) in (int,float) and math.isfinite(x) for x in (stamp,end)) or not stamp<=end or previous is not None and stamp<previous:raise KSEOError('资源单调时间无效')
            if row['resource_contract_sha256']!=scope_file['sha256'] or row['observer_source_sha256']!=source['sha256']:raise KSEOError('资源样本合同/源码身份漂移')
            if first is None:first=stamp
            if previous is not None:max_gap=max(max_gap,stamp-previous)
            previous=stamp;last_end=end;samples+=1
            if len(row['processes'])!=len(expected) or {v['pid'] for v in row['processes']}!=set(expected):raise KSEOError('资源进程样本缺项/重复')
            for value in row['processes']:
                observed=process_value(value);baseline=expected[value['pid']]
                if observed is None or observed['state'] in ('Z','X'):
                    identity_losses.add(value['pid']);continue
                if any(observed[k]!=baseline[k] for k in ('start_ticks','pgid','cmdline_sha256')):
                    identity_losses.add(value['pid']);replacements.add((value['pid'],observed['start_ticks'],observed['cmdline_sha256']))
                memory=observed['rss_bytes'];fd=observed['fd_count'];history=rss.setdefault(value['pid'],dict(first_rss_bytes=memory,last_rss_bytes=memory,peak_rss_bytes=memory,first_fd_count=fd,last_fd_count=fd,peak_fd_count=fd))
                if memory is None:issues.append('rss_missing')
                else:history.update(last_rss_bytes=memory,peak_rss_bytes=max(history['peak_rss_bytes'] or 0,memory))
                history.update(last_fd_count=fd,peak_fd_count=max(history['peak_fd_count'],fd))
            q={v['kind']:v for v in row['queries']}
            if set(q)!={'gpu','apps'} or any(v.get('returncode')!=0 for v in q.values()):query_failures+=1;continue
            for value in q.values():
                if hashlib.sha256(value['stdout'].encode()).hexdigest()!=value['stdout_sha256']:raise KSEOError('NVML原文SHA不符')
            observed_gpu={};observed_apps=[]
            for values in csv.reader(q['gpu']['stdout'].splitlines(),skipinitialspace=True):
                if values[0] in wanted:observed_gpu[values[0]]=float(values[1])
            for values in csv.reader(q['apps']['stdout'].splitlines(),skipinitialspace=True):
                if values[0] in wanted:observed_apps.append((values[0],int(values[1]),float(values[2])))
            if (set(observed_gpu)!=wanted or len(observed_apps)!=len(apps)
                    or {(v[0],v[1]) for v in observed_apps}!=apps):issues.append('gpu_compute_identity_changed')
            if {v['uuid']:v['memory_used_mib'] for v in row['gpu_devices']}!=observed_gpu:raise KSEOError('NVML原文与显存列不符')
            if {(v['gpu_uuid'],v['pid'],v['used_memory_mib']) for v in row['gpu_compute_apps']}!=set(observed_apps):raise KSEOError('NVML计算进程原文与列不符')
            for gpu,memory in observed_gpu.items():
                if not math.isfinite(memory) or memory<0:raise KSEOError('显存值无效')
                gpu_peaks[gpu]=max(gpu_peaks.get(gpu,0),memory)
            if len(row['health'])!=len(health_ids) or {v['id'] for v in row['health']}!=set(health_ids):raise KSEOError('健康检查覆盖不完整')
            for h in row['health']:
                if h['url']!=health_ids[h['id']] or not stamp<=h['start_monotonic']<=h['end_monotonic']<=end:raise KSEOError('健康检查身份/时序无效')
                name=h['id']
                if h['http_status']==200:health_starts.pop(name,None)
                else:
                    if name not in health_starts:health_starts[name]=h['start_monotonic']
                    if h['end_monotonic']-health_starts[name]>=threshold:hang_episodes.add((name,health_starts[name]))
                last_health[name]=h['http_status']
            if len(row.get('progress',[]))!=len(progress_ids) or {p['id'] for p in row.get('progress',[])}!=set(progress_ids):issues.append('native_progress_sample_missing')
            for p in row.get('progress',[]):
                if p['id'] not in progress_ids or p['url']!=progress_ids[p['id']] or not stamp<=p['start_monotonic']<=p['end_monotonic']<=end:raise KSEOError('原生进展入口/时序不符')
                observed=progress_step(progress_states.setdefault(p['id'],{}),p,stall_threshold)
                if not observed['known']:issues.append('native_progress_unknown')
                if observed['counter_reset']:issues.append('native_progress_counter_reset')
                if observed['stalled']:native_stalls.add((p['id'],observed['stall_start']))
    if not samples:issues.append('resource_samples_missing')
    if max_gap>gap_limit:issues.append('resource_sampling_gap')
    if query_failures:issues.append('resource_query_failure')
    load_end = min(clock['deadline_monotonic'], clock.get('observed_window_end_monotonic', clock['deadline_monotonic']))
    if samples and last_end-first<load_end-clock['origin_monotonic']-2*gap_limit:issues.append('resource_duration_too_short')
    if summary['model_log_inode_before']!=summary['model_log_inode_after'] or summary['model_log_end_offset']<summary['model_log_start_offset']:issues.append('model_log_rotated_or_truncated')
    text=fragment.read_text();oom=len(re.findall(r'OutOfMemoryError|CUDA out of memory',text,re.I));model_errors=re.findall(r'EngineCore[^\n]*(?:died|failed)|illegal memory access|Xid\s+\d+',text,re.I)
    monitoring_complete=not issues and bool(samples)
    leak_count=drain.get('request_resource_leaks')
    gpu_identity_changed='gpu_compute_identity_changed' in issues
    restart_count=(len(replacements) if replacements else 0 if monitoring_complete and not identity_losses and not gpu_identity_changed else None)
    hang_count=0 if monitoring_complete and not hang_episodes and not native_stalls else None
    return dict(complete=monitoring_complete and drain.get('complete') is True,
        oom=0 if oom==0 else None,oom_log_mentions=oom,process_restarts=restart_count,
        model_process_identity_losses=sorted(identity_losses),hangs=hang_count,
        observed_health_outage_episodes=len(hang_episodes),observed_native_stall_episodes=len(native_stalls),
        leaks=leak_count,generic_memory_leaks=None,leak_scope=scope['leak_scope'],
        failure_observed=bool(identity_losses or replacements or hang_episodes or native_stalls or oom or model_errors or leak_count not in (0,None) or gpu_identity_changed or 'native_progress_counter_reset' in issues),
        issues=sorted(set(issues)),samples=samples,max_sample_gap_seconds=max_gap,query_failures=query_failures,
        process_memory_and_fd_trends=rss,sampled_peak_gpu_memory_mib=gpu_peaks,model_error_patterns=model_errors,
        drain=drain,health_failure_threshold_seconds=threshold,max_no_native_progress_seconds=stall_threshold,
        scope='Frozen owned process identities, GPU processes, observed health outages and request-resource release; raw host/GPU memory trends are reported without an exhaustive generic-memory-leak claim')
