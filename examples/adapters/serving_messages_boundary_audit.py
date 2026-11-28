"""Re-read original Messages SSE/error/count/admission/resource bytes; issue no HTTP."""
from pathlib import Path
import argparse,json
from kseo.util import read_json,write_json,file_digest,digest
from kseo.serving_replay_request_audit import audit_request
from kseo.serving_replay_audit import native_accounting,resource_observation
from kseo.serving_replay_resource_audit import audit_initial

def body(root,name):
    meta=read_json(root/(name+'.meta.json'));path=root/meta['body'];assert path.parent==root and file_digest(path)==meta['body_sha256']
    return meta,json.loads(path.read_bytes())

def audit(config_path,case_id,root):
    config=read_json(config_path);assert config['schema']=='native_messages_boundary_v2' and config['mode']=='measured'
    assert file_digest(Path(__file__))==config['files']['auditor']['sha256']
    for name,record in config['files'].items():assert file_digest(Path(record['path']))==record['sha256'],name+' frozen file changed'
    reference=read_json(Path(config['files']['reference_contract']['path']))
    for name,record in reference['files'].items():assert file_digest(Path(record['path']))==record['sha256'],name+' reference file changed'
    assert type(config['context']) is int and config['context']==read_json(Path(reference['files']['business_contract']['path']))['standard']['context_tokens']
    identity=read_json(Path(reference['files']['identity']['path']));assert identity==config['identity']
    previous=read_json(Path(config['files']['reference_audit']['path']));assert previous['role']=='evaluator' and previous['kind']=='measured' and previous['raw_evidence_valid'] and previous['identity']==identity
    case=next(c for c in config['cases'] if c['id']==case_id);row=read_json(Path(case['path']));assert file_digest(Path(case['path']))==case['sha256']
    assert read_json(root/'config.json')==config and read_json(root/'row.json')==row and row['payload_sha256']==digest(row['payload'])
    assert type(row['input_tokens']) is int and row['input_tokens']>0 and type(row['payload']['max_tokens']) is int and row['payload']['max_tokens']>0
    assert case['expected'] in ('success','context_rejected') and (case['expected']=='success')==(row['input_tokens']+row['payload']['max_tokens']<=config['context'])
    result=read_json(root/'result.json');assert result['config_sha256']==file_digest(config_path) and result['identity']==identity and result['case_id']==case_id
    binding=dict(parent_run_id=identity['parent_run_id'],deployment_id=identity['deployment_id'],api_result_sha256=file_digest(Path(reference['files']['parent_api_result']['path'])),parent_process_live=True)
    assert result['parent_binding']==read_json(root/'parent_binding.json')==binding
    issues=[];canonical=None;native=None;resources=None
    if result['status']!='CAPTURED' or result['generation_requests']!=1:issues.append('capture_incomplete')
    else:
        count_meta,count=body(root,'actual_count');base=reference['endpoint'].rsplit('/v1/',1)[0]
        assert count_meta['url']==base+'/v1/messages/count_tokens' and count_meta['payload_sha256']==digest(row['payload'])
        if count_meta['http_status']!=200 or type(count.get('input_tokens')) is not int or count['input_tokens']!=row['input_tokens']:issues.append('actual_token_count')
        assert case['output_budget']==row['output_budget']==row['payload']['max_tokens'] and case['input_tokens']==row['input_tokens']
        clock=read_json(root/'clock.json');raw=read_json(root/'raw.json');dispatch=read_json(root/'dispatch.json')
        assert dispatch['monotonic']==clock['origin_monotonic'] and raw['end_monotonic']<=clock['drained_monotonic']
        assert clock['deadline_monotonic']==clock['drained_monotonic'] and clock['request_deadline_monotonic']==clock['origin_monotonic']+config['request_timeout_seconds']
        canonical=audit_request(row,raw,dispatch,origin=clock['origin_monotonic'],deadline=clock['request_deadline_monotonic'],context=config['context'],cache_profile=config['cache_profile'])
        if canonical['status']!=case['expected']:issues.append('original_budget_or_context_semantics')
        if case['expected']=='success':
            if canonical.get('output_tokens')!=case['output_budget'] or canonical['input_tokens']+canonical.get('output_tokens',0)!=config['context']:issues.append('exact_native_context_usage')
        elif row['input_tokens']+row['payload']['max_tokens']<=config['context']:issues.append('rejection_not_original_over_budget')
        initial=audit_initial(reference,root/'observation')
        if initial!=result['initial_resource_verification']:issues.append('initial_scope_changed')
        native=native_accounting(reference,root,result,[canonical]);resources=resource_observation(reference,root,result,clock)
        if not native['complete']:issues.append('native_counter_accounting')
        if not resources['complete'] or any(resources.get(k)!=0 for k in ('oom','process_restarts','hangs','leaks')):issues.append('resource_window')
        expected=1 if case['expected']=='success' else 0
        for name in ('frontend_admission','model_admission'):
            before_meta,before=body(root,name+'_before');after_meta,after=body(root,name+'_after')
            assert before_meta['url']==after_meta['url']==reference['drain_policy']['targets'][name]['url']
            if (before_meta['http_status']!=200 or after_meta['http_status']!=200
                    or any(after.get(k)!=0 for k in ('active_requests','reserved_tokens'))
                    or after.get('acquired_total',-1)-before.get('acquired_total',0)!=expected
                    or after.get('released_total',-1)-before.get('released_total',0)!=expected):issues.append(name+'_reservation_release')
    return dict(kind='measured',role='evaluator',identity=identity,case_id=case_id,passed=not issues,issues=issues,
        contract_sha256=file_digest(config_path),auditor_sha256=file_digest(Path(__file__)),independent_protocol=canonical,native_accounting=native,resource_observation=resources,
        model_requests_sent_in_audit=0,scope='Current-deployment native Messages boundary / original-budget typed rejection; no clipping, no long-text accuracy or production approval claim',
        evidence=[dict(path=str(p.relative_to(root)),sha256=file_digest(p)) for p in sorted(root.rglob('*')) if p.is_file()])

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);p.add_argument('--case',required=True);p.add_argument('--run',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();assert not a.out.exists()
    proof=audit(a.config,a.case,a.run);write_json(a.out,proof);print(json.dumps(dict(case_id=a.case,passed=proof['passed'],issues=proof['issues'],model_requests_sent=0)),flush=True)
    raise SystemExit(0 if proof['passed'] else 2)

if __name__=='__main__':main()
