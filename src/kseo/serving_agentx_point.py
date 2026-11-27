"""Fixed-window AgentX HTTP collector; external cold/resource audit is mandatory."""
from pathlib import Path
import argparse,concurrent.futures,hashlib,json,os,time,urllib.parse
from .serving_agentx_engine import GraphReplay
from .serving_agentx_transport import Workload,capture,read,sha,write

def process_live(value):
    p=Path('/proc')/str(value['pid'])/'stat'
    if not p.exists():return False
    fields=p.read_text().rsplit(')',1)[1].split()
    return fields[0]!='Z' and fields[19]==str(value['start_ticks'])

def verify(config):
    assert config['mode'] in ('measured','synthetic')
    duration=config['duration_seconds'];assert type(duration)in(int,float) and duration>0
    if config['mode']=='measured':
        assert duration==1200 and config['phase']=='best_final_curve' and config['identity']['workflow']=='best'
        assert type(config['concurrency'])is int and config['concurrency']>=4 and config['concurrency']%4==0
        assert config['gpu_count']==config['identity']['active_gpu_count']==len(config['identity']['gpu_uuids']) and config['gpu_count']>0
        assert config['endpoint']==config['identity']['endpoint'] and process_live(config['parent_process'])
        for name in ['cold_start_evidence','observer_ready','selection_evidence']:
            asset=config[name];assert sha(asset['path'])==asset['sha256']
        cold=read(config['cold_start_evidence']['path']);assert cold['passed'] and cold['case_id']==config['case_id'] and cold['native_idle_counters_zero'] and cold['epoch']==config['cache_epoch']
        assert config['max_http_inflight']>=config['concurrency']
        from .serving_agentx_auditor import audit_policy
        assert 'dataset_policy' in config['assets']
        audit_policy(config)
    else:assert 0<duration<=5,'CPU synthetic HTTP fixture is limited to five seconds'
    url=urllib.parse.urlsplit(config['endpoint']);assert url.scheme in ['http','https'] and url.path.endswith('/v1/completions') and not(url.username or url.password or url.query or url.fragment)
    if config.get('api_key_env'):assert os.environ.get(config['api_key_env'])

def execute(config,out,workload=None):
    verify(config);out=Path(out);assert not out.exists();workload=workload or Workload(config['assets']);out.mkdir();(out/'raw').mkdir();write(out/'task.json',config)
    state=dict(kind=config['mode'],status='PREPARING',identity=config.get('identity'),case_id=config['case_id'],configured_root_concurrency=config['concurrency'],window_seconds=config['duration_seconds'],cache_epoch=config.get('cache_epoch'),measurement_verified=False,independent_audit_required=True,model_acceptance=False,requests=0,retries=0)
    write(out/'result.json',state);futures={};records=[];local_error=None;stop_observed=None;origin=time.monotonic();engine=GraphReplay(workload.graphs,concurrency=config['concurrency'],start=origin,window_seconds=config['duration_seconds'],max_http_inflight=config['max_http_inflight'],seed=config['seed'],context_length=workload.context_length);write(out/'window.json',dict(origin_monotonic=origin,deadline_monotonic=engine.deadline));state.update(status='RUNNING',started_wall=time.time());write(out/'result.json',state)
    events=(out/'events.jsonl').open('x');requests=(out/'requests.jsonl').open('x');serial=0
    def flush_events():
        for event in engine.drain_events():events.write(json.dumps(event,separators=(',',':'))+'\n')
        events.flush()
    try:
      with concurrent.futures.ThreadPoolExecutor(max_workers=config['max_http_inflight'])as pool:
        while True:
            completed=[future for future in futures if future.done()]
            for future in completed:
                work,directory=futures.pop(future);record=future.result();engine.complete_request(work['handle'],end_monotonic=record['end_monotonic'],status=record['status'],posted=record['posted'])
                reference=dict(path=str(directory.relative_to(out)),meta_sha256=sha(directory/'meta.json'),record_id=record['id'],posted=record['posted']);records.append(reference)
                if record['posted']:
                    row={key:record.get(key)for key in ['id','status','http_status','start_monotonic','first_output_monotonic','end_monotonic','input_tokens','output_tokens','cache_read_tokens','instance_id','node_id','trace_ordinal','source_path','request_wire_sha256','original_output_budget']};row['raw']=reference;requests.write(json.dumps(row,separators=(',',':'))+'\n');requests.flush()
            now=time.monotonic()
            if now>=engine.deadline and stop_observed is None:stop_observed=now
            for work in engine.ready_requests(now):
                directory=out/'raw'/str(serial).zfill(7);serial+=1;future=pool.submit(capture,work,workload,config,directory);futures[future]=(work,directory)
            flush_events();now=time.monotonic()
            if now>=engine.deadline and not futures:break
            pause=min(.05,max(0,min(engine.next_due(),engine.deadline)-now)) if now<engine.deadline else .05
            if futures:concurrent.futures.wait(tuple(futures),timeout=pause,return_when=concurrent.futures.FIRST_COMPLETED)
            elif pause>0:time.sleep(pause)
    except BaseException as exc:
        local_error=dict(type=type(exc).__name__,message=str(exc));raise
    finally:
        flush_events();events.close();requests.close();write(out/'capture_index.json',records);write(out/'scheduler_state.json',engine.snapshot());write(out/'completed_trees.json',engine.completed)
        state.update(status='INCOMPLETE'if local_error else'COLLECTED',requests=sum(r['posted']for r in records),not_dispatched=sum(not r['posted']for r in records),local_error=local_error,observed_window_close_monotonic=stop_observed,drained_monotonic=time.monotonic(),scheduler=engine.snapshot(),request_rows_sha256=sha(out/'requests.jsonl'),events_sha256=sha(out/'events.jsonl'),parent_process_live_after=process_live(config['parent_process'])if config.get('parent_process')else None)
        if config['mode']=='measured':
            for asset in config['assets'].values():assert sha(asset['path'])==asset['sha256']
        write(out/'result.json',state)
    return state

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();config=read(a.config);assert config['mode']=='measured','CLI only collects an explicit measured contract; synthetic fixtures call execute directly';print(json.dumps(execute(config,a.out)),flush=True)
if __name__=='__main__':main()
