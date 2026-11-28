"""Separate raw-body evaluator for Messages429, reservations and real cancellation."""
from pathlib import Path
import argparse,hashlib,json,math
from kseo.serving_native_queues import queues, idle
from kseo.serving_replay_audit import resource_observation
from kseo.serving_replay_resource_audit import audit_initial
read=lambda p:json.loads(p.read_text())
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    p=argparse.ArgumentParser();p.add_argument('--contract',type=Path,required=True);p.add_argument('--phase',required=True);p.add_argument('--run',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();assert not a.out.exists()
    task=read(a.contract);phase=next(x for x in task['phases'] if x['id']==a.phase);checks={};cases={};root=a.run;capacity=min(task['max_requests'],task['max_reserved_tokens']//task['native_context']);cohort=len(phase['requests']);assert 0<capacity<cohort
    assert sha(Path(__file__))==task['auditor_sha256']
    for asset in task['assets']:assert sha(Path(asset['path']))==asset['sha256']
    binding=read(root/'identity.json');checks['deployment_binding']=binding==dict(contract_sha256=sha(a.contract),identity=task['identity'],phase=a.phase)
    counts={};rejected=accepted=0
    for case in phase['requests']:
        d=root/case['id'];m=read(d/'meta.json');request=read(d/'request.json');payload=read(a.contract.parent/case['payload_file']);body=(d/'response.bin').read_bytes();local={}
        count=read(a.contract.parent/case['token_count_file']);original_count=read(a.contract.parent/case['token_count_response'])
        local['actual_count_and_budget']=count['status']==200 and count['response_sha256']==sha(a.contract.parent/case['token_count_response']) and original_count['input_tokens']==case['input_tokens'] and request['max_tokens']+case['input_tokens']==task['native_context']
        count_request_path=a.contract.parent/Path(case['token_count_response']).as_posix().replace('.response.json','.request.json')
        token_request=read(count_request_path)
        local['counted_payload_identity']=count['request_sha256']==sha(count_request_path) and {k:v for k,v in token_request.items() if k!='max_tokens'}=={k:v for k,v in request.items() if k!='max_tokens'} and count['url']==phase['url']+'/count_tokens'
        local['unchanged_request']=request==payload and m['request_sha256']==sha(d/'request.json') and m['request_id']==case['request_id'] and m['url']==phase['url']
        local['response_integrity']=m['response_sha256']==sha(d/'response.bin') and m['exception'] is None
        status=m['status'];counts[str(status)]=counts.get(str(status),0)+1
        if status==429:
            rejected+=1
            try:value=json.loads(body)
            except (ValueError,UnicodeError):value={}
            local['typed_429']=value.get('type')=='error' and value.get('error',{}).get('type')=='rate_limit_error' and value.get('error',{}).get('message')=='admission capacity exceeded' and value.get('request_id')==case['request_id']
            local['no_fake_success']='usage' not in value and 'content' not in value and not m['intentional_cancel']
        elif status==200:
            accepted+=1;events=[]
            for item in m['line_times']:
                line=body[item['offset']:item['offset']+item['length']]
                if line.startswith(b'data:'):events.append(json.loads(line[5:]))
            local['real_generated_stream']=any(e.get('type')=='content_block_delta' and any(e.get('delta',{}).get(k) for k in ('text','thinking','partial_json')) for e in events)
            local['intentional_cancellation']=m['intentional_cancel'] and m['first_output_monotonic'] is not None and m['first_output_monotonic']<=m['cancel_monotonic']<=m['end_monotonic']
            local['partial_not_success']=not any(e.get('type') in ('error','message_stop') for e in events)
        else:local['expected_status']=False
        cases[case['id']]=dict(passed=all(local.values()),status=status,checks=local)
    checks['all_originals']=len(cases)==cohort and all(c['passed'] for c in cases.values())
    checks['quota_exercised']=accepted==capacity and rejected==cohort-capacity and set(counts)=={'200','429'}
    rows=read(root/'monitor_index.json');snapshots=[];peak={name:0 for name in ('model_admission','frontend_admission')};bounds=True
    for row in rows:
        parsed={}
        for name,record in row['values'].items():
            f=root/record['path'];meta=record['meta'];bounds&=sha(f)==meta['body_sha256'] and meta['status']==200 and meta['error'] is None
            if name.endswith('_admission'):
                v=read(f);parsed[name]=v;peak[name]=max(peak[name],v['active_requests'])
                bounds&=0<=v['active_requests']<=task['max_requests'] and 0<=v['reserved_tokens']<=task['max_reserved_tokens'] and v['reserved_tokens']==v['active_requests']*task['native_context'] and v['acquired_total']-v['released_total']==v['active_requests']
            elif name=='native_metrics':
                validated=queues(f.read_text(),task['native_engine_ids'],task['served_model'])
                parsed[name]=list(validated.values())
        snapshots.append((row['label'],parsed))
    def quiet(row):return all(row[n]['active_requests']==row[n]['reserved_tokens']==0 and row[n]['acquired_total']==row[n]['released_total'] for n in peak) and len(row['native_metrics'])==2*len(task['native_engine_ids']) and all(x==0 for x in row['native_metrics'])
    checks['initial_idle']=snapshots[0][0]=='before' and quiet(snapshots[0][1])
    checks['reservation_bounds']=bounds
    checks['observed_capacity']=peak['model_admission']==capacity and (phase['id']=='model-service' or peak['frontend_admission']==capacity)
    checks['drained_no_leak']=len(snapshots)>=task['quiet_samples'] and all(label=='drain' and quiet(row) for label,row in snapshots[-task['quiet_samples']:])
    first=snapshots[0][1];last=snapshots[-1][1]
    for name in peak:
        expected=accepted if name=='model_admission' or phase['id']=='gateway-entry' else 0
        checks[name+'_balanced']=last[name]['acquired_total']-first[name]['acquired_total']==last[name]['released_total']-first[name]['released_total']==expected
    target='model_admission' if phase['id']=='model-service' else 'frontend_admission'
    checks['rejections_accounted']=last[target]['rejected_total']-first[target]['rejected_total']==rejected
    checks['single_cohort_no_retry']=read(root/'release_trigger.json')['reason']=='all_headers_and_accepted_first_output' and len(list(root.glob('*/request.json')))==cohort
    ref=read(Path(task['reference_contract']['path']));assert sha(Path(task['reference_contract']['path']))==task['reference_contract']['sha256']
    for item in ref['files'].values():assert sha(Path(item['path']))==item['sha256']
    resource=read(root/'resource-capture.json');assert resource['identity']==task['identity']and resource['status']=='CAPTURED'
    checks['initial_owned_processes']=audit_initial(ref,root/'observation')==resource['initial_resource_verification']
    physical=resource_observation(ref,root,resource,read(root/'resource-clock.json'))
    checks['whole_owned_GPU_process_window']=len(task['identity']['gpu_uuids'])==len(ref['observer']['gpu_uuids']) and physical['complete']and all(physical.get(k)==0 for k in['oom','process_restarts','hangs','leaks'])
    checks['all_frozen_native_engine_queues']=bool(task['native_engine_ids'])and len(snapshots[0][1]['native_metrics'])==2*len(task['native_engine_ids'])
    files=[dict(path=str(p.relative_to(root)),sha256=sha(p)) for p in sorted(root.rglob('*')) if p.is_file()]
    value=dict(kind='measured',role='evaluator',identity=task['identity'],case_id='messages-quota-'+phase['id'],passed=all(checks.values()),checks=checks,cases=cases,status_counts=counts,peak_active_requests=peak,resource_observation=physical,native_engine_ids=task['native_engine_ids'],contract_sha256=sha(a.contract),auditor_sha256=sha(Path(__file__)),evidence=files,scope='Actual frozen Messages cohort, legal original full native budget; accepted generated streams intentionally canceled and excess requests independently checked for typed429; no generation success or stability credit')
    a.out.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n');print(json.dumps({k:value[k] for k in ['passed','checks','status_counts','peak_active_requests']}),flush=True)
    raise SystemExit(0 if value['passed'] else 2)
if __name__=='__main__':main()
