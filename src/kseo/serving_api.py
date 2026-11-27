"""可复用标准库上线兼容层：真实 usage、双 metrics、上下文和全局 admission。

启动参数仅引用外部 JSON，不在源码保存部署地址或凭据。
"""
from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .util import KSEOError, read_json


class Admission:
    def __init__(self, requests, tokens):
        self.max_requests, self.max_tokens = requests, tokens
        self.lock = threading.Lock()
        self.active = {}
        self.acquired = self.released = self.rejected = 0

    @contextlib.contextmanager
    def reserve(self, request_id, tokens):
        with self.lock:
            if request_id in self.active:
                raise KSEOError('duplicate active request ID')
            if len(self.active) >= self.max_requests or sum(self.active.values()) + tokens > self.max_tokens:
                self.rejected += 1
                raise KSEOError('admission capacity exceeded')
            self.active[request_id] = tokens
            self.acquired += 1
        try:
            yield
        finally:
            with self.lock:
                del self.active[request_id]
                self.released += 1

    def snapshot(self):
        with self.lock:
            return dict(active_requests=len(self.active), reserved_tokens=sum(self.active.values()),
                        acquired_total=self.acquired, released_total=self.released,
                        rejected_total=self.rejected)


class ContextBudgetError(ValueError):
    """完整输入与调用方预算不能在原生上下文内满足。"""


class UpstreamProtocolError(ValueError):
    """后端返回无效数据，不能当作调用方请求错误。"""


class ForwardedMessagesError(ValueError):
    """模型服务的完整错误事件已原样透传，前端不得再生成一个。"""


def error_type(status):
    return {400:'invalid_request_error',401:'authentication_error',403:'permission_error',
            404:'not_found_error',413:'invalid_request_error',429:'rate_limit_error',
            504:'timeout_error',529:'overloaded_error'}.get(status,
            'invalid_request_error' if 400<=status<500 else 'api_error')


def output_budget(prompt_tokens, requested, context):
    if type(prompt_tokens) is not int or prompt_tokens < 0 or type(requested) is not int or requested <= 0:
        raise ValueError('invalid token count or output budget')
    if prompt_tokens >= context:
        raise ContextBudgetError('input exceeds context or leaves no generation space')
    if requested > context - prompt_tokens:
        raise ContextBudgetError('requested output budget exceeds remaining context length')
    return requested


APC_PROFILE='vllm_automatic_prefix_cache_v1'
CREATION_PROFILE='vllm_prefix_creation_v1'
CACHE_PROFILES={APC_PROFILE,CREATION_PROFILE}


def cache_usage(usage,profile=APC_PROFILE):
    """按显式后端合同映射互斥计数；不丢弃原生creation或把未知填零。"""
    if profile not in CACHE_PROFILES:raise ValueError('unknown cache usage profile')
    details = usage.get('prompt_tokens_details') or {}
    for owner,key in ((usage,'cache_creation_input_tokens'),(details,'cache_creation_tokens')):
        if key in owner and (type(owner[key]) is not int or owner[key]!=0):
            raise ValueError('backend cache creation semantics differ from the verified APC profile')
    # vLLM 0.34 emits this optional field as null when there is no separately
    # metered creation operation. The explicit APC profile defines creation=0;
    # an actual nonzero counter means a different profile and must not be lost.
    creation=details.get('created_cache_tokens')
    if profile==APC_PROFILE:
        if creation is not None and (type(creation) is not int or creation!=0):
            raise ValueError('backend exposes separate cache creation accounting')
        creation=0
    elif type(creation) is not int or creation<0:
        raise ValueError('backend did not provide actual cache creation tokens')
    cached = details.get('cached_tokens', usage.get('prompt_cache_hit_tokens'))
    prompt, output = usage.get('prompt_tokens'), usage.get('completion_tokens')
    if any(type(v) is not int or v < 0 for v in (prompt, output, cached)) or cached+creation > prompt:
        raise ValueError('backend did not provide valid actual cache/token usage')
    return dict(input_tokens=prompt-cached-creation, output_tokens=output,
                cache_creation_input_tokens=creation, cache_read_input_tokens=cached)


def messages_to_chat(payload, model_profile=None):
    if model_profile is not None:
        from .serving_messages import NATIVE_PROFILE, native_messages_to_chat
        if model_profile != NATIVE_PROFILE:
            raise ValueError('unknown Messages model profile')
        return native_messages_to_chat(payload)
    result = {k: v for k, v in payload.items() if k in ('model', 'max_tokens', 'temperature', 'top_p', 'stream', 'stop', 'seed', 'chat_template_kwargs')}
    result['messages'] = []
    if payload.get('system'):
        blocks = payload['system']
        text = blocks if isinstance(blocks, str) else '\n'.join(b['text'] for b in blocks if b.get('type') == 'text')
        result['messages'].append(dict(role='system', content=text))
    for message in payload['messages']:
        content = message['content']
        if isinstance(content, str):
            result['messages'].append(dict(role=message['role'], content=content)); continue
        text, thinking, calls, outputs = [], [], [], []
        for block in content:
            kind = block['type']
            if kind == 'text': text.append(block['text'])
            elif kind == 'thinking': thinking.append(block['thinking'])
            elif kind == 'tool_use': calls.append(dict(id=block['id'], type='function', function=dict(name=block['name'], arguments=json.dumps(block['input'], ensure_ascii=False))))
            elif kind == 'tool_result':
                value = block['content']
                if isinstance(value, list): value = '\n'.join(b['text'] for b in value if b.get('type') == 'text')
                outputs.append(dict(role='tool', tool_call_id=block['tool_use_id'], content=value))
            else: raise ValueError('unsupported Messages content block: ' + kind)
        if text or calls or thinking:
            row = dict(role=message['role'], content='\n'.join(text))
            if thinking: row['reasoning_content'] = '\n'.join(thinking)
            if calls: row['tool_calls'] = calls
            result['messages'].append(row)
        result['messages'].extend(outputs)
    if payload.get('tools'):
        result['tools'] = [dict(type='function', function=dict(name=t['name'], description=t.get('description', ''), parameters=t['input_schema'])) for t in payload['tools']]
    if 'tool_choice' in payload:
        choice = payload['tool_choice']; kind = choice['type']
        result['tool_choice'] = {'auto': 'auto', 'any': 'required', 'none': 'none'}.get(kind)
        if kind == 'tool': result['tool_choice'] = dict(type='function', function=dict(name=choice['name']))
        if result['tool_choice'] is None: raise ValueError('unsupported tool choice')
    if 'stop_sequences' in payload: result['stop'] = payload['stop_sequences']
    if payload.get('thinking') is not None:
        # Preserve the model default; an unimplemented thinking control must be explicit.
        raise ValueError('thinking overrides require an explicit model adapter; default thinking is preserved')
    return result


def stop_reason(reason, tool_called=False):
    # Some OpenAI backends finish a forced tool call with `stop`.
    # Preserve truncation; only a natural stop with actual tool blocks is tool_use.
    if reason == 'stop' and tool_called:
        return 'tool_use'
    return {'length': 'max_tokens', 'stop': 'end_turn', 'tool_calls': 'tool_use'}.get(reason, reason)


def full_message(chat,profile=APC_PROFILE):
    choice = chat['choices'][0]; msg = choice['message']; content = []
    reasoning = msg.get('reasoning_content', msg.get('reasoning'))
    if reasoning: content.append(dict(type='thinking', thinking=reasoning))
    if msg.get('content'): content.append(dict(type='text', text=msg['content']))
    for tool in msg.get('tool_calls') or []:
        content.append(dict(type='tool_use', id=tool['id'], name=tool['function']['name'], input=json.loads(tool['function']['arguments'])))
    return dict(id=chat['id'], type='message', role='assistant', model=chat['model'], content=content,
                stop_reason=stop_reason(choice['finish_reason'], bool(msg.get('tool_calls'))), stop_sequence=None, usage=cache_usage(chat['usage'],profile),kseo_backend_usage=chat['usage'],kseo_cache_profile=profile)


class Service(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256

    def __init__(self, config):
        if config.get('cache_usage_profile') not in CACHE_PROFILES:
            raise ValueError('需要显式验证的缓存usage profile；未知creation/read语义不能默认为0')
        if config.get('messages_model_profile') and config.get('service_role') != 'model_service':
            raise ValueError('HTTP协议转换仅允许部署在模型服务入口')
        if config.get('messages_passthrough') and config.get('messages_model_profile'):
            raise ValueError('透传入口不得同时配置协议转换')
        self.config = config
        self.admission = Admission(config['max_requests'], config['max_reserved_tokens'])
        self.log_lock = threading.Lock()
        super().__init__((config.get('host', '127.0.0.1'), config['port']), Handler)

    def connection(self):
        url = urlsplit(self.config['upstream'])
        cls = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
        return cls(url.hostname, url.port, timeout=self.config.get('timeout_seconds', 3600))

    def log(self, data):
        with self.log_lock:
            with Path(self.config['log']).open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(dict(wall_time=time.time(), **data), ensure_ascii=False) + '\n')


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'

    def log_message(self, *_): pass

    def send_json(self, status, value, headers=None):
        body = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status); self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        for name,value in (headers or {}).items():self.send_header(name,value)
        self.end_headers(); self.wfile.write(body)

    def error(self, status, message, *, code=None, kind=None, details=None, headers=None):
        error = dict(type=kind or error_type(status), message=message)
        if code is not None:
            error['code'] = code
        if isinstance(details,dict):error['details']=details
        self.send_json(status, dict(type='error',error=error,
            request_id=getattr(self,'request_id',None) or uuid.uuid4().hex),headers)

    def relay_error(self,response,*,anthropic,passthrough=False):
        """Only the model service converts backend errors; admission copies bytes."""
        raw=response.read();status=response.status
        headers={name:response.getheader(name) for name in ('Retry-After','X-Should-Retry','X-Request-Id') if response.getheader(name) is not None}
        if anthropic and not passthrough:
            try:value=json.loads(raw)
            except (ValueError,UnicodeError):value={}
            if not isinstance(value,dict):value={}
            source=value.get('error',{});source=source if isinstance(source,dict) else {}
            message=source.get('message',value.get('message'))
            if not isinstance(message,str) or not message:message='upstream returned HTTP '+str(status)
            kind=source.get('type') if value.get('type')=='error' else None
            if not isinstance(kind,str) or not kind:kind=None
            self.error(status,message,kind=kind,code=source.get('code'),details=source.get('details'),headers=headers)
        else:
            self.send_response(status);self.send_header('Content-Type',response.getheader('Content-Type','application/json'));self.send_header('Content-Length',str(len(raw)))
            for name,value in headers.items():self.send_header(name,value)
            self.end_headers();self.wfile.write(raw)

    def upstream(self, method, path, value=None):
        connection = self.server.connection()
        headers = {'Content-Type': 'application/json', 'X-Request-Id': getattr(self, 'request_id', uuid.uuid4().hex)}
        if self.server.config.get('api_key_env'):
            import os
            key = os.environ[self.server.config['api_key_env']]
            headers['Authorization'] = 'Bearer ' + key
        connection.request(method, path, body=None if value is None else json.dumps(value, ensure_ascii=False).encode(), headers=headers)
        return connection, connection.getresponse()

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/admission': self.send_json(200, self.server.admission.snapshot()); return
        if path not in ('/metrics', '/v1/metrics', '/health', '/healthcheck', '/v1/models'):
            self.error(404, 'unsupported endpoint'); return
        connection = None
        try:
            metrics = path in ('/metrics', '/v1/metrics')
            if metrics and (self.server.config.get('metrics_backends') or self.server.config.get('metrics_registry_url')):
                from .serving_metrics import collect, discover
                timeout = self.server.config.get('metrics_timeout_seconds', 15)
                sources = discover(self.server.config['metrics_registry_url'], timeout=timeout) if self.server.config.get('metrics_registry_url') else self.server.config['metrics_backends']
                text = collect(sources, timeout=timeout)
                for name, value in self.server.admission.snapshot().items():
                    text += '\nkseo_admission_' + name + ' ' + str(value)
                body = (text + '\n').encode()
                self.send_response(200);self.send_header('Content-Type','text/plain; version=0.0.4');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body);return
            connection, response = self.upstream('GET', '/metrics' if metrics else ('/health' if path == '/healthcheck' else path))
            body = response.read()
            if response.status == 200 and metrics:
                text = body.decode()
                if not text.strip() or 'vllm:' not in text: raise ValueError('missing real backend metrics')
                for name, value in self.server.admission.snapshot().items():
                    text += '\nkseo_admission_' + name + ' ' + str(value)
                body = (text + '\n').encode()
            self.send_response(response.status); self.send_header('Content-Type', response.getheader('Content-Type', 'application/json'))
            self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
        except (OSError, http.client.HTTPException, ValueError): self.error(502, 'upstream metrics/health failed')
        finally:
            if connection: connection.close()

    def event(self, kind, value):
        self.wfile.write(('event: '+kind+'\ndata: '+json.dumps(dict(type=kind, **value), ensure_ascii=False)+'\n\n').encode()); self.wfile.flush()

    def convert_stream(self, response):
        blocks = {}; usage = None; native_usage=None; finish = None; started = False; done = False
        first = last = None; times = []; tool_ids = {}
        for raw in response:
            line = raw.decode().strip()
            if not line.startswith('data:'): continue
            data = line[5:].strip()
            if data == '[DONE]': done = True; break
            row = json.loads(data)
            if row.get('error'): raise ValueError('upstream SSE error')
            if not started:
                self.event('message_start', dict(message=dict(id=row['id'], type='message', role='assistant', model=row['model'], content=[], usage={})))
                started = True
            if row.get('usage'):
                native_usage=row['usage'];usage=cache_usage(native_usage,self.server.config['cache_usage_profile'])
            for choice in row.get('choices', []):
                delta = choice.get('delta', {})
                finish = choice.get('finish_reason') or finish
                parts = []
                reasoning = delta.get('reasoning_content', delta.get('reasoning'))
                if reasoning: parts.append(('thinking', 'thinking_delta', 'thinking', reasoning))
                if delta.get('content'): parts.append(('text', 'text_delta', 'text', delta['content']))
                for kind, dtype, key, value in parts:
                    stamp = time.perf_counter(); first = stamp if first is None else first; last = stamp; times.append(stamp)
                    if kind not in blocks:
                        index = len(blocks); blocks[kind] = index
                        self.event('content_block_start', dict(index=index, content_block=dict(type=kind, **{key: ''})))
                    self.event('content_block_delta', dict(index=blocks[kind], delta=dict(type=dtype, **{key:value})))
                for tool in delta.get('tool_calls') or []:
                    kind = 'tool-'+str(tool['index']); function = tool.get('function') or {}
                    if kind not in blocks:
                        if not tool.get('id') or not function.get('name'): raise ValueError('tool identity missing')
                        blocks[kind] = len(blocks)
                        self.event('content_block_start', dict(index=blocks[kind], content_block=dict(type='tool_use', id=tool['id'], name=function['name'], input={})))
                    if function.get('arguments'):
                        stamp = time.perf_counter(); first = stamp if first is None else first; last = stamp; times.append(stamp)
                        self.event('content_block_delta', dict(index=blocks[kind], delta=dict(type='input_json_delta', partial_json=function['arguments'])))
        if not done or usage is None or finish is None: raise ValueError('incomplete upstream stream or usage')
        for index in blocks.values(): self.event('content_block_stop', dict(index=index))
        timing = dict(first_output_monotonic=first, last_output_monotonic=last, output_event_count=len(times), basis='output events; event count is not token count')
        self.event('message_delta', dict(delta=dict(stop_reason=stop_reason(finish, any(key.startswith('tool-') for key in blocks)), stop_sequence=None), usage=usage, kseo_timing=timing,kseo_backend_usage=native_usage,kseo_cache_profile=self.server.config['cache_usage_profile']))
        self.event('message_stop', {})
        return usage, timing

    def forward_messages_stream(self, response):
        """准入入口原样透传模型服务的Messages SSE，不转换或重建事件。"""
        done = False; usage = None; finish = None; first = last = None; count = 0; forwarded_error=False
        for raw in response:
            line = raw.decode().strip()
            if line.startswith('data:'):
                row = json.loads(line[5:].strip())
                kind = row.get('type')
                if kind == 'error':
                    forwarded_error=True
                if row.get('usage'):
                    usage = row['usage']
                if kind == 'message_delta':
                    finish = row.get('delta', {}).get('stop_reason') or finish
                if kind == 'content_block_delta':
                    delta = row.get('delta', {})
                    if any(delta.get(key) for key in ('text', 'thinking', 'partial_json')):
                        stamp = time.perf_counter();first = stamp if first is None else first;last = stamp;count += 1
                if kind == 'message_stop':
                    done = True
            self.wfile.write(raw);self.wfile.flush()
            if forwarded_error and not line:raise ForwardedMessagesError('model service Messages SSE error forwarded')
        if forwarded_error:raise ForwardedMessagesError('model service Messages SSE error forwarded')
        if not done or usage is None or finish is None:
            raise ValueError('incomplete model service Messages stream/usage')
        return usage, dict(first_output_monotonic=first, last_output_monotonic=last,
                           output_event_count=count, basis='forwarded output events; not token-level ITL')

    def do_POST(self):
        self.request_id = self.headers.get('X-Request-Id') or uuid.uuid4().hex
        connection = None; streaming_started = False; record = dict(request_id=self.request_id, event='request', status='failed', start_monotonic=time.perf_counter())
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0 or length > self.server.config.get('max_body_bytes', 32000000):
                self.error(413, 'invalid request body size'); return
            payload = json.loads(self.rfile.read(length)); path = urlsplit(self.path).path
            if path in ('/tokenize', '/detokenize'):
                connection, response = self.upstream('POST', path, payload)
                body = response.read(); self.send_response(response.status); self.send_header('Content-Type','application/json'); self.end_headers(); self.wfile.write(body); return
            if path == '/v1/messages/count_tokens':
                if self.server.config.get('messages_passthrough'):
                    connection, response = self.upstream('POST', path, payload)
                    if response.status!=200:
                        record['http_status']=response.status;self.relay_error(response,anthropic=True,passthrough=True);return
                    body = response.read();self.send_response(response.status);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(body)
                    record['status']='completed' if response.status==200 else 'failed';return
                converted = messages_to_chat(payload, self.server.config.get('messages_model_profile'))
                if self.server.config.get('served_model') and converted.get('model') != self.server.config['served_model']:
                    self.error(404, 'model is not served by this deployment');return
                token_body = {key: converted[key] for key in ('model','messages','tools','chat_template_kwargs') if key in converted}
                token_body['add_generation_prompt'] = True
                connection, response = self.upstream('POST', '/tokenize', token_body)
                if response.status != 200:
                    record['http_status']=response.status;self.relay_error(response,anthropic=True);return
                try:count = json.loads(response.read())['count']
                except (ValueError,KeyError,TypeError) as exc:raise UpstreamProtocolError('invalid tokenizer response') from exc
                if type(count) is not int or count < 0:
                    raise UpstreamProtocolError('tokenizer did not provide an actual token count')
                self.send_json(200, dict(input_tokens=count));record['status']='completed';return
            messages = path == '/v1/messages'
            passthrough_messages = messages and self.server.config.get('messages_passthrough', False)
            if path not in ('/v1/messages', '/v1/chat/completions', '/v1/completions'):
                self.error(404, 'unsupported endpoint'); return
            if messages and not passthrough_messages: payload = messages_to_chat(payload, self.server.config.get('messages_model_profile')); path = '/v1/chat/completions'
            if self.server.config.get('served_model') and payload.get('model') != self.server.config['served_model']:
                self.error(404, 'model is not served by this deployment'); return
            token_body = {k:payload[k] for k in ('model', 'messages', 'prompt', 'tools', 'chat_template_kwargs') if k in payload}
            if 'messages' in token_body: token_body['add_generation_prompt'] = True
            if isinstance(token_body.get('prompt'), list):
                prompt = token_body['prompt']
                if not prompt or any(type(t) is not int or t < 0 for t in prompt): raise ValueError('invalid explicit prompt token IDs')
                prompt_tokens = len(prompt)
            else:
                token_connection, token_response = self.upstream('POST', '/v1/messages/count_tokens' if passthrough_messages else '/tokenize', payload if passthrough_messages else token_body)
                try:
                    if token_response.status != 200:
                        record['http_status']=token_response.status;self.relay_error(token_response,anthropic=messages,passthrough=passthrough_messages);return
                    try:prompt_tokens = json.loads(token_response.read())['input_tokens' if passthrough_messages else 'count']
                    except (ValueError,KeyError,TypeError) as exc:raise UpstreamProtocolError('invalid tokenizer response') from exc
                    if type(prompt_tokens) is not int or prompt_tokens<0:raise UpstreamProtocolError('tokenizer did not provide an actual token count')
                finally: token_connection.close()
            requested = payload.get('max_completion_tokens', payload.get('max_tokens', 256))
            effective = output_budget(prompt_tokens, requested, self.server.config['context_length'])
            payload['max_tokens'] = effective; payload.pop('max_completion_tokens', None)
            record.update(prompt_tokens=prompt_tokens, requested_output_tokens=requested, effective_output_tokens=effective, reservation_order='tokenize,validate_budget,reserve,upstream')
            if payload.get('stream') and not passthrough_messages: payload['stream_options'] = dict(include_usage=True)
            with self.server.admission.reserve(self.request_id, prompt_tokens + effective), contextlib.ExitStack() as connections:
                connection, response = self.upstream('POST', path, payload)
                connections.callback(connection.close)
                connections.callback(response.close)
                if response.status != 200:
                    record['http_status'] = response.status
                    self.relay_error(response,anthropic=messages,passthrough=passthrough_messages);return
                if payload.get('stream'):
                    self.send_response(200); self.send_header('Content-Type','text/event-stream'); self.send_header('X-Request-Id',self.request_id); self.end_headers(); streaming_started = True
                    if passthrough_messages: record['usage'], record['timing'] = self.forward_messages_stream(response)
                    elif messages: record['usage'], record['timing'] = self.convert_stream(response)
                    else:
                        done = False; usage = None; first = last = None; finish = None
                        for raw in response:
                            line = raw.decode().strip()
                            if line.startswith('data:'):
                                data = line[5:].strip()
                                if data == '[DONE]': done = True
                                else:
                                    item = json.loads(data)
                                    if item.get('error'): raise ValueError('upstream SSE error')
                                    if item.get('usage'): usage = item['usage']
                                    for choice in item.get('choices', []):
                                        finish = choice.get('finish_reason') or finish
                                        delta = choice.get('delta') or {}
                                        if choice.get('text') or any(delta.get(k) for k in ('content','reasoning','reasoning_content','tool_calls')):
                                            stamp = time.perf_counter(); first = stamp if first is None else first; last = stamp
                            self.wfile.write(raw); self.wfile.flush()
                        if not done or usage is None or finish is None: raise ValueError('incomplete upstream stream/usage')
                        record['usage'] = usage
                        record['timing'] = dict(first_output_monotonic=first,last_output_monotonic=last,basis='observed output events; not token-level ITL')
                    record['status'] = 'completed'
                else:
                    try:
                        data = json.loads(response.read()); record['backend_usage']=data['usage']
                        record['usage'] = cache_usage(data['usage'],self.server.config['cache_usage_profile']) if messages and not passthrough_messages else data['usage']
                        result=full_message(data,self.server.config['cache_usage_profile']) if messages and not passthrough_messages else data
                    except (ValueError,KeyError,TypeError) as exc:raise UpstreamProtocolError('invalid backend response or usage') from exc
                    self.send_json(200,result);record['status'] = 'completed'
        except KSEOError as exc:
            record['error'] = str(exc)
            if not streaming_started: self.error(429, str(exc))
        except ForwardedMessagesError as exc:
            record['error']=str(exc)
        except UpstreamProtocolError as exc:
            record['error']=str(exc)
            if streaming_started:self.event('error',dict(error=dict(type='api_error',message='invalid backend response'),request_id=self.request_id))
            else:self.error(502,str(exc))
        except (ValueError, KeyError, TypeError) as exc:
            record['error'] = str(exc)
            if streaming_started: self.event('error', dict(error=dict(type='api_error',message='invalid backend stream/usage'),request_id=self.request_id))
            else: self.error(400, str(exc), code='context_length_exceeded' if isinstance(exc, ContextBudgetError) else None)
        except (OSError, http.client.HTTPException) as exc:
            record['error_type'] = type(exc).__name__
            if not streaming_started:
                try: self.error(502, 'upstream unavailable or client disconnected')
                except OSError: pass
        finally:
            if connection: connection.close()
            record['end_monotonic'] = time.perf_counter()
            self.server.log(record)


def main():
    parser = argparse.ArgumentParser(description='KSEO 推理服务 API 兼容层')
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args(); config = read_json(args.config)
    if config.get('cache_usage_profile') not in CACHE_PROFILES:
        raise KSEOError('需要经后端源码核验的显式 cache usage profile')
    for field in ('max_requests', 'max_reserved_tokens', 'context_length', 'port'):
        if type(config.get(field)) is not int or config[field] <= 0: raise KSEOError('invalid '+field)
    Service(config).serve_forever()


if __name__ == '__main__': main()
