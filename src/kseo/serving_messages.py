"""Messages到官方vLLM的协议转换；不修改模型、Attention或MoE算子。

qwen3_5_native_v1显式使用原生多模态、enable_thinking和thinking_token_budget。
缓存标记不伪造写入计数；真实缓存usage仍由后端计量。
"""
from __future__ import annotations

import base64
import binascii
import json
from urllib.parse import urlsplit

NATIVE_PROFILE = 'qwen3_5_native_v1'


def image_part(block):
    source = block['source']
    kind = source['type']
    if kind == 'base64':
        media = source['media_type']
        if media not in ('image/png', 'image/jpeg', 'image/gif', 'image/webp'):
            raise ValueError('unsupported image media type')
        value = source['data']
        if not isinstance(value, str) or not value:
            raise ValueError('empty image data')
        try:
            raw = base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ValueError('invalid base64 image') from error
        if not raw:
            raise ValueError('empty image data')
        url = 'data:' + media + ';base64,' + value
    elif kind == 'url':
        url = source['url']
        parsed = urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError('image URL must use HTTP(S) without embedded credentials')
    else:
        raise ValueError('unsupported image source; use base64 or HTTP(S) URL')
    return dict(type='image_url', image_url=dict(url=url))


def body_parts(content):
    if isinstance(content, str):
        return [dict(type='text', text=content)]
    if not isinstance(content, list):
        raise ValueError('message content must be text or a block list')
    result = []
    for block in content:
        if block.get('type') == 'text':
            if not isinstance(block.get('text'), str):
                raise ValueError('text block requires text')
            result.append(dict(type='text', text=block['text']))
        elif block.get('type') == 'image':
            result.append(image_part(block))
        else:
            raise ValueError('unsupported content block: ' + str(block.get('type')))
    return result


def native_content(parts):
    if all(part['type'] == 'text' for part in parts):
        return '\n'.join(part['text'] for part in parts)
    return parts


def native_messages_to_chat(payload):
    result = {key: payload[key] for key in ('model', 'max_tokens', 'temperature', 'top_p', 'stream', 'seed') if key in payload}
    result['messages'] = []
    if payload.get('system'):
        parts = body_parts(payload['system'])
        if any(part['type'] != 'text' for part in parts):
            raise ValueError('system blocks must be text')
        result['messages'].append(dict(role='system', content=native_content(parts)))
    for message in payload['messages']:
        role = message['role']
        if role not in ('user', 'assistant', 'system'):
            raise ValueError('unsupported Messages role')
        content = message['content']
        if role == 'system':
            # Claude Code可在消息末尾追加日期；官方Qwen模板只接受首条system。
            # 系统内容保留其角色优先级及相对顺序，合并至首条，不丢弃或转成user。
            parts = body_parts(content)
            if any(part['type'] != 'text' for part in parts):
                raise ValueError('system blocks must be text')
            text = native_content(parts)
            if result['messages'] and result['messages'][0]['role'] == 'system':
                result['messages'][0]['content'] += '\n' + text
            else:
                result['messages'].insert(0, dict(role='system', content=text))
            continue
        if isinstance(content, str):
            result['messages'].append(dict(role=role, content=content))
            continue
        if not isinstance(content, list):
            raise ValueError('message content must be text or a block list')
        parts, reasoning, calls = [], [], []

        def flush_parts():
            if parts:
                result['messages'].append(dict(role=role, content=native_content(parts.copy())))
                parts.clear()

        for block in content:
            kind = block['type']
            if kind in ('text', 'image'):
                parts.extend(body_parts([block]))
            elif kind == 'thinking' and role == 'assistant':
                reasoning.append(block['thinking'])
            elif kind == 'tool_use' and role == 'assistant':
                calls.append(dict(id=block['id'], type='function', function=dict(name=block['name'], arguments=json.dumps(block['input'], ensure_ascii=False))))
            elif kind == 'tool_result' and role == 'user':
                flush_parts()
                result['messages'].append(dict(role='tool', tool_call_id=block['tool_use_id'],
                    content=native_content(body_parts(block.get('content', '')))))
            else:
                raise ValueError('unsupported Messages content block: ' + kind)
        if parts or calls or reasoning:
            row = dict(role=role, content=native_content(parts))
            if reasoning:
                row['reasoning'] = '\n'.join(reasoning)
            if calls:
                row['tool_calls'] = calls
            result['messages'].append(row)
    if payload.get('tools'):
        result['tools'] = [dict(type='function', function=dict(name=tool['name'],
            description=tool.get('description', ''), parameters=tool['input_schema'])) for tool in payload['tools']]
    if 'tool_choice' in payload:
        choice = payload['tool_choice']
        kind = choice['type']
        if kind == 'tool':
            result['tool_choice'] = dict(type='function', function=dict(name=choice['name']))
        elif kind in ('auto', 'any', 'none'):
            result['tool_choice'] = {'auto': 'auto', 'any': 'required', 'none': 'none'}[kind]
        else:
            raise ValueError('unsupported tool choice')
        if 'disable_parallel_tool_use' in choice:
            if type(choice['disable_parallel_tool_use']) is not bool:
                raise ValueError('disable_parallel_tool_use must be boolean')
            result['parallel_tool_calls'] = not choice['disable_parallel_tool_use']
    if 'stop_sequences' in payload:
        result['stop'] = payload['stop_sequences']
    template = dict(payload.get('chat_template_kwargs') or {})
    if payload.get('thinking') is not None:
        thinking = payload['thinking']
        kind = thinking['type']
        if kind not in ('adaptive', 'enabled', 'disabled'):
            raise ValueError('unsupported thinking mode')
        enabled = kind != 'disabled'
        if 'enable_thinking' in template and template['enable_thinking'] is not enabled:
            raise ValueError('conflicting thinking controls')
        template['enable_thinking'] = enabled
        if 'budget_tokens' in thinking:
            budget = thinking['budget_tokens']
            if not enabled or type(budget) is not int or budget <= 0:
                raise ValueError('invalid thinking budget')
            result['thinking_token_budget'] = budget
    if template:
        result['chat_template_kwargs'] = template
    if payload.get('output_config'):
        config = payload['output_config']
        if set(config) - {'effort'}:
            raise ValueError('unsupported output_config field')
        effort = config.get('effort')
        if effort not in ('low', 'medium', 'high', 'max'):
            raise ValueError('unsupported effort')
        # 使用官方请求字段；具体effort效果由原生模型模板决定，不承诺Claude同等预算。
        result['reasoning_effort'] = effort
    management = payload.get('context_management')
    if management:
        if set(management) != {'edits'} or any(edit != {'type': 'clear_thinking_20251015', 'keep': 'all'} for edit in management['edits']):
            raise ValueError('context editing is not supported; only keep-all is equivalent')
    return result
