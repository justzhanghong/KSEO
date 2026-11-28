"""KSEO Messages流式速度采集；保留原始SSE，token数取后端usage。"""
from __future__ import annotations
import hashlib
import base64
import json
import time
import urllib.error
import urllib.request


def measure_messages(row, endpoint, *, timeout=3600, deadline_monotonic=None):
    if not endpoint.rstrip('/').endswith('/v1/messages'):
        raise ValueError('Messages负载必须使用同一模型服务的/v1/messages入口')
    original = row['payload']
    payload = {**original, 'stream': True}
    result = dict(request_id=row['request_id'], body_tokens=row.get('body_tokens'),
                  expected_input_tokens=row.get('input_tokens'), planned_output_tokens=original.get('max_tokens'),
                  payload_sha256=hashlib.sha256(json.dumps(original,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest(),
                  protocol='kseo_messages_v1', status='failed', wall_start=time.time(), start_monotonic=time.perf_counter(),
                  first_output_monotonic=None, last_output_monotonic=None, output_events=[],
                  sse_lines=[], usage=None, finish_reason=None)
    fragments=[];done=False
    request=urllib.request.Request(endpoint,data=json.dumps(payload,ensure_ascii=False).encode(),method='POST',
                                   headers={'Content-Type':'application/json','X-Request-Id':row['request_id']})
    try:
        call_monotonic = time.perf_counter()
        if deadline_monotonic is not None and call_monotonic>=deadline_monotonic:
            result.update(status='not_dispatched',dispatch_not_started=True,error_type='load_window_closed')
            return result
        result['client_call_monotonic'] = call_monotonic
        with urllib.request.urlopen(request,timeout=timeout) as response:
            result['http_status']=response.status
            for raw in response:
                received=time.perf_counter();line=raw.decode('utf-8').rstrip('\r\n')
                result['sse_lines'].append(dict(line=line,receive_monotonic=received))
                if not line.startswith('data:'):continue
                if done:raise ValueError('Messages结束事件后还有数据')
                event=json.loads(line[5:]);kind=event.get('type')
                if kind=='error':raise ValueError('Messages流式服务错误')
                values=[]
                if kind=='content_block_delta':
                    delta=event.get('delta',{})
                    for field in ['text','thinking','partial_json']:
                        if isinstance(delta.get(field),str) and delta[field]:values.append(delta[field])
                elif kind=='content_block_start':
                    block=event.get('content_block',{})
                    for field in ['text','thinking']:
                        if isinstance(block.get(field),str) and block[field]:values.append(block[field])
                elif kind=='message_delta':
                    result['message_usage']=event.get('usage')
                    result['usage']=event.get('kseo_backend_usage')
                    result['cache_profile']=event.get('kseo_cache_profile')
                    result['finish_reason']=event.get('delta',{}).get('stop_reason')
                elif kind=='message_stop':done=True
                if values:
                    fragments.extend(values);result['output_events'].append(received)
                    if result['first_output_monotonic'] is None:result['first_output_monotonic']=received
                    result['last_output_monotonic']=received
        if not done or result['first_output_monotonic'] is None or not result['finish_reason']:
            raise ValueError('Messages流式结束或生成事件不完整')
        native=result['usage'] or {};details=native.get('prompt_tokens_details') or {}
        result.update(input_tokens=native.get('prompt_tokens'),output_tokens=native.get('completion_tokens'),
                      cache_read_tokens=details.get('cached_tokens',native.get('prompt_cache_hit_tokens')))
        if any(type(result[k]) is not int or result[k]<0 for k in ['input_tokens','output_tokens','cache_read_tokens']):
            raise ValueError('缺少实际后端token计量，不能补零')
        result['status']='completed'
    except Exception as error:
        result['error_type']=type(error).__name__
        if isinstance(error,urllib.error.URLError) and isinstance(error.reason,BaseException):
            result['transport_error_reason_type']=type(error.reason).__name__
        if isinstance(error,urllib.error.HTTPError):
            result['http_status']=error.code
            try:
                body = error.read()
            except Exception as read_error:
                result['http_error_body_read_error'] = type(read_error).__name__
                body = None
            finally:
                error.close()
            if body is not None:
                result['http_error_body_base64'] = base64.b64encode(body).decode('ascii')
                result['http_error_body_sha256']=hashlib.sha256(body).hexdigest()
            result['http_error_content_type'] = error.headers.get('Content-Type') if error.headers else None
    finally:
        result.update(end_monotonic=time.perf_counter(),wall_end=time.time(),stream_done=done,
                      output_content=''.join(fragments))
        result['output_sha256']=hashlib.sha256(result['output_content'].encode()).hexdigest()
    return result
