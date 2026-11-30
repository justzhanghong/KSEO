"""Read original finite-cohort SSE/count/admission/physical bytes; never sends HTTP."""
from pathlib import Path
import argparse,base64,gzip,hashlib,itertools,json,math
from kseo.util import read_json,write_json,file_digest,digest
from kseo.serving_replay_request_audit import audit_request
from kseo.serving_replay_audit import native_accounting,resource_observation
from kseo.serving_replay_resource_audit import audit_initial
from kseo.serving_business import requests_summary

def body(root,name):
 m=read_json(root/(name+'.meta.json'));p=root/m['body'];assert p.parent==root and file_digest(p)==m['body_sha256'];return m,json.loads(p.read_bytes())

def audit(config_path,case_id,root,out):
 assert root.is_absolute() and out.is_absolute() and not out.exists()
 c=read_json(config_path);assert c['schema']=='finite_messages_cohort_v1' and c['mode']=='measured' and file_digest(Path(__file__))==c['files']['auditor']['sha256']
 for name,x in c['files'].items():assert file_digest(Path(x['path']))==x['sha256'],name
 ref=read_json(Path(c['files']['reference_contract']['path']))
 for name,x in ref['files'].items():assert file_digest(Path(x['path']))==x['sha256'],name
 identity=read_json(Path(ref['files']['identity']['path']));assert identity==c['identity'];prior=read_json(Path(c['files']['reference_audit']['path']));assert prior['raw_evidence_valid'] and prior['identity']==identity
 case=next(x for x in c['cases'] if x['id']==case_id);path=Path(case['path']);assert file_digest(path)==case['sha256']
 if 'finite_samples_per_concurrency' in c:
  assert type(c['finite_samples_per_concurrency']) is int and c['finite_samples_per_concurrency']==3 and case['requests']==3*case['concurrency'],'Day0单轮样本数必须为3×并发'
 with gzip.open(path,'rt') as stream:rows=[json.loads(x) for x in stream if x.strip()]
 assert len(rows)==case['requests'] and len({x['request_id'] for x in rows})==len(rows)
 with gzip.open(Path(c['files']['source_payloads']['path']),'rt') as stream:
  originals=[json.loads(x) for x in itertools.islice(stream,case['source_start'],case['source_start']+case['requests'])]
 assert len(originals)==len(rows) and all(digest(original['payload'])==row['payload_sha256']==row['original_payload_sha256'] and original['input_tokens']==row['input_tokens'] for original,row in zip(originals,rows))
 result=read_json(root/'result.json');assert result['status']=='CAPTURED' and result['generation_requests']==len(rows) and result['config_sha256']==file_digest(config_path) and result['identity']==identity and result['case_id']==case_id and read_json(root/'config.json')==c
 binding=dict(parent_run_id=identity['parent_run_id'],deployment_id=identity['deployment_id'],api_result_sha256=file_digest(Path(ref['files']['parent_api_result']['path'])),parent_process_live=True);assert result['parent_binding']==read_json(root/'parent_binding.json')==binding
 count_meta,count=body(root,'actual_first_count');assert count_meta['http_status']==200 and count_meta['payload_sha256']==digest(rows[0]['payload']) and count['input_tokens']==100000
 clock=read_json(root/'clock.json');assert clock['deadline_monotonic']==clock['drained_monotonic'] and clock['window_kind']=='finite_all_requests_completed_not_fixed_duration'
 assert len(list((root/'requests').iterdir()))==len(rows)
 canonical=[]
 for ordinal,row in enumerate(rows):
  assert row['input_tokens']==100000 and row['output_budget']==row['payload']['max_tokens']==768 and row['payload_sha256']==digest(row['payload'])
  directory=root/'requests'/str(ordinal).zfill(5);raw=read_json(directory/'raw.json');dispatch=read_json(directory/'dispatch.json');assert dispatch['ordinal']==ordinal and raw['end_monotonic']<=clock['drained_monotonic']
  value=audit_request(row,raw,dispatch,origin=clock['origin_monotonic'],deadline=clock['deadline_monotonic'],context=c['context'],cache_profile=c['cache_profile']);value['identity']=identity
  if value['status']=='http_429':
   error_body=base64.b64decode(raw['http_error_body_base64'],validate=True);error=json.loads(error_body)
   assert hashlib.sha256(error_body).hexdigest()==raw['http_error_body_sha256'] and raw['http_error_content_type'].split(';')[0]=='application/json'
   assert error.get('type')=='error' and error['error']['type']=='rate_limit_error' and error['error']['message']=='admission capacity exceeded' and error.get('request_id')==raw['request_id']
   value['typed_admission_overload_verified']=True
  canonical.append(value)
 out.mkdir();canonical_path=out/'requests.jsonl';canonical_path.write_text(''.join(json.dumps(x,ensure_ascii=False,separators=(',',':'))+'\n' for x in canonical))
 business=read_json(Path(ref['files']['business_contract']['path']));statistics=requests_summary(canonical_path,business,standard=True,expected_identity=identity);assert statistics['sent']==len(rows) and statistics['peak_inflight']<=case['concurrency']
 initial=audit_initial(ref,root/'observation');assert initial==result['initial_resource_verification'];native=native_accounting(ref,root,result,canonical);resources=resource_observation(ref,root,result,clock)
 issues=[]
 if not native['complete']:issues.append('native_counter_accounting')
 if not resources['complete'] or any(resources.get(k)!=0 for k in ('oom','process_restarts','hangs','leaks')):issues.append('physical_resource_window')
 success=statistics['counts'].get('success',0)
 for name in ('frontend_admission','model_admission'):
  bm,b=body(root,name+'_before');am,a=body(root,name+'_after');assert bm['http_status']==am['http_status']==200 and bm['url']==am['url']==ref['drain_policy']['targets'][name]['url']
  if any(a[k]!=0 for k in ('active_requests','reserved_tokens')) or any(a[k]-b[k]!=success for k in ('acquired_total','released_total')):issues.append(name+'_reservation_accounting')
 actual_target=statistics['peak_inflight']==case['concurrency']
 if not actual_target:issues.append('target_concurrency_not_observed')
 successful=[x for x in canonical if x['status']=='success'];window=clock['drained_monotonic']-clock['origin_monotonic'];assert window>0
 inp=sum(x['input_tokens'] for x in successful);outputs=sum(x['output_tokens'] for x in successful);gpus=len(identity['gpu_uuids']);window_stats=dict(window_seconds=window,gpu_count=gpus,completed_requests=success,fixed256_requests=sum(x['output_tokens']==256 for x in successful),fixed768_requests=sum(x['output_tokens']==768 for x in successful),output_tokens_per_second=outputs/window,total_tokens_per_second=(inp+outputs)/window,total_tpgs=(inp+outputs)/window/gpus)
 passed=not issues and statistics['thresholds_passed'];receipt=dict(kind='measured',role='evaluator',identity=identity,case_id=case_id,case=case,raw_evidence_valid=True,measurement_verified=not issues,passed=passed,verdict='通过' if passed else '不通过' if not issues else '证据不足',issues=issues,statistics=statistics,window_performance=window_stats,native_accounting=native,resource_observation=resources,actual_target_concurrency_observed=actual_target,requests=dict(path=str(canonical_path),sha256=file_digest(canonical_path)),contract_sha256=file_digest(config_path),auditor_sha256=file_digest(Path(__file__)),evidence=[dict(path=str(p.relative_to(root)),sha256=file_digest(p)) for p in sorted(root.rglob('*')) if p.is_file()],model_requests_sent_in_audit=0,scope='Finite 100000-input/original768-output concurrency ladder; actual natural cache usage, no prewarming. Not a 900s steady standard,3h stability,20m cold Agent DAG curve or production capacity approval.')
 write_json(out/'audit.json',receipt);return receipt

def main():
 p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--case',required=True);p.add_argument('--run',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();v=audit(a.config,a.case,a.run,a.out);print(json.dumps(dict(case_id=a.case,measurement_verified=v['measurement_verified'],verdict=v['verdict'],requests=v['statistics']['sent'],issues=v['issues'],model_requests_sent=0)),flush=True)
if __name__=='__main__':main()
