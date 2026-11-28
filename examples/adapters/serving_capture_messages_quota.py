"""One frozen real Messages cohort; intentional cancellation is never success."""
from pathlib import Path
import argparse,concurrent.futures,hashlib,http.client,json,socket,threading,time,urllib.request,urllib.error

from kseo.serving_native_queues import queues, idle
from kseo.serving_business_load import MailboxObserver
from kseo.serving_replay_load import parent_binding
from kseo.serving_replay_resource_audit import audit_initial
from kseo.serving_replay_drain import capture as capture_drain

read=lambda p:json.loads(p.read_text())
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
def write(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2)+'\n')
def get_raw(url,path):
    meta=dict(url=url,start_monotonic=time.monotonic(),status=None,error=None)
    raw=b''
    try:
        with urllib.request.urlopen(url,timeout=5) as response:
            meta.update(status=response.status,headers=dict(response.headers));raw=response.read()
    except Exception as exc:meta['error']=type(exc).__name__
    path.write_bytes(raw);meta.update(end_monotonic=time.monotonic(),body_sha256=sha(path),body_file=path.name)
    write(path.with_suffix(path.suffix+'.json'),meta)
    return meta

def main():
    p=argparse.ArgumentParser();p.add_argument('--contract',type=Path,required=True);p.add_argument('--phase',required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    task=read(a.contract);phase=next(x for x in task['phases'] if x['id']==a.phase)
    for asset in task['assets']:assert sha(Path(asset['path']))==asset['sha256']
    assert sha(Path(__file__))==task['capture_sha256']
    a.out.mkdir(exist_ok=False);write(a.out/'identity.json',dict(contract_sha256=sha(a.contract),identity=task['identity'],phase=a.phase))
    ref=read(Path(task['reference_contract']['path']))
    assert sha(Path(task['reference_contract']['path']))==task['reference_contract']['sha256']
    for item in ref['files'].values():assert sha(Path(item['path']))==item['sha256']
    assert parent_binding(ref,task['identity'])['parent_process_live']
    observer=MailboxObserver(ref['observer'],a.out/'observation')
    resource=dict(status='PREPARING',identity=task['identity'])
    began=False
    try:
        started=observer.start();began=True;started['controller_ready_monotonic']=time.perf_counter();write(a.out/'observation/controller_start.json',started)
        resource['initial_resource_verification']=audit_initial(ref,a.out/'observation')
        monitor=a.out/'monitor';monitor.mkdir();sequence=0;guard=threading.Lock();snapshots=[]
        def snapshot(label):
            nonlocal sequence
            with guard:index=sequence;sequence+=1
            values={}
            for name,url in task['observation_urls'].items():
                path=monitor/(str(index).zfill(5)+'-'+name+'.bin');meta=get_raw(url,path)
                values[name]=dict(path=str(path.relative_to(a.out)),meta=meta)
            row=dict(label=label,values=values)
            with guard:snapshots.append(row)
            write(a.out/'monitor_index.json',snapshots)
            return row
        def quiet(row):
            for name in ('model_admission','frontend_admission'):
                x=row['values'][name];v=read(a.out/x['path'])
                if v['active_requests'] or v['reserved_tokens'] or v['acquired_total']!=v['released_total']:return False
            native=(a.out/row['values']['native_metrics']['path']).read_text()
            return idle(native,task['native_engine_ids'],task['served_model']) and all(x['meta']['status']==200 for x in row['values'].values())
        assert quiet(snapshot('before')),'Own deployment not quiet; no inference cohort started'
        barrier=threading.Barrier(len(phase['requests'])+1);release=threading.Event();stop_monitor=threading.Event();state={};lock=threading.Lock()
        def monitor_loop():
            while not stop_monitor.is_set():
                snapshot('during');stop_monitor.wait(.15)
        def capture(case):
            root=a.out/case['id'];root.mkdir();payload=read(a.contract.parent/case['payload_file']);wire=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode();(root/'request.json').write_bytes(wire)
            meta=dict(request_id=case['request_id'],url=phase['url'],request_sha256=sha(root/'request.json'),status=None,headers={},first_output_monotonic=None,exception=None,intentional_cancel=False)
            data=bytearray();lines=[];connection=None;response=None;barrier.wait();meta['start_monotonic']=time.monotonic()
            try:
                from urllib.parse import urlsplit
                url=urlsplit(phase['url']);connection=http.client.HTTPConnection(url.hostname,url.port,timeout=task['header_timeout_seconds'])
                connection.request('POST',url.path,wire,{'Content-Type':'application/json','X-Request-Id':case['request_id']})
                response=connection.getresponse();meta.update(status=response.status,headers=dict(response.headers),headers_monotonic=time.monotonic())
                with lock:state[case['id']]=dict(status=response.status,first=False)
                if response.status==200:
                    while meta['first_output_monotonic'] is None:
                        line=response.readline()
                        if not line:break
                        instant=time.monotonic();offset=len(data);data.extend(line);lines.append(dict(offset=offset,length=len(line),monotonic=instant))
                        if line.startswith(b'data:'):
                            value=json.loads(line[5:]);delta=value.get('delta',{})
                            if value.get('type')=='content_block_delta' and any(delta.get(k) for k in ('text','thinking','partial_json')):
                                meta['first_output_monotonic']=instant
                                with lock:state[case['id']]['first']=True
                    release.wait(task['cohort_deadline_seconds']+5)
                    meta.update(intentional_cancel=True,cancel_monotonic=time.monotonic())
                    try:response.fp.raw._sock.shutdown(socket.SHUT_RDWR)
                    except (AttributeError,OSError):pass
                else:data.extend(response.read())
            except Exception as exc:meta['exception']=dict(type=type(exc).__name__,message=str(exc))
            finally:
                if response:response.close()
                if connection:connection.close()
                (root/'response.bin').write_bytes(data);meta.update(end_monotonic=time.monotonic(),response_sha256=sha(root/'response.bin'),line_times=lines);write(root/'meta.json',meta)
            return dict(id=case['id'],status=meta['status'],exception=meta['exception'])
        background=threading.Thread(target=monitor_loop);background.start();trigger=None
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(phase['requests'])) as pool:
                futures=[pool.submit(capture,case) for case in phase['requests']];barrier.wait();deadline=time.monotonic()+task['cohort_deadline_seconds']
                try:
                    while time.monotonic()<deadline:
                        with lock:current=dict(state)
                        if len(current)==len(phase['requests']) and all(v['status']!=200 or v['first'] for v in current.values()):
                            time.sleep(task['hold_after_headers_seconds']);trigger=dict(monotonic=time.monotonic(),reason='all_headers_and_accepted_first_output',states=current);break
                        if all(f.done() for f in futures):break
                        time.sleep(.02)
                    if trigger is None:trigger=dict(monotonic=time.monotonic(),reason='deadline_or_early_terminal',states=dict(state))
                    write(a.out/'release_trigger.json',trigger)
                finally:release.set()
                results=[future.result() for future in futures]
        finally:stop_monitor.set();background.join()
        write(a.out/'capture.json',dict(results=results,developer_verdict='PENDING_INDEPENDENT_AUDIT'))
        # Only GETs during natural drain; never send a recovery warmup or retry.
        deadline=time.monotonic()+task['drain_timeout_seconds'];quiet_rows=[]
        while time.monotonic()<deadline:
            row=snapshot('drain')
            if quiet(row):
                quiet_rows.append(row)
                if len(quiet_rows)>=task['quiet_samples']:break
            else:quiet_rows=[]
            time.sleep(1)
        write(a.out/'drain.json',dict(quiet_samples=len(quiet_rows),required=task['quiet_samples'],last_row=quiet_rows[-1] if quiet_rows else None))
        print(json.dumps(dict(phase=a.phase,status_counts={str(k):sum(x['status']==k for x in results) for k in set(x['status'] for x in results)},quiet_samples=len(quiet_rows),verdict='PENDING_INDEPENDENT_AUDIT')),flush=True)
        metadata=[read(a.out/case['id']/'meta.json') for case in phase['requests']]
        finish=max(x['end_monotonic']for x in metadata)
        clock=dict(origin_monotonic=min(x['start_monotonic']for x in metadata),deadline_monotonic=finish,drained_monotonic=finish,window_kind='finite_quota_intentional_cancellation_not_performance')
        write(a.out/'resource-clock.json',clock)
        resource['drain']=capture_drain(ref['drain_policy'],a.out/'drain')
        resource['status']='CAPTURED'
    finally:
        if began:
            write(a.out/'observation/controller_stop.json',dict(controller_stop_requested_monotonic=time.perf_counter()))
            resource['observation']=observer.stop()
        write(a.out/'resource-capture.json',resource)

if __name__=='__main__':main()
