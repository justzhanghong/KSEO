"""归属资源原件采集：NVML、PID/start、RSS/FD、健康状态及模型日志。

只读，不发模型请求、不创建CUDA上下文；退出0仅表示采集完成。
"""
from pathlib import Path
import argparse,base64,csv,gzip,hashlib,json,os,socket,subprocess,time,urllib.error,urllib.request
import threading

def sha(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for part in iter(lambda:stream.read(1024*1024),b''):value.update(part)
    return value.hexdigest()

def atomic(path,value):
    tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n');tmp.replace(path)

def process(pid,root=Path('/proc')):
    p=root/str(pid)
    try:
        stat=(p/'stat').read_text();fields=stat.rsplit(') ',1)[1].split();status={};status_lines=[]
        for line in (p/'status').read_text().splitlines():
            if ':' in line:
                key,value=line.split(':',1);status[key]=value.strip()
                if key in ('VmRSS','RssAnon','VmSize','Threads'):status_lines.append(line)
        def memory(name):
            value=status.get(name)
            return int(value.split()[0])*1024 if value is not None and value.endswith('kB') else None
        cmd=(p/'cmdline').read_bytes();fds=sorted(item.name for item in (p/'fd').iterdir())
        return dict(pid=pid,present=True,state=fields[0],ppid=int(fields[1]),pgid=int(fields[2]),start_ticks=fields[19],
            cmdline_sha256=hashlib.sha256(cmd).hexdigest(),rss_bytes=memory('VmRSS'),rss_anon_bytes=memory('RssAnon'),
            vm_size_bytes=memory('VmSize'),threads=int(status['Threads']) if status.get('Threads') else None,fd_count=len(fds),
            stat_raw=stat,status_raw='\n'.join(status_lines),cmdline_base64=base64.b64encode(cmd).decode(),fd_names=fds)
    except (OSError,ValueError,IndexError) as error:return dict(pid=pid,present=False,error_type=type(error).__name__)

def query(argv):
    p=subprocess.run(argv,capture_output=True,text=True,timeout=15)
    return dict(argv=argv,returncode=p.returncode,stdout=p.stdout,stderr=p.stderr)

def health(url):
    start=time.monotonic()
    try:
        try:response=urllib.request.urlopen(url,timeout=2)
        except urllib.error.HTTPError as error:response=error
        with response:body=response.read();code=response.status
        return dict(url=url,http_status=code,body_sha256=hashlib.sha256(body).hexdigest(),start_monotonic=start,end_monotonic=time.monotonic())
    except OSError as error:return dict(url=url,http_status=None,error_type=type(error).__name__,start_monotonic=start,end_monotonic=time.monotonic())

def progress(url):
    start=time.monotonic();body=b'';result=dict(url=url,start_monotonic=start)
    try:
        try:response=urllib.request.urlopen(url,timeout=3)
        except urllib.error.HTTPError as error:response=error
        with response:body=response.read();result['http_status']=response.status
    except OSError as error:result.update(http_status=None,error_type=type(error).__name__)
    result.update(end_monotonic=time.monotonic(),body_gzip_base64=base64.b64encode(gzip.compress(body,compresslevel=1)).decode(),body_sha256=hashlib.sha256(body).hexdigest())
    return result


def sample(contract,*,proc_root=Path('/proc'),run_query=query,read_health=health,read_progress=progress):
    row=dict(wall_time=time.time(),monotonic=time.monotonic(),processes=[process(p['pid'],proc_root) for p in contract['processes']],gpu_devices=[],gpu_compute_apps=[],queries=[],health=[])
    wanted=set(contract['gpu_uuids'])
    for kind,argv in [('gpu',['nvidia-smi','--query-gpu=uuid,memory.used,utilization.gpu,power.draw','--format=csv,noheader,nounits']),
                     ('apps',['nvidia-smi','--query-compute-apps=gpu_uuid,pid,used_gpu_memory,process_name','--format=csv,noheader,nounits'])]:
        try:
            observed=run_query(argv);row['queries'].append(dict(kind=kind,returncode=observed['returncode'],stdout=observed['stdout'],stdout_sha256=hashlib.sha256(observed['stdout'].encode()).hexdigest(),stderr=observed['stderr']))
            if observed['returncode']!=0:continue
            for values in csv.reader(observed['stdout'].splitlines(),skipinitialspace=True):
                if values[0] not in wanted:continue
                if kind=='gpu':row['gpu_devices'].append(dict(uuid=values[0],memory_used_mib=float(values[1]),gpu_utilization_percent=values[2],power_watts=values[3]))
                else:row['gpu_compute_apps'].append(dict(gpu_uuid=values[0],pid=int(values[1]),used_memory_mib=float(values[2]),process_name=values[3]))
        except (OSError,ValueError,IndexError,subprocess.SubprocessError) as error:row['queries'].append(dict(kind=kind,returncode=None,error_type=type(error).__name__))
    for endpoint in contract['health_endpoints']:row['health'].append(dict(id=endpoint['id'],**read_health(endpoint['url'])))
    row['progress']=[dict(id=endpoint['id'],**read_progress(endpoint['url'])) for endpoint in contract.get('progress_endpoints',[])]
    row['end_monotonic']=time.monotonic();return row


def collect_buffered(read_sample, ready_write, stop_event, *, interval, max_buffer_bytes=268435456, max_seconds=1800):
    """Keep sampling independent of artifact I/O; retain every original row."""
    lines=[];size=0;errors=[];writer=None;started=time.monotonic();failure=None
    def ready(line):
        try:ready_write(line)
        except BaseException as exc:errors.append(exc);stop_event.set()
    try:
        while not stop_event.is_set():
            origin=time.monotonic()
            if origin-started>max_seconds:raise TimeoutError('Bounded observation exceeded; retain raw rows, no success')
            line=json.dumps(read_sample(),ensure_ascii=False,separators=(',',':'))+'\n'
            size+=len(line.encode())
            if size>max_buffer_bytes:raise MemoryError('Bounded RAM evidence buffer exceeded; retain rows, no success')
            lines.append(line)
            if writer is None:
                writer=threading.Thread(target=ready,args=(line,));writer.start()
            stop_event.wait(max(0,interval-(time.monotonic()-origin)))
    except BaseException as exc:failure=exc
    finally:
        if writer is not None:writer.join()
    return lines, failure or (errors[0] if errors else None)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--process-contract',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    p.add_argument('--stop-file',type=Path,required=True);p.add_argument('--devices',required=True)
    p.add_argument('--model-log',type=Path,required=True);p.add_argument('--interval',type=float,default=1)
    a=p.parse_args();contract=json.loads(a.process_contract.read_text())
    if (contract.get('schema')!='replay_resource_scope_v1' or socket.gethostname()!=contract['host'] or
            set(a.devices.split(','))!=set(contract['gpu_uuids']) or a.model_log.resolve()!=Path(contract['model_log']).resolve()
            or not 0<a.interval<=5 or not contract.get('processes')):raise ValueError('observer host/GPU/log/process scope mismatch')
    if a.out.exists() and any(a.out.iterdir()):raise FileExistsError('Do not overwrite original resource evidence')
    a.out.mkdir(parents=True,exist_ok=True);contract_hash=sha(a.process_contract);source_hash=sha(__file__)
    log_stat=a.model_log.stat();offset=log_stat.st_size;started=time.time()
    atomic(a.out/'resource_contract_snapshot.json',contract)
    raw=a.out/'resource_samples.jsonl';stop_event=threading.Event();watch_errors=[]
    def watch():
        try:
            while not stop_event.is_set():
                if a.stop_file.exists():stop_event.set();return
                stop_event.wait(.2)
        except BaseException as exc:watch_errors.append(exc);stop_event.set()
    watcher=threading.Thread(target=watch,daemon=True);watcher.start()
    def ready(line):
        with raw.open('x') as stream:stream.write(line);stream.flush()
        atomic(a.out/'ready.json',dict(ready=True,samples=1,resource_contract_sha256=contract_hash,
            observer_source_sha256=source_hash,wall_time=time.time(),host=socket.gethostname()))
    def read_sample():
        row=sample(contract);row.update(resource_contract_sha256=contract_hash,observer_source_sha256=source_hash)
        return row
    lines,failure=collect_buffered(read_sample,ready,stop_event,interval=a.interval)
    stop_event.set()
    # The first row was made visible before readiness. Append every remaining
    # byte once, after the measured window; no NFS access in the sampling loop.
    if raw.exists():
        with raw.open('a') as stream:stream.writelines(lines[1:])
    else:
        with raw.open('x') as stream:stream.writelines(lines)
    fragment=a.out/'model_log_fragment.txt'
    with a.model_log.open('rb') as original,fragment.open('xb') as dest:
        original.seek(offset)
        while True:
            part=original.read(1024*1024)
            if not part:break
            dest.write(part)
    final=a.model_log.stat()
    if sha(a.process_contract)!=contract_hash or sha(__file__)!=source_hash:raise ValueError('observer contract/source changed')
    if watch_errors and failure is None:failure=watch_errors[0]
    summary=dict(schema='replay_resource_capture_v1',capture_complete=failure is None,samples=len(lines),sampling_interval_seconds=a.interval,
        started_wall=started,finished_wall=time.time(),resource_contract_sha256=contract_hash,observer_source_sha256=source_hash,
        raw_sha256=sha(raw),model_log_fragment_sha256=sha(fragment),model_log_start_offset=offset,model_log_end_offset=final.st_size,
        model_log_inode_before=log_stat.st_ino,model_log_inode_after=final.st_ino,
        raw_storage_policy='First original row before readiness; remaining rows RAM buffered and appended once after stop',
        max_buffer_bytes=268435456,max_observation_seconds=1800,
        failure_type=type(failure).__name__ if failure else None,
        verdict='Independent audit required; no stability PASS from capture',generic_memory_leak_verdict='not asserted by sampling')
    atomic(a.out/'summary.json',summary);print(json.dumps(summary),flush=True)
    if failure:raise failure
    return 0


if __name__=='__main__':raise SystemExit(main())
