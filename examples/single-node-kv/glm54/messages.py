"""Anthropic Messages bridge for GLM-5.4's native chat endpoint."""
import json
from aiohttp import web


def text_parts(items):
    if isinstance(items,str):
        return items
    content=[]
    for part in items:
        kind=part['type']
        if kind=='text':
            content.append(dict(type='text',text=part['text']))
        elif kind=='image':
            source=part['source']
            if source['type']!='base64':
                raise ValueError('only inline image sources')
            url='data:'+source['media_type']+';base64,'+source['data']
            content.append(dict(type='image_url',image_url=dict(url=url)))
        else:
            raise ValueError('unsupported content block')
    if all(p['type']=='text' for p in content):
        return ''.join(p['text'] for p in content)
    return content


def convert(data):
    result = {k:data[k] for k in ('model','max_tokens','stream','temperature','top_p',
                                   'top_k','reasoning_effort','chat_template_kwargs') if k in data}
    if data.get('stop_sequences'):
        result['stop'] = data['stop_sequences']
    if data.get('tools'):
        result['tools'] = [dict(type='function',function=dict(name=t['name'],
            description=t.get('description',''),parameters=t['input_schema'])) for t in data['tools']]
    choice = data.get('tool_choice')
    if choice:
        result['tool_choice'] = (dict(type='function',function={'name':choice['name']})
                                 if choice['type']=='tool' else {'any':'required'}.get(choice['type'],choice['type']))
        if choice.get('disable_parallel_tool_use'):
            result['parallel_tool_calls']=False
    messages=[]
    if data.get('system'):
        messages.append(dict(role='system',content=text_parts(data['system'])))
    for message in data['messages']:
        role = message['role']
        content = message['content']
        if isinstance(content,str):
            messages.append(dict(role=role,content=content))
            continue
        blocks=[]
        calls=[]
        reasoning=[]
        for item in content:
            if item['type']=='tool_result':
                value=text_parts(item['content'])
                messages.append(dict(role='tool',tool_call_id=item['tool_use_id'],content=value))
            elif item['type']=='tool_use':
                calls.append(dict(id=item['id'],type='function',function=dict(name=item['name'],
                    arguments=json.dumps(item['input'],ensure_ascii=False))))
            elif item['type']=='thinking':
                reasoning.append(item['thinking'])
            else:
                blocks.append(item)
        if blocks or calls or reasoning:
            msg=dict(role=role,content=text_parts(blocks))
            if calls:
                msg['tool_calls']=calls
            if reasoning:
                msg['reasoning_content']=''.join(reasoning)
            messages.append(msg)
    result['messages']=messages
    if result.get('stream'):
        result['stream_options']={'include_usage':True}
    return result


def usage(row):
    cached = (row.get('prompt_tokens_details') or {}).get('cached_tokens',0) or 0
    return dict(input_tokens=row.get('prompt_tokens',0)-cached,cache_read_input_tokens=cached,
                cache_creation_input_tokens=0,output_tokens=row.get('completion_tokens',0))


def reason(value):
    return {'length':'max_tokens','tool_calls':'tool_use','stop':'end_turn'}.get(value,'end_turn')


def blank(model,mid):
    return dict(id=mid,type='message',role='assistant',model=model,content=[],stop_reason=None,
                stop_sequence=None,usage=usage({}))


def convert_result(value):
    choice=value['choices'][0]
    data=choice['message']
    message=blank(value['model'],value['id'])
    message['usage']=usage(value['usage'])
    message['stop_reason']=reason(choice.get('finish_reason'))
    blocks=message['content']
    if data.get('reasoning'):
        blocks.append(dict(type='thinking',thinking=data['reasoning']))
    if data.get('content'):
        blocks.append(dict(type='text',text=data['content']))
    for call in data.get('tool_calls') or []:
        fn=call['function']
        blocks.append(dict(type='tool_use',id=call['id'],name=fn['name'],
                           input=json.loads(fn['arguments'] or '{}')))
    return message


async def messages(req,res,level):
    headers={'X-GLM-Effort':level}
    if res.status!=200:
        return web.Response(status=res.status,body=await res.read(),headers=headers,content_type='application/json')
    if res.content_type!='text/event-stream':
        value=await res.json()
        return web.json_response(convert_result(value),headers=headers, dumps=lambda obj:json.dumps(obj,ensure_ascii=False))
    out=web.StreamResponse(headers={**headers,'Content-Type':'text/event-stream','Cache-Control':'no-cache'})
    await out.prepare(req)
    async def send(kind,**fields):
        data=json.dumps(dict(type=kind,**fields),ensure_ascii=False)
        await out.write(f'event: {kind}\ndata: {data}\n\n'.encode())
    index=-1
    active=None
    finish=None
    started=False
    totals=None
    async for line in res.content:
        if not line.startswith(b'data:'):
            continue
        data=line[5:].strip()
        if data==b'[DONE]':
            break
        frame=json.loads(data)
        if frame.get('error'):
            await send('error',error=frame['error'])
            return out
        if not started:
            await send('message_start',message=blank(frame['model'],frame['id']))
            started=True
        if frame.get('usage'):
            totals=usage(frame['usage'])
        for choice in frame.get('choices') or []:
            finish=choice.get('finish_reason') or finish
            delta=choice.get('delta') or {}
            pieces=[]
            for key,kind in [('reasoning','thinking'),('reasoning_content','thinking'),('content','text')]:
                if delta.get(key):
                    pieces.append((kind,{kind:''},dict(type=kind+'_delta',**{kind:delta[key]})))
            for call in delta.get('tool_calls') or []:
                fn=call.get('function') or {}
                pieces.append(('tool'+str(call['index']),dict(type='tool_use',name=fn.get('name'),
                    id=call.get('id'),input={}),dict(type='input_json_delta',partial_json=fn.get('arguments',''))))
            for kind,block,patch in pieces:
                if active!=kind:
                    if active is not None:
                        await send('content_block_stop',index=index)
                    index+=1
                    active=kind
                    block.setdefault('type',kind)
                    await send('content_block_start',index=index,content_block=block)
                await send('content_block_delta',index=index,delta=patch)
    if active is not None:
        await send('content_block_stop',index=index)
    if not finish or not totals:
        await send('error',error=dict(type='api_error',message='incomplete upstream response'))
    else:
        await send('message_delta',delta=dict(stop_reason=reason(finish),stop_sequence=None),usage=totals)
        await send('message_stop')
    await out.write_eof()
    return out
