"""只读重算KSEO Messages原始SSE生命周期、usage和逐请求计时。"""
from __future__ import annotations
import hashlib
import json
import math
from .serving_acceptance import audit_backend_usage


def audit_messages_record(row, expected_model=None):
    issues=[];events=[]
    if row.get('protocol')!='kseo_messages_v1':issues.append('messages_protocol_identity')
    previous=row.get('start_monotonic')
    try:
        for item in row['sse_lines']:
            stamp=item['receive_monotonic'];line=item['line']
            if type(stamp) not in (int,float) or not math.isfinite(stamp) or stamp<previous or stamp>row['end_monotonic']:
                issues.append('messages_raw_receive_time')
            previous=stamp
            if line.startswith('data:'):events.append((json.loads(line[5:]),stamp))
    except (KeyError,ValueError,TypeError):
        return ['messages_raw_sse_invalid']
    started=False;ended=False;footer=None;opened={};used=set();times=[];fragments=[]
    for event,stamp in events:
        if not isinstance(event,dict):issues.append('messages_event_schema');continue
        kind=event.get('type')
        if ended:issues.append('messages_data_after_stop')
        if kind=='message_start':
            message=event.get('message',{})
            if started or message.get('type')!='message' or message.get('role')!='assistant' or message.get('content')!=[]:
                issues.append('messages_start_schema')
            if expected_model is not None and message.get('model')!=expected_model:issues.append('messages_response_model')
            started=True
        elif not started:
            issues.append('messages_missing_start')
        if kind=='content_block_start':
            index=event.get('index');block=event.get('content_block',{})
            if type(index) is not int or index<0 or index in used or block.get('type') not in ['text','thinking','tool_use']:
                issues.append('messages_block_start')
            used.add(index);opened[index]=block.get('type')
            initial=block.get('text') if block.get('type')=='text' else block.get('thinking') if block.get('type')=='thinking' else None
            if initial:
                if not isinstance(initial,str):issues.append('messages_initial_text')
                else:fragments.append(initial);times.append(stamp)
        elif kind=='content_block_delta':
            index=event.get('index');delta=event.get('delta',{});dtype=delta.get('type')
            expected={'text_delta':('text','text'),'thinking_delta':('thinking','thinking'),
                      'input_json_delta':('tool_use','partial_json'),'signature_delta':('thinking','signature')}.get(dtype)
            if expected is None or index not in opened or opened.get(index)!=expected[0]:issues.append('messages_delta_block')
            elif dtype!='signature_delta':
                text=delta.get(expected[1])
                if not isinstance(text,str):issues.append('messages_delta_text')
                elif text:fragments.append(text);times.append(stamp)
        elif kind=='content_block_stop':
            index=event.get('index')
            if index not in opened:issues.append('messages_block_stop')
            else:del opened[index]
        elif kind=='message_delta':
            if opened or footer is not None or not event.get('delta',{}).get('stop_reason'):issues.append('messages_finish_schema')
            footer=event
        elif kind=='message_stop':
            if opened or footer is None:issues.append('messages_stop_before_finish')
            ended=True
        elif kind not in ['message_start','content_block_start','content_block_delta','content_block_stop','ping']:
            issues.append('messages_unknown_event')
    if not started or not ended or not events or events[-1][0].get('type')!='message_stop':issues.append('messages_incomplete_lifecycle')
    if not footer:
        issues.append('messages_missing_usage')
    else:
        profile=footer.get('kseo_cache_profile')
        try:valid_usage=audit_backend_usage(footer,profile,True)
        except (KeyError,ValueError,TypeError):valid_usage=False
        if not valid_usage:issues.append('messages_backend_usage')
        native=footer.get('kseo_backend_usage') or {};details=native.get('prompt_tokens_details') or {}
        actual=(native.get('prompt_tokens'),native.get('completion_tokens'),details.get('cached_tokens',native.get('prompt_cache_hit_tokens')))
        if actual!=(row.get('input_tokens'),row.get('output_tokens'),row.get('cache_read_tokens')):issues.append('messages_actual_token_counters')
        if row.get('usage')!=native or row.get('message_usage')!=footer.get('usage') or row.get('cache_profile')!=profile:
            issues.append('messages_usage_evidence_mismatch')
        if row.get('finish_reason')!=footer.get('delta',{}).get('stop_reason'):issues.append('messages_finish_reason')
    if not times or times!=row.get('output_events') or (times[0],times[-1])!=(row.get('first_output_monotonic'),row.get('last_output_monotonic')):
        issues.append('messages_actual_output_times')
    content=''.join(fragments)
    if not content or content!=row.get('output_content') or hashlib.sha256(content.encode()).hexdigest()!=row.get('output_sha256'):
        issues.append('messages_output_integrity')
    return sorted(set(issues))
