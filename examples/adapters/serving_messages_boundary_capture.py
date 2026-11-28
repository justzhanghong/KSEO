"""Capture one frozen native Messages boundary case, without assigning PASS."""
from pathlib import Path
import argparse,json,time,urllib.error,urllib.request,uuid
from kseo.util import read_json,write_json,file_digest,digest
from kseo.serving_business_load import MailboxObserver,capture_metrics
from kseo.serving_replay_load import parent_binding
from kseo.serving_replay_resource_audit import audit_initial
from kseo.serving_replay_drain import capture as capture_drain
from kseo.serving_messages_measure import measure_messages

def capture_http(url,payload,root,name):
    body=json.dumps(payload,ensure_ascii=False).encode() if payload is not None else None
    request=urllib.request.Request(url,data=body,headers={'Content-Type':'application/json'})
    meta=dict(url=url,payload_sha256=digest(payload) if payload is not None else None,start_monotonic=time.perf_counter())
    try:response=urllib.request.urlopen(request,timeout=300)
    except urllib.error.HTTPError as error:response=error
    with response:raw=response.read();meta.update(http_status=response.status,headers=dict(response.headers))
    path=root/(name+'.body');path.write_bytes(raw)
    meta.update(body=path.name,body_sha256=file_digest(path),end_monotonic=time.perf_counter());write_json(root/(name+'.meta.json'),meta)
    return meta,json.loads(raw)

def validate_files(config):
    for name,record in config['files'].items():
        assert file_digest(Path(record['path']))==record['sha256'],name+' frozen file changed'
    reference=read_json(Path(config['files']['reference_contract']['path']))
    for name,record in reference['files'].items():
        assert file_digest(Path(record['path']))==record['sha256'],name+' reference file changed'
    assert type(config['context']) is int and config['context']==read_json(Path(reference['files']['business_contract']['path']))['standard']['context_tokens']
    return reference

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);p.add_argument('--case',required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    config=read_json(a.config);assert config['schema']=='native_messages_boundary_v2' and config['mode']=='measured'
    assert file_digest(Path(__file__))==config['files']['collector']['sha256']
    reference=validate_files(config);identity=read_json(Path(reference['files']['identity']['path']));assert identity==config['identity']
    parent=parent_binding(reference,identity)
    case=next(c for c in config['cases'] if c['id']==a.case);row=read_json(Path(case['path']));assert file_digest(Path(case['path']))==case['sha256']
    assert row['payload_sha256']==digest(row['payload']) and row['payload']['max_tokens']==case['output_budget']
    base=reference['endpoint'].rsplit('/v1/',1)[0];root=a.out;root.mkdir(parents=True,exist_ok=False)
    write_json(root/'config.json',config);write_json(root/'row.json',row);write_json(root/'parent_binding.json',parent)
    observer=MailboxObserver(reference['observer'],root/'observation')
    result=dict(schema='native_messages_boundary_capture_v2',kind='measured',identity=identity,case_id=case['id'],config_sha256=file_digest(a.config),
        status='PREPARING',generation_requests=0,model_acceptance=False,independent_audit_required=True,parent_binding=parent)
    write_json(root/'result.json',result);started=False
    try:
        start=observer.start();start['controller_ready_monotonic']=time.perf_counter();write_json(root/'observation/controller_start.json',start);started=True
        result['observer_start']=start;result['initial_resource_verification']=audit_initial(reference,root/'observation')
        meta,count=capture_http(base+'/v1/messages/count_tokens',row['payload'],root,'actual_count')
        assert meta['http_status']==200 and count.get('input_tokens')==row['input_tokens'],'Actual native Messages token count differs; do not send generation'
        for name in ('frontend_admission','model_admission'):
            capture_http(reference['drain_policy']['targets'][name]['url'],None,root,name+'_before')
        result['metrics_before']={name:capture_metrics(url,root/(name+'_before.prom')) for name,url in reference['metrics_urls'].items()}
        origin=time.perf_counter();transport='native-boundary-'+uuid.uuid4().hex
        dispatch=dict(monotonic=origin,source_request_id=row['request_id'],source_session=row['source_profile']['session'],transport_request_id=transport,wire_payload_sha256=digest({**row['payload'],'stream':True}))
        write_json(root/'dispatch.json',dispatch);result.update(status='CAPTURING',generation_requests=1);write_json(root/'result.json',result)
        raw=measure_messages({**row,'request_id':transport},base+'/v1/messages',timeout=config['request_timeout_seconds']);write_json(root/'raw.json',raw)
        drained=time.perf_counter();write_json(root/'clock.json',dict(origin_monotonic=origin,deadline_monotonic=drained,request_deadline_monotonic=origin+config['request_timeout_seconds'],drained_monotonic=drained))
        result['drain']=capture_drain(reference['drain_policy'],root/'drain')
        result['metrics_after']={name:capture_metrics(url,root/(name+'_after.prom')) for name,url in reference['metrics_urls'].items()}
        for name in ('frontend_admission','model_admission'):
            capture_http(reference['drain_policy']['targets'][name]['url'],None,root,name+'_after')
        result.update(status='CAPTURED',actual_http_status=raw.get('http_status'),generation_capture_status=raw.get('status'))
    except BaseException as error:
        result.update(status='CAPTURE_FAILED',error_type=type(error).__name__,error=str(error));raise
    finally:
        if started:
            stop=dict(controller_stop_requested_monotonic=time.perf_counter());write_json(root/'observation/controller_stop.json',stop)
            result['observation']=observer.stop()
        write_json(root/'result.json',result)
    print(json.dumps(dict(case_id=case['id'],status=result['status'],generation_requests=result['generation_requests'],verdict='PENDING_INDEPENDENT_AUDIT')),flush=True)

if __name__=='__main__':main()
