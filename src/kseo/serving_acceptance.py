"""可重复执行的真实服务 API 验收；原始响应与判定证据在独立目录落盘。"""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.request
import uuid

from .util import KSEOError, file_digest, read_json, write_json
from .workflows.serving import REQUIRED_API

SAMPLE=re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{.*\})?\s+([^\s]+)')
FIELDS=('input_tokens','output_tokens','cache_creation_input_tokens','cache_read_input_tokens')
CREATION_PROFILE='vllm_prefix_creation_v1'


def prompt_total(usage,profile):
    return usage.get('input_tokens',-1)+usage.get('cache_read_input_tokens',-1)+(usage.get('cache_creation_input_tokens',-1) if profile==CREATION_PROFILE else 0)


def audit_backend_usage(answer,profile,required):
    """从响应保留的原生计数独立算术重算，不调用兼容层的转换函数。"""
    if profile not in ('vllm_automatic_prefix_cache_v1',CREATION_PROFILE):return False
    native=answer.get('kseo_backend_usage')
    if native is None:return not required
    if answer.get('kseo_cache_profile')!=profile:return False
    details=native.get('prompt_tokens_details') or {};prompt=native.get('prompt_tokens');read=details.get('cached_tokens',native.get('prompt_cache_hit_tokens'));output=native.get('completion_tokens');created=details.get('created_cache_tokens')
    if profile==CREATION_PROFILE:
        if type(created) is not int or created<0:return False
    else:
        if created is not None and (type(created) is not int or created!=0):return False
        created=0
    if any(type(v) is not int or v<0 for v in (prompt,read,output)) or created+read>prompt:return False
    phase=native.get('kseo_pd_usage')
    if phase:
        p=phase['prefill'];d=phase['decode'];p_prompt=p.get('prompt_tokens');p_details=p.get('prompt_tokens_details') or {};p_read=p_details.get('cached_tokens',p.get('prompt_cache_hit_tokens'));p_created=p_details.get('created_cache_tokens')
        if p_read!=read or p_prompt not in (prompt,prompt-1):return False
        if profile==CREATION_PROFILE:
            if type(p_created) is not int or not 0<=p_created<=p_prompt-p_read:return False
            if p_prompt==prompt-1:
                tail=(d.get('prompt_tokens_details') or {}).get('created_cache_tokens')
                if type(tail) is not int or not 0<=tail<=1:return False
                p_created+=tail
            if created!=p_created:return False
    expected=dict(input_tokens=prompt-read-created,output_tokens=output,cache_creation_input_tokens=created,cache_read_input_tokens=read)
    return answer.get('usage')==expected


def metrics(text):
    values={}
    for line in text.splitlines():
        match=SAMPLE.match(line)
        if match:
            name,value=match.groups();values[name]=values.get(name,0)+float(value)
    return values


def events(raw):
    return [json.loads(line[5:]) for line in raw.decode().splitlines() if line.startswith('data:') and line[5:].strip()!='[DONE]']


def first_payload(path):
    with gzip.open(path,'rt') as stream:return json.loads(next(stream))['payload']


def gateway_recovered(snapshot, wall_time):
    if type(wall_time) not in (int, float) or not math.isfinite(wall_time):
        return False
    backends = snapshot.get('backends') if isinstance(snapshot, dict) else None
    if not isinstance(backends, dict) or not backends:
        return False
    for backend in backends.values():
        if not isinstance(backend, dict) or backend.get('state') != 'healthy':
            return False
        for name in ('inflight', 'running', 'waiting'):
            value = backend.get(name)
            if type(value) not in (int, float) or not math.isfinite(value) or value != 0:
                return False
        cooldown = backend.get('cooldown_until')
        if type(cooldown) not in (int, float) or not math.isfinite(cooldown) or cooldown > wall_time:
            return False
    return True


class Acceptance:
    def __init__(self,config,out):
        self.config=config;self.out=out;self.raw=out/'api_raw';self.raw.mkdir(parents=True,exist_ok=True)
        self.lock=threading.Lock();self.checks={};self.namespace='api-'+uuid.uuid4().hex
        self.identity=read_json(Path(os.environ['KSEO_IDENTITY_PATH'])) if os.environ.get('KSEO_IDENTITY_PATH') else dict(scope='standalone_live_api_diagnostic',namespace=self.namespace)
        self.profile=config.get('cache_usage_profile','vllm_automatic_prefix_cache_v1')
        if self.profile not in ('vllm_automatic_prefix_cache_v1',CREATION_PROFILE):raise ValueError('unknown API cache accounting contract')
        write_json(out/'api_contract.json',dict(required=list(REQUIRED_API),cache_profile=self.profile,require_backend_usage_evidence=config.get('require_backend_usage_evidence',self.profile==CREATION_PROFILE),cache_formula='server_prompt_tokens=input_tokens+cache_creation_input_tokens+cache_read_input_tokens' if self.profile==CREATION_PROFILE else 'server_prompt_tokens=input_tokens+cache_read_input_tokens; no separately metered creation operation',timing='backend histograms preserved; client timing observes output events, not token ITL',context_length=config['context_length'],max_requests=config['max_requests'],max_reserved_tokens=config['max_reserved_tokens'],gateway_recovery_required=True,context_budget_policy='reject_without_clipping_v1'))

    def call(self,name,path,payload=None,*,base=None,method=None,timeout=120):
        req=urllib.request.Request((base or self.config['base_url']).rstrip('/')+path,data=json.dumps(payload,ensure_ascii=False).encode() if payload is not None else None,method=method,headers={'Content-Type':'application/json','X-Request-Id':self.namespace+'-'+name})
        start=time.perf_counter();status=None;body=b'';error=None;content_type=None
        try:
            try:response=urllib.request.urlopen(req,timeout=timeout)
            except urllib.error.HTTPError as exc:response=exc
            with response:
                status=response.status;content_type=response.headers.get('Content-Type');body=response.read()
        except Exception as exc:error=type(exc).__name__
        result=dict(name=name,path=path,status=status,error_type=error,content_type=content_type,start_monotonic=start,end_monotonic=time.perf_counter(),wall_time=time.time())
        with self.lock:
            (self.raw/(name+'.response')).write_bytes(body);write_json(self.raw/(name+'.request.json'),payload);write_json(self.raw/(name+'.meta.json'),result)
        return result,body

    def check(self,name,passed,names,details=None):
        evidence=[]
        for key in names:
            for suffix in ('.response','.meta.json'):
                path=self.raw/(key+suffix)
                if path.exists():evidence.append(dict(path=str(path.relative_to(self.out)),sha256=file_digest(path)))
        self.checks[name]=dict(passed=bool(passed),evidence=evidence,details=details)
        self.save();print(name,passed,flush=True)

    def save(self):
        value=dict(kind='measured',identity=self.identity,passed=all(self.checks.get(k,{}).get('passed') is True for k in REQUIRED_API),checks=self.checks,accuracy_status='not_evaluated',namespace=self.namespace)
        write_json(self.out/'api_summary.json',value);write_json(self.out/'api_cases.json',dict(required=list(REQUIRED_API),observed=list(self.checks)))
        return value

    def core(self):
        idle,body=self.call('idle-metrics','/metrics');other,otherbody=self.call('idle-v1metrics','/v1/metrics')
        self.idle=metrics(body.decode(errors='replace'));names=set(self.idle)
        self.check('dual_metrics',idle['status']==other['status']==200 and names==set(metrics(otherbody.decode(errors='replace'))) and any(k.startswith('vllm:') for k in names),['idle-metrics','idle-v1metrics'])
        fixture=read_json(Path(self.config['source_fixture']))['messages'][0]['content']
        text=self.namespace+' cold shared cache prefix\n'+fixture[:100000]
        payload=dict(model=self.config['model'],max_tokens=32,temperature=0,messages=[dict(role='user',content=text)])
        tokenmeta,tokenbody=self.call('cache-tokenize','/tokenize',dict(model=self.config['model'],messages=payload['messages'],add_generation_prompt=True))
        count=json.loads(tokenbody).get('count') if tokenmeta['status']==200 else None
        usages=[];nonstream=[];answers=[]
        for name,request in [('cold',payload),('warm',payload),('control',{**payload,'messages':[dict(role='user',content=self.namespace+' independent '+uuid.uuid4().hex+'\n'+fixture[:100000])]} )]:
            meta,raw=self.call(name,'/v1/messages',request,timeout=600)
            data=json.loads(raw) if raw else {};usage=data.get('usage',{});usages.append(usage);answers.append(data)
            nonstream.append(meta['status']==200 and data.get('type')=='message' and bool(data.get('content')) and data.get('stop_reason') is not None)
        self.check('messages_nonstream',all(nonstream),['cold','warm','control'])
        meta,raw=self.call('stream','/v1/messages',{**payload,'stream':True},timeout=600)
        try:
            rows=events(raw);final=next(row for row in rows if row['type']=='message_delta');stream_usage=final['usage']
            stream_ok=meta['status']==200 and rows[-1]['type']=='message_stop' and any(r['type']=='content_block_delta' for r in rows) and bool(final.get('kseo_timing'))
        except (ValueError,KeyError,StopIteration):stream_usage={};stream_ok=False
        self.check('messages_stream',stream_ok,['stream'])
        correct=all(all(type(u.get(k)) is int and u[k]>=0 for k in FIELDS) for u in usages+[stream_usage])
        correct &= count is not None and all(prompt_total(u,self.profile)==count for u in usages[:2]+[stream_usage])
        required=read_json(self.out/'api_contract.json')['require_backend_usage_evidence']
        correct &= all(audit_backend_usage(answer,self.profile,required) for answer in answers+[final if stream_ok else {}])
        self.check('cache_usage',correct,['cache-tokenize','cold','warm','control','stream'],dict(profile=self.profile,formula=read_json(self.out/'api_contract.json')['cache_formula'],creation_basis='Actual native creation counts where present; absence allowed only by the explicit legacy APC convention'))
        hit=correct and usages[0]['cache_read_input_tokens']==0 and usages[1]['cache_read_input_tokens']>0 and usages[2]['cache_read_input_tokens']==0
        self.check('cache_hit_control',hit,['cold','warm','control'],dict(measured_usage=usages))
        completed,body=self.call('after-core-metrics','/metrics');self.after_core=metrics(body.decode(errors='replace'))
        keys=['vllm:time_to_first_token_seconds_count','vllm:time_to_first_token_seconds_sum','vllm:inter_token_latency_seconds_count','vllm:inter_token_latency_seconds_sum']
        measured=completed['status']==200 and all(k in self.idle and k in self.after_core and self.after_core[k]>self.idle[k] for k in keys)
        self.check('ttft_decode_metrics',measured,['idle-metrics','after-core-metrics'],dict(increments={k:self.after_core.get(k,0)-self.idle.get(k,0) for k in keys},itl_basis='engine inter-token-latency histogram, seconds; not request TPOT percentiles'))

    def cancelled_cohort(self,name,payload,n):
        stop=threading.Event();header_count=0;guard=threading.Lock();responses=[];samples=[]
        def request(index):
            nonlocal header_count
            req=urllib.request.Request(self.config['base_url'].rstrip('/')+'/v1/completions',data=json.dumps({**payload,'stream':True,'stream_options':dict(include_usage=True)}).encode(),headers={'Content-Type':'application/json','X-Request-Id':self.namespace+'-'+name+'-'+str(index)})
            meta=dict(index=index,status=None,terminal='unknown',start_monotonic=time.perf_counter());response=None
            try:
                try:response=urllib.request.urlopen(req,timeout=90)
                except urllib.error.HTTPError as exc:response=exc
                meta['status']=response.status
                with guard:header_count+=1
                if response.status==200:
                    stop.wait(90);meta['terminal']='intentional_cancel_after_headers'
                else:
                    meta['response']=response.read().decode(errors='replace')[:1000];meta['terminal']='http_rejection'
            except Exception as exc:
                with guard:header_count+=1
                meta['terminal']='transport_error';meta['error_type']=type(exc).__name__
            finally:
                if response:response.close()
                meta['end_monotonic']=time.perf_counter()
                with guard:responses.append(meta)
        try:
            with ThreadPoolExecutor(max_workers=n) as pool:
                futures=[pool.submit(request,i) for i in range(n)]
                deadline=time.monotonic()+75
                while time.monotonic()<deadline:
                    meta,body=self.call(name+'-metrics-'+str(len(samples)),'/metrics',timeout=15)
                    a_meta,a_body=self.call(name+'-admission-'+str(len(samples)),'/admission',timeout=15)
                    gauge=metrics(body.decode(errors='replace'))
                    try:admission=json.loads(a_body)
                    except ValueError:admission={}
                    samples.append(dict(metrics=gauge,admission=admission))
                    with guard:count=header_count
                    if count>=n:break
                    time.sleep(.2)
                stop.set()
                for future in futures:future.result()
        finally:stop.set()
        write_json(self.raw/(name+'-cohort.json'),dict(requests=responses,samples=samples))
        # The cohort file is linked through a normal response/meta evidence pair.
        (self.raw/(name+'.response')).write_bytes((self.raw/(name+'-cohort.json')).read_bytes());write_json(self.raw/(name+'.meta.json'),dict(kind='actual_cancel_cohort',requests=n))
        return responses,samples

    def drain(self,name):
        deadline=time.monotonic()+120
        while time.monotonic()<deadline:
            meta,body=self.call(name+'-admission','/admission',timeout=15);a=json.loads(body)
            m,b=self.call(name+'-metrics','/metrics',timeout=15);v=metrics(b.decode(errors='replace'))
            if a.get('active_requests')==0 and a.get('reserved_tokens')==0 and v.get('vllm:num_requests_running')==0 and v.get('vllm:num_requests_waiting')==0:return a,v
            time.sleep(.5)
        return a,v

    def wait_gateway_recovery(self, name):
        timeout = float(self.config.get('gateway_recovery_timeout_seconds', 360))
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('网关恢复等待必须有正的观测超时')
        deadline = time.monotonic() + timeout
        index = 0
        while True:
            meta, body = self.call(name + '-' + str(index), '/gateway/backends', base=self.config['gateway_admin_url'], timeout=15)
            try:
                snapshot = json.loads(body)
            except ValueError:
                snapshot = {}
            ready = meta['status'] == 200 and gateway_recovered(snapshot, meta['wall_time'])
            if ready or time.monotonic() >= deadline:
                (self.raw / (name + '.response')).write_bytes(body)
                write_json(self.raw / (name + '.meta.json'), meta)
                if not ready:
                    raise ValueError('故意取消负载后原网关未恢复；不执行下一语义case')
                return dict(polls=index + 1, state='healthy', exact_response=name + '.response')
            index += 1
            time.sleep(.5)

    def full(self):
        short=first_payload(Path(self.config['short_payload_file']));long=first_payload(Path(self.config['long_payload_file']))
        # Capacity probes must not seed any performance-case prefix. The model
        # adapter supplies ordinary IDs verified with its actual tokenizer.
        namespace=self.config.get('load_probe_prefix_ids')
        if not namespace or any(type(x) is not int or x<0 for x in namespace):raise ValueError('需要独立API压力负载的实际tokenizer普通token前缀')
        for payload in (short,long):
            if not isinstance(payload.get('prompt'),list) or namespace[0]==payload['prompt'][0]:raise ValueError('API压力负载必须在第一个token与性能负载分离')
            payload['prompt']=namespace+payload['prompt']
        # Request-bound cohort: low token reservation per request, hold streams then disconnect.
        request_payload={**short,'max_tokens':min(4096,self.config['context_length']-len(short['prompt'])),'ignore_eos':True}
        responses,samples=self.cancelled_cohort('request-limit',request_payload,self.config['max_requests']+16)
        a,v=self.drain('after-request-limit')
        request_recovery = self.wait_gateway_recovery('after-request-recovery')
        request_limit=all(x['status'] in (200,429) for x in responses) and any(x['status']==429 for x in responses) and max((x['admission'].get('active_requests',0) for x in samples),default=0)<=self.config['max_requests']
        # Token-bound cohort: the original requested budget fits exactly, without clipping;
        # its count is well below the global request ceiling.
        token_payload={**long,'max_tokens':self.config['context_length']-len(long['prompt']),'ignore_eos':True}
        n=self.config['max_reserved_tokens']//self.config['context_length']+8
        token_responses,token_samples=self.cancelled_cohort('token-limit',token_payload,n)
        a,v=self.drain('after-token-limit')
        token_recovery = self.wait_gateway_recovery('after-token-recovery')
        # A multi-instance service may handle every short request immediately.
        # The long-prefill cohort exercises its real scheduler queue as well.
        all_samples=samples+token_samples
        peak_running=max(x['metrics']['vllm:num_requests_running'] for x in all_samples)
        peak_waiting=max(x['metrics']['vllm:num_requests_waiting'] for x in all_samples)
        gauges=peak_running>0 and peak_waiting>0 and v['vllm:num_requests_running']==v['vllm:num_requests_waiting']==0
        self.check('running_waiting',gauges,['request-limit','token-limit','after-request-limit-metrics','after-token-limit-metrics'],dict(peak_running=peak_running,peak_waiting=peak_waiting))
        token_limit=all(x['status'] in (200,429) for x in token_responses) and any(x['status']==429 for x in token_responses) and max((x['admission'].get('reserved_tokens',0) for x in token_samples),default=0)<=self.config['max_reserved_tokens']
        self.check('global_admission',request_limit and token_limit,['request-limit','token-limit','after-token-limit-admission'],dict(request_bound=request_limit,token_bound=token_limit))
        released=a.get('active_requests')==0 and a.get('reserved_tokens')==0 and a.get('acquired_total')==a.get('released_total')
        self.check('cancel_release',released,['request-limit','token-limit','after-token-limit-admission','after-request-recovery','after-token-recovery'],dict(admission=a,request_recovery=request_recovery,token_recovery=token_recovery))
        context=self.config['context_length'];prompt=long['prompt'];base=(prompt*((context+len(prompt)-1)//len(prompt)))[:context]
        before,body=self.call('before-context-admission','/admission');prior=json.loads(body)
        m1,_=self.call('context-full','/v1/completions',{**short,'prompt':base,'max_tokens':1})
        m2,_=self.call('context-over','/v1/completions',{**short,'prompt':base+[base[-1]],'max_tokens':1})
        m3,_=self.call('context-budget-over','/v1/completions',{**short,'prompt':base[:-2],'max_tokens':64,'min_tokens':0,'ignore_eos':True})
        _,body=self.call('after-context-reject-admission','/admission');after=json.loads(body)
        boundary,boundary_body=self.call('context-exact-budget','/v1/completions',{**short,'prompt':base[:-2],'max_tokens':2,'min_tokens':0,'ignore_eos':True},timeout=1800)
        self.call('after-context-exact-admission','/admission')
        self.check('context_budget',audit_context_budget(self.out/'api_raw',read_json(self.out/'api_contract.json')),
            ['context-full','context-over','context-budget-over','context-exact-budget','before-context-admission','after-context-reject-admission','after-context-exact-admission'],
            dict(original_budgets_preserved=True,over_budget_rejected_before_reservation=True,exact_boundary_output=2))
        gateway=self.config['gateway_admin_url'];fault='api-fault-'+uuid.uuid4().hex
        add,_=self.call('fault-register','/gateway/backends',dict(id=fault,root_url='http://127.0.0.1:1',persist=False),base=gateway)
        try:
            bad1,_=self.call('fault-metrics','/metrics');bad2,_=self.call('fault-v1metrics','/v1/metrics')
        finally:self.call('fault-remove','/gateway/backends/'+fault,{},base=gateway,method='DELETE')
        recovery,_=self.call('fault-recovery','/metrics')
        error,_=self.call('invalid-model','/v1/messages',dict(model='kseo-invalid-model',max_tokens=2,messages=[dict(role='user',content='Hello')]))
        self.check('error_visibility',add['status']==200 and bad1['status']==bad2['status']==502 and recovery['status']==200 and error['status'] in (400,404),['fault-register','fault-metrics','fault-v1metrics','fault-remove','fault-recovery','invalid-model'])
        self.drain('completed');self.call('completed-v1metrics','/v1/metrics')

    def run(self,core_only=False):
        try:
            self.core()
            if not core_only:
                if not all(c['passed'] for c in self.checks.values()):raise ValueError('API core gate failed; full cohort deferred until fixed')
                self.full()
        finally:
            result=self.save();target=Path(os.environ.get('KSEO_RESULT_PATH',str(self.out/'result.json')));write_json(target,result)
            (self.out/'api_report.md').write_text('# API 上线验收报告\n\n结果：'+str(result['passed'])+'。精度：not_evaluated。\n\n'+'\n'.join('- '+key+': '+str(self.checks.get(key,{}).get('passed','未执行')) for key in REQUIRED_API)+'\n',encoding='utf-8')
        return result


def audit_context_budget(raw, contract):
    """独立读取原始请求、错误及usage；缩短预算后成功不算通过。"""
    try:
        context = contract['context_length']
        if (contract.get('context_budget_policy') != 'reject_without_clipping_v1'
                or type(context) is not int or context < 3):
            return False
        expected = {'context-full': (context, 1), 'context-over': (context + 1, 1),
                    'context-budget-over': (context - 2, 64), 'context-exact-budget': (context - 2, 2)}
        for name, (incoming, budget) in expected.items():
            request = read_json(raw / (name + '.request.json'))
            meta = read_json(raw / (name + '.meta.json'))
            prompt = request['prompt']
            if (not isinstance(prompt, list) or len(prompt) != incoming
                    or any(type(token) is not int or token < 0 for token in prompt)
                    or request['max_tokens'] != budget or meta['path'] != '/v1/completions'
                    or (meta.get('content_type') or '').split(';')[0].strip().lower() != 'application/json'):
                return False
            body = read_json(raw / (name + '.response'))
            if name != 'context-exact-budget':
                if (meta['status'] != 400 or body.get('type') != 'error'
                        or body.get('error', {}).get('type') != 'invalid_request_error'
                        or body['error'].get('code') != 'context_length_exceeded'
                        or not isinstance(body['error'].get('message'), str) or not body['error']['message']):
                    return False
            elif (meta['status'] != 200 or body['usage']['prompt_tokens'] != context - 2
                    or body['usage']['completion_tokens'] != 2
                    or body['choices'][0]['finish_reason'] != 'length'):
                return False
        before = read_json(raw / 'before-context-admission.response')
        rejected = read_json(raw / 'after-context-reject-admission.response')
        exact = read_json(raw / 'after-context-exact-admission.response')
        return (type(before['acquired_total']) is int
                and before['acquired_total'] == rejected['acquired_total']
                and exact['acquired_total'] == before['acquired_total'] + 1
                and exact['acquired_total'] == exact['released_total']
                and all(record['active_requests'] == record['reserved_tokens'] == 0
                        for record in (before, rejected, exact)))
    except (KSEOError, OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return False


def audit_api(directory):
    """只读重算 HTTP 原始材料，不信任 developer 的 passed 字段。"""
    raw=directory/'api_raw';contract=read_json(directory/'api_contract.json')
    def body(name):return (raw/(name+'.response')).read_bytes()
    def data(name):return json.loads(body(name))
    def status(name):return read_json(raw/(name+'.meta.json'))['status']
    idle=metrics(body('idle-metrics').decode());other=metrics(body('idle-v1metrics').decode());after=metrics(body('after-core-metrics').decode())
    result={}
    result['dual_metrics']=status('idle-metrics')==status('idle-v1metrics')==200 and set(idle)==set(other) and any(k.startswith('vllm:') for k in idle)
    answers=[data(k) for k in ('cold','warm','control')];usages=[a.get('usage',{}) for a in answers]
    result['messages_nonstream']=all(status(k)==200 and a.get('type')=='message' and bool(a.get('content')) and a.get('stop_reason') is not None for k,a in zip(('cold','warm','control'),answers))
    stream=events(body('stream'));final=next((r for r in stream if r.get('type')=='message_delta'),{});u=final.get('usage',{});count=data('cache-tokenize').get('count')
    result['messages_stream']=status('stream')==200 and bool(stream) and stream[-1].get('type')=='message_stop' and any(r.get('type')=='content_block_delta' for r in stream) and bool(final.get('kseo_timing'))
    profile=contract['cache_profile'];required=contract.get('require_backend_usage_evidence',False)
    result['cache_usage']=all(all(type(v.get(k)) is int and v[k]>=0 for k in FIELDS) for v in usages+[u]) and count is not None and all(prompt_total(v,profile)==count for v in usages[:2]+[u]) and all(audit_backend_usage(answer,profile,required) for answer in answers+[final])
    result['cache_hit_control']=result['cache_usage'] and usages[0]['cache_read_input_tokens']==0 and usages[1]['cache_read_input_tokens']>0 and usages[2]['cache_read_input_tokens']==0
    keys=['vllm:time_to_first_token_seconds_count','vllm:time_to_first_token_seconds_sum','vllm:inter_token_latency_seconds_count','vllm:inter_token_latency_seconds_sum']
    result['ttft_decode_metrics']=status('after-core-metrics')==200 and all(k in idle and k in after and after[k]>idle[k] for k in keys)
    request=data('request-limit');token=data('token-limit');drained=metrics(body('after-request-limit-metrics').decode());admission=data('after-token-limit-admission')
    queued_samples=request['samples']+token['samples'];token_drained=metrics(body('after-token-limit-metrics').decode())
    result['running_waiting']=max(x['metrics']['vllm:num_requests_running'] for x in queued_samples)>0 and max(x['metrics']['vllm:num_requests_waiting'] for x in queued_samples)>0 and all(v.get('vllm:num_requests_running')==v.get('vllm:num_requests_waiting')==0 for v in (drained,token_drained))
    request_bound=all(x['status'] in (200,429) for x in request['requests']) and any(x['status']==429 for x in request['requests']) and max(x['admission'].get('active_requests',0) for x in request['samples'])<=contract['max_requests']
    token_bound=all(x['status'] in (200,429) for x in token['requests']) and any(x['status']==429 for x in token['requests']) and max(x['admission'].get('reserved_tokens',0) for x in token['samples'])<=contract['max_reserved_tokens']
    result['global_admission']=request_bound and token_bound
    result['cancel_release']=admission.get('active_requests')==0 and admission.get('reserved_tokens')==0 and admission.get('acquired_total')==admission.get('released_total')
    if contract.get('gateway_recovery_required'):
        result['cancel_release'] &= all(status(name)==200 and gateway_recovered(data(name),read_json(raw/(name+'.meta.json'))['wall_time']) for name in ['after-request-recovery','after-token-recovery'])
    result['context_budget']=audit_context_budget(raw, contract)
    result['error_visibility']=status('fault-register')==200 and status('fault-metrics')==status('fault-v1metrics')==502 and status('fault-recovery')==200 and status('invalid-model') in (400,404)
    return dict(passed=all(result.get(k) is True for k in REQUIRED_API),checks=result,role='evaluator',basis='HTTP raw recomputation; no developer pass flags consumed')


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--out',type=Path);p.add_argument('--core-only',action='store_true');a=p.parse_args()
    out=a.out or Path(os.environ['KSEO_STAGE_DIR']);out.mkdir(parents=True,exist_ok=True)
    result=Acceptance(read_json(a.config),out).run(a.core_only)
    return 0 if result['passed'] else 2

if __name__=='__main__':raise SystemExit(main())
