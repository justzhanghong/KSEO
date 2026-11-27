"""Local next-token distribution oracle; no claim of full model accuracy.

Inputs, control responses and tolerances are frozen outside candidate source.
Cold/warm responses and actual cache counters remain auditable HTTP evidence.
"""
import argparse
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import time
import urllib.error
import urllib.request
import uuid

from .util import file_digest,read_json,write_json


from .serving_cache_probe import cache_engine_count,cache_phases

def observation(body,input_tokens):
    value=json.loads(body);usage=value['usage'];choice=value['choices'][0];probs=choice['logprobs'];tokens=probs['tokens'];scores=probs['token_logprobs'];top=probs['top_logprobs']
    cached=(usage.get('prompt_tokens_details') or {}).get('cached_tokens',usage.get('prompt_cache_hit_tokens'))
    if usage.get('prompt_tokens')!=input_tokens or usage.get('completion_tokens')!=1 or type(cached) is not int or not 0<=cached<=input_tokens or choice.get('finish_reason')!='length':raise ValueError('oracle usage/finish invalid')
    if len(tokens)!=1 or len(scores)!=1 or len(top)!=1 or not top[0] or not all(type(x) in (int,float) and math.isfinite(x) for x in [scores[0],*top[0].values()]):raise ValueError('oracle requires real finite first-token logprobs')
    return dict(token=tokens[0],logprob=scores[0],top=top[0],cache_read_tokens=cached,input_tokens=input_tokens)


def _compare(samples,controls,contract):
    if set(samples)!=set(controls):return dict(passed=False,reason='sample_coverage')
    differences=[];mismatches=0;issues=[]
    for key,sample in samples.items():
        control=controls[key];token=control['token'];value=sample['top'].get(token)
        if value is None:issues.append('control_token_missing_from_topk');continue
        differences.append(abs(value-control['logprob']));mismatches+=sample['token']!=token
    mean=math.fsum(differences)/len(differences) if differences else None;maximum=max(differences,default=None)
    mismatch_rate=mismatches/len(samples) if samples else None
    passed=bool(samples) and not issues and mean is not None and maximum<=contract['max_abs_logprob_delta'] and mean<=contract['mean_abs_logprob_delta'] and mismatch_rate<=contract['max_top1_mismatch_fraction']
    return dict(passed=passed,issues=issues,samples=len(samples),mean_abs_logprob_delta=mean,max_abs_logprob_delta=maximum,top1_mismatches=mismatches,top1_mismatch_fraction=mismatch_rate,basis='local first-token distribution sanity; not full accuracy evaluation')


def compare(samples,controls,contract):
    phases=cache_phases(contract)
    if len(phases)==2:return _compare(samples,controls,contract)
    expected=set(controls)
    for phase in phases[1:-1]:
        expected.update(key.removesuffix('-cold')+'-'+phase for key in controls if key.endswith('-cold'))
    if set(samples)!=expected:return dict(passed=False,reason='sample_coverage')
    result=_compare({key:samples[key] for key in controls},controls,contract)
    result['priming']=[]
    reference={key:value for key,value in controls.items() if key.endswith('-cold')}
    for phase in phases[1:-1]:
        values={key:samples[key.removesuffix('-cold')+'-'+phase] for key in reference}
        result['priming'].append(dict(phase=phase,**_compare(values,reference,contract)))
    result['passed']=result['passed'] and all(item['passed'] for item in result['priming'])
    result['captured_samples']=len(samples)
    return result


def _functional_check(samples,dataset,contract,control=False):
    """Optional frozen retrieval canaries prevent a constant-token false oracle."""
    if 'min_expected_fraction' not in contract:return dict(passed=True,scope='not_requested')
    expected={}
    with gzip.open(dataset,'rt') as stream:
        for line in stream:
            row=json.loads(line)
            for phase in ('cold','warm'):expected[row['request_id']+'-'+phase]=row['expected_first_token']
    fraction=sum(samples.get(key,{}).get('token')==token for key,token in expected.items())/len(expected)
    variety=len({sample['token'] for sample in samples.values()})
    passed=fraction>=contract['min_expected_fraction'] and (not control or variety>=contract['min_unique_control_tokens'])
    return dict(passed=passed,expected_fraction=fraction,unique_first_tokens=variety,scope='local archive retrieval canary; not full accuracy')


def functional_check(samples,dataset,contract,control=False):
    phases=cache_phases(contract)
    if control or len(phases)==2:return _functional_check(samples,dataset,contract,control)
    primary={key:value for key,value in samples.items() if key.endswith(('-cold','-warm'))}
    result=_functional_check(primary,dataset,contract,False);result['priming']=[]
    for phase in phases[1:-1]:
        values={}
        for key,value in samples.items():
            if key.endswith('-'+phase):
                stem=key.removesuffix('-'+phase)
                for suffix in ('cold','warm'):values[stem+'-'+suffix]=value
        result['priming'].append(dict(phase=phase,**_functional_check(values,dataset,contract,False)))
    result['passed']=result['passed'] and all(item['passed'] for item in result['priming'])
    return result


def capture(dataset,out,endpoint,*,engine_count=1):
    out.mkdir(exist_ok=True,parents=True);samples={};evidence=[];records=[]
    identity=read_json(Path(os.environ['KSEO_IDENTITY_PATH'])) if os.environ.get('KSEO_IDENTITY_PATH') else {}
    with gzip.open(dataset,'rt') as stream:
        for line in stream:
            item=json.loads(line);payload=item['payload'];input_tokens=len(payload['prompt'])
            for phase in cache_phases(dict(cache_engine_count=engine_count)):
                key=item['request_id']+'-'+phase;raw_path=out/(key+'.json');meta_path=out/(key+'.meta.json')
                if raw_path.exists() or meta_path.exists():raise ValueError('oracle refuses to overwrite raw evidence')
                http_id=key+'-'+uuid.uuid4().hex
                request=urllib.request.Request(endpoint,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json','X-Request-Id':http_id});start=time.perf_counter()
                try:
                    with urllib.request.urlopen(request,timeout=1800) as response:body=response.read();status=response.status
                except urllib.error.HTTPError as error:body=error.read();status=error.code
                raw_path.write_bytes(body)
                if status!=200:
                    write_json(meta_path,dict(request_id=key,http_request_id=http_id,identity=identity,http_status=status,start_monotonic=start,end_monotonic=time.perf_counter(),error='HTTP failure retained without retry'))
                    raise ValueError('oracle HTTP failed; raw response retained')
                parsed=observation(body,input_tokens)
                metadata=dict(request_id=key,http_request_id=http_id,identity=identity,http_status=status,start_monotonic=start,end_monotonic=time.perf_counter(),payload_sha256=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest(),observation=parsed)
                write_json(meta_path,metadata);samples[key]=parsed;records.append(dict(request_id=key,response=raw_path.name,metadata=meta_path.name,input_tokens=input_tokens,phase=phase))
                for path in (raw_path,meta_path):evidence.append(dict(path=path.name,sha256=file_digest(path)))
                if phase=='cold' and parsed['cache_read_tokens']!=0:raise ValueError('oracle cold prefix was already cached')
                if phase=='warm' and input_tokens>8192 and parsed['cache_read_tokens']==0:raise ValueError('oracle long warm request did not reuse prefix state')
    return samples,records,evidence


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--contract',type=Path,required=True);parser.add_argument('--endpoint',required=True);parser.add_argument('--out',type=Path);parser.add_argument('--capture-control',action='store_true');args=parser.parse_args()
    out=args.out or Path(os.environ['KSEO_RESULT_PATH']).parent;contract=read_json(args.contract);dataset=Path(contract['dataset'])
    if file_digest(dataset)!=contract['dataset_sha256']:raise ValueError('oracle dataset changed')
    samples,records,evidence=capture(dataset,out,args.endpoint,engine_count=cache_engine_count(contract))
    functional=functional_check(samples,dataset,contract,args.capture_control)
    if args.capture_control:
        result=dict(protocol='next-token-distribution-v1',kind='measured',passed=functional['passed'],samples=samples,records=records,raw_evidence=evidence,accuracy_status='not_evaluated',functional=functional)
    else:
        control_path=Path(contract['control'])
        if file_digest(control_path)!=contract['control_sha256']:raise ValueError('oracle control changed')
        control=read_json(control_path);comparison=compare(samples,control['samples'],contract)
        result=dict(protocol='next-token-distribution-v1',kind='measured',passed=comparison['passed'] and functional['passed'],comparison=comparison,functional=functional,records=records,raw_evidence=evidence,accuracy_status='not_evaluated',contract_sha256=file_digest(args.contract))
    if os.environ.get('KSEO_IDENTITY_PATH'):result['identity']=read_json(Path(os.environ['KSEO_IDENTITY_PATH']))
    write_json(Path(os.environ.get('KSEO_RESULT_PATH',str(out/'result.json'))),result)
    print(json.dumps(dict(passed=result['passed'],samples=len(samples),role='local numerical oracle')));return 0 if result['passed'] else 2

if __name__=='__main__':raise SystemExit(main())
