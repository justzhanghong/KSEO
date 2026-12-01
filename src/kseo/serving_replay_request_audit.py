"""独立重读单个回放请求的原始SSE/HTTP错误；不读取采集器的PASS/统计。"""
import base64
import hashlib
import json
import math


def value_sha(value):return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def number(value):return type(value) in (int,float) and math.isfinite(value)


def audit_request(row,raw,dispatch,*,origin,deadline,context,cache_profile):
    payload=row['payload'];budget=payload['max_tokens'];expected=row['input_tokens'];start=raw['start_monotonic'];end=raw['end_monotonic']
    if (type(budget) is not int or budget<=0 or type(expected) is not int or expected<=0
            or not all(number(x) for x in (start,end,origin,deadline,dispatch['monotonic']))
            or not origin<=dispatch['monotonic']<=start<deadline or end<start
            or start<origin+row['source_profile']['replay_offset_seconds']
            or row['request_id']!=dispatch['source_request_id']
            or row['source_profile']['session']!=dispatch['source_session']
            or raw['request_id']!=dispatch['transport_request_id']
            or raw['payload_sha256']!=value_sha(payload)
            or dispatch['wire_payload_sha256']!=value_sha({**payload,'stream':True})
            or raw.get('planned_output_tokens')!=budget):raise ValueError('实际请求时序/ID/原payload预算不符')
    status=raw.get('http_status');result=dict(id=row['request_id'],status='other_error',http_status=status,
        start_seconds=start-origin,end_seconds=end-origin,e2e_seconds=end-start,ttft_seconds=None,
        input_tokens=expected,input_token_count_basis='independent_dataset_tokenizer_audit_not_backend_usage',
        expected_input_tokens=expected,output_tokens=None,cache_read_tokens=None,output_budget=budget,
        tokenizer_verified=True,late_completion=end>=deadline,source_session=row['source_profile']['session'])
    error_fields=('http_error_body_base64','http_error_body_sha256','http_error_content_type','http_error_body_read_error')
    result.update({key:raw[key] for key in error_fields if key in raw})
    timeout_types=('TimeoutError','timeout','TimeoutException')
    if status in (None,200) and (raw.get('error_type') in timeout_types or
            raw.get('error_type')=='URLError' and raw.get('transport_error_reason_type') in timeout_types):
        result.update(status='timeout',error_type=raw['error_type'])
        if 'transport_error_reason_type' in raw:result['transport_error_reason_type']=raw['transport_error_reason_type']
        return result
    if type(status) is int and status!=200:
        if status==429:result['status']='http_429'
        elif status>=500:result['status']='http_5xx'
        if status==400:
            try:
                body=base64.b64decode(raw['http_error_body_base64'],validate=True)
                value=json.loads(body);error=value['error']
                typed=(hashlib.sha256(body).hexdigest()==raw['http_error_body_sha256']
                    and (raw.get('http_error_content_type') or '').split(';')[0].strip().lower()=='application/json'
                    and value.get('type')=='error' and error.get('type')=='invalid_request_error'
                    and error.get('code')=='context_length_exceeded'
                    and isinstance(error.get('message'),str) and bool(error['message']))
            except (ValueError,KeyError,TypeError,AttributeError):typed=False
            if typed and expected+budget>context:result['status']='context_rejected'
        return result
    if status!=200:return result
    # A successful body after silently reducing max_tokens is a contract error,
    # even if its actual generated length fits in the native context.
    if expected+budget>context:
        result['audit_issue']='original_over_budget_request_not_rejected';return result
    events=[];first=None;previous=start;done=False;final=None;started=False;active=set();seen=set()
    for entry in raw['sse_lines']:
        stamp=entry['receive_monotonic'];line=entry['line']
        if not number(stamp) or not previous<=stamp<=end:raise ValueError('SSE原始接收时间不单调')
        previous=stamp
        if not isinstance(line,str):raise ValueError('SSE行必须为字符串')
        if not line.startswith('data:'):continue
        if done:raise ValueError('message_stop之后仍有SSE数据')
        event=json.loads(line[5:]);kind=event.get('type');events.append(kind)
        if kind=='error':result['audit_issue']='sse_error_event';return result
        if kind=='ping':continue
        if kind=='message_start':
            if started or final is not None:raise ValueError('重复message_start')
            started=True;continue
        if not started:raise ValueError('message_start之前出现生成事件')
        if kind in ('content_block_start','content_block_delta','content_block_stop'):
            index=event.get('index')
            if type(index) is not int or index<0 or final is not None:raise ValueError('content block索引/顺序错误')
            if kind=='content_block_start':
                if index in seen:raise ValueError('重复content block')
                seen.add(index);active.add(index)
            elif index not in active:raise ValueError('未开始或已结束的content block')
            elif kind=='content_block_stop':active.remove(index)
        elif kind=='message_stop':
            if active or final is None:raise ValueError('未完整结束就message_stop')
            done=True
        elif kind!='message_delta':raise ValueError('未知Anthropic SSE事件')
        if kind=='message_delta':
            if active:raise ValueError('content block未结束就最终usage')
            if final is not None:raise ValueError('重复最终usage事件')
            final=event
        content=[]
        if kind=='content_block_delta':
            delta=event.get('delta',{});content=[delta.get(key) for key in ('text','thinking','partial_json')]
        elif kind=='content_block_start':
            block=event.get('content_block',{});content=[block.get(key) for key in ('text','thinking')]
        if first is None and any(isinstance(value,str) and value for value in content):first=stamp
    if not done or first is None or final is None or not final.get('delta',{}).get('stop_reason'):
        result['audit_issue']='incomplete_sse_generation';return result
    native=final.get('kseo_backend_usage') or {};details=native.get('prompt_tokens_details') or {}
    incoming=native.get('prompt_tokens');output=native.get('completion_tokens');cached=details.get('cached_tokens',native.get('prompt_cache_hit_tokens'))
    created=details.get('created_cache_tokens');profile=final.get('kseo_cache_profile')
    if cache_profile=='vllm_automatic_prefix_cache_v1':
        if created is not None and (type(created) is not int or created!=0):raise ValueError('APC不能伪造独立cache creation计量')
        created=0
    elif cache_profile!='vllm_prefix_creation_v1':raise ValueError('未知缓存计量profile')
    if (profile!=cache_profile or any(type(n) is not int or n<0 for n in (incoming,output,cached,created))
            or not 1<=output<=budget or incoming+budget>context or cached+created>incoming):
        result['audit_issue']='native_usage_mismatch';return result
    phase=native.get('kseo_pd_usage')
    if phase:
        prefill=phase['prefill'];decode=phase['decode'];p_prompt=prefill.get('prompt_tokens');p_details=prefill.get('prompt_tokens_details') or {};p_read=p_details.get('cached_tokens',prefill.get('prompt_cache_hit_tokens'))
        if type(p_prompt) is not int or type(p_read) is not int or p_prompt not in (incoming,incoming-1) or p_read!=cached:
            result['audit_issue']='pd_phase_prompt_or_cache_mismatch';return result
        if cache_profile=='vllm_prefix_creation_v1':
            p_created=p_details.get('created_cache_tokens')
            if type(p_created) is not int or not 0<=p_created<=p_prompt-p_read:
                result['audit_issue']='pd_prefill_creation_mismatch';return result
            if p_prompt==incoming-1:
                tail=(decode.get('prompt_tokens_details') or {}).get('created_cache_tokens')
                if type(tail) is not int or not 0<=tail<=1:
                    result['audit_issue']='pd_decode_creation_mismatch';return result
                p_created+=tail
            if p_created!=created:
                result['audit_issue']='pd_total_creation_mismatch';return result
    expected_usage=dict(input_tokens=incoming-cached-created,output_tokens=output,cache_creation_input_tokens=created,cache_read_input_tokens=cached)
    if final.get('usage')!=expected_usage:
        result['audit_issue']='messages_usage_mismatch';return result
    result.update(status='success',input_tokens=incoming,input_token_count_basis='actual_backend_usage',output_tokens=output,
        cache_read_tokens=cached,native_prompt_matches_dataset=incoming==expected,ttft_seconds=first-start,finish_reason=final['delta']['stop_reason'],
        tpot_ms=(end-first)*1000/(output-1) if output>1 else None)
    return result
