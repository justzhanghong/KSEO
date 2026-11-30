"""Capture one frozen finite Messages cohort, with owned-resource evidence and no verdict."""
from pathlib import Path
import argparse,gzip,json,threading,time,urllib.error,urllib.request,uuid
from concurrent.futures import ThreadPoolExecutor
from kseo.util import read_json,write_json,file_digest,digest
from kseo.serving_business_load import MailboxObserver,capture_metrics
from kseo.serving_replay_load import parent_binding
from kseo.serving_replay_resource_audit import audit_initial
from kseo.serving_replay_drain import capture as capture_drain
from kseo.serving_messages_measure import measure_messages

def http(url,payload,root,name):
 body=json.dumps(payload,ensure_ascii=False).encode() if payload is not None else None
 request=urllib.request.Request(url,data=body,headers={'Content-Type':'application/json'})
 meta=dict(url=url,payload_sha256=digest(payload) if payload is not None else None,start_monotonic=time.perf_counter())
 try:response=urllib.request.urlopen(request,timeout=300)
 except urllib.error.HTTPError as error:response=error
 with response:raw=response.read();meta.update(http_status=response.status,headers=dict(response.headers))
 p=root/(name+'.body');p.write_bytes(raw);meta.update(body=p.name,body_sha256=file_digest(p),end_monotonic=time.perf_counter());write_json(root/(name+'.meta.json'),meta)
 return meta,json.loads(raw)

def main():
 p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--case',required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();assert a.out.is_absolute()
 c=read_json(a.config);assert c['schema']=='finite_messages_cohort_v1' and c['mode']=='measured' and file_digest(Path(__file__))==c['files']['collector']['sha256']
 for name,x in c['files'].items():assert file_digest(Path(x['path']))==x['sha256'],name
 ref=read_json(Path(c['files']['reference_contract']['path']))
 for name,x in ref['files'].items():assert file_digest(Path(x['path']))==x['sha256'],name
 identity=read_json(Path(ref['files']['identity']['path']));assert identity==c['identity'];parent=parent_binding(ref,identity)
 case=next(x for x in c['cases'] if x['id']==a.case);path=Path(case['path']);assert file_digest(path)==case['sha256']
 if 'finite_samples_per_concurrency' in c:
  assert type(c['finite_samples_per_concurrency']) is int and c['finite_samples_per_concurrency']==3 and case['requests']==3*case['concurrency'],'Day0单轮样本数必须为3×并发'
 with gzip.open(path,'rt') as stream:rows=[json.loads(line) for line in stream if line.strip()]
 assert len(rows)==case['requests'] and len({x['request_id'] for x in rows})==len(rows) and 0<case['concurrency']<=len(rows)
 assert all(x['input_tokens']==100000 and x['payload']['max_tokens']==x['output_budget']==768 and x['payload_sha256']==digest(x['payload']) for x in rows)
 root=a.out;root.mkdir(parents=True,exist_ok=False);write_json(root/'config.json',c);write_json(root/'parent_binding.json',parent)
 base=ref['endpoint'].rsplit('/v1/',1)[0];observer=MailboxObserver(ref['observer'],root/'observation');result=dict(schema='finite_messages_cohort_capture_v1',kind='measured',identity=identity,case_id=case['id'],config_sha256=file_digest(a.config),status='PREPARING',generation_requests=0,model_acceptance=False,independent_audit_required=True,parent_binding=parent);write_json(root/'result.json',result);started=False
 try:
  start=observer.start();start['controller_ready_monotonic']=time.perf_counter();write_json(root/'observation/controller_start.json',start);started=True;result['observer_start']=start;result['initial_resource_verification']=audit_initial(ref,root/'observation')
  count_meta,count=http(base+'/v1/messages/count_tokens',rows[0]['payload'],root,'actual_first_count');assert count_meta['http_status']==200 and count.get('input_tokens')==100000,'Actual count mismatch: stop before generation'
  for name in ('frontend_admission','model_admission'):
   _,v=http(ref['drain_policy']['targets'][name]['url'],None,root,name+'_before');assert v['active_requests']==v['reserved_tokens']==0
  result['metrics_before']={name:capture_metrics(url,root/(name+'_before.prom')) for name,url in ref['metrics_urls'].items()}
  packets=root/'requests';packets.mkdir();origin=time.perf_counter();lock=threading.Lock();iterator=iter(enumerate(rows));barrier=threading.Barrier(case['concurrency']);result['status']='CAPTURING';write_json(root/'result.json',result)
  def worker():
   barrier.wait()
   while True:
    with lock:
     try:ordinal,row=next(iterator)
     except StopIteration:return
     directory=packets/str(ordinal).zfill(5);directory.mkdir();transport='finite-'+uuid.uuid4().hex;dispatch=dict(ordinal=ordinal,monotonic=time.perf_counter(),source_request_id=row['request_id'],source_session=row['source_profile']['session'],transport_request_id=transport,wire_payload_sha256=digest({**row['payload'],'stream':True}));write_json(directory/'dispatch.json',dispatch);result['generation_requests']+=1;write_json(root/'result.json',result)
    raw=measure_messages({**row,'request_id':transport},base+'/v1/messages',timeout=c['request_timeout_seconds']);write_json(directory/'raw.json',raw)
  with ThreadPoolExecutor(max_workers=case['concurrency']) as pool:
   futures=[pool.submit(worker) for _ in range(case['concurrency'])]
   for future in futures:future.result()
  end=time.perf_counter();write_json(root/'clock.json',dict(origin_monotonic=origin,deadline_monotonic=end,drained_monotonic=end,window_kind='finite_all_requests_completed_not_fixed_duration',request_timeout_seconds=c['request_timeout_seconds']))
  result['drain']=capture_drain(ref['drain_policy'],root/'drain');result['metrics_after']={name:capture_metrics(url,root/(name+'_after.prom')) for name,url in ref['metrics_urls'].items()}
  for name in ('frontend_admission','model_admission'):http(ref['drain_policy']['targets'][name]['url'],None,root,name+'_after')
  result['status']='CAPTURED'
 except BaseException as e:result.update(status='CAPTURE_FAILED',error_type=type(e).__name__,error=str(e));raise
 finally:
  if started:
   write_json(root/'observation/controller_stop.json',dict(controller_stop_requested_monotonic=time.perf_counter()));result['observation']=observer.stop()
  write_json(root/'result.json',result)
 print(json.dumps(dict(case_id=case['id'],status=result['status'],generation_requests=result['generation_requests'],verdict='PENDING_INDEPENDENT_AUDIT')),flush=True)
if __name__=='__main__':main()
