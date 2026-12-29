"""Run only against the dedicated Day0 endpoint."""
import asyncio
import os
import json
import time
from pathlib import Path

import aiohttp

BASE = 'http://127.0.0.1:18080'
MODEL = 'GLM-5.4'


async def main():
    out = Path('api-'+str(int(time.time())))
    out.mkdir()
    failures = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=360)) as client:
        async def check(name, path, body=None, expect=200, contains=None, effort=None):
            async with client.request('GET' if body is None else 'POST', BASE+path,json=body) as r:
                data = await r.text()
                ok = r.status == expect and (not contains or contains in data)
                if effort is not None:
                    ok = ok and r.headers.get('X-GLM-Effort') == effort
                if not ok:
                    failures.append(name)
                print(name,r.status,ok,r.headers.get('X-GLM-Effort'),data[:160] if not ok else '',flush=True)
                (out/(name+'.json')).write_text(json.dumps(dict(http=r.status,ok=ok,
                    effort=r.headers.get('X-GLM-Effort'),body=data),ensure_ascii=False))
                return ok

        await check('health','/health')
        await check('models','/v1/models',contains=MODEL)
        await check('metrics','/metrics',contains='vllm:')
        await check('nodeA','/metrics/nodeA',contains='vllm:')
        if os.environ.get('DUAL') == '1':
            await check('nodeB','/metrics/nodeB',contains='vllm:')
        msg = [dict(role='user',content='Answer with the single word Paris.')]
        chat = dict(model=MODEL,messages=msg,max_tokens=256,temperature=0)
        await check('chat','/v1/chat/completions',chat,contains='Paris')
        await check('sse','/v1/chat/completions',dict(chat,stream=True),contains='[DONE]')
        await check('off','/v1/chat/completions',dict(chat,chat_template_kwargs={'enable_thinking':False}),contains='Paris')
        await check('bad-model','/v1/chat/completions',dict(chat,model='unknown-model'),404)
        await check('bad-input','/v1/chat/completions',dict(chat,max_tokens=-1),400)
        await check('budget','/v1/completions',dict(model=MODEL,prompt=[1130]*256,max_tokens=8,
                    ignore_eos=True,stream=False),contains='usage')
        tool = dict(type='function',function=dict(name='city',description='Find city',
                      parameters=dict(type='object',properties={'name':{'type':'string'}},required=['name'])))
        await check('tools','/v1/chat/completions',dict(chat,tools=[tool],tool_choice='auto',
            messages=[dict(role='user',content='Use the city function to find Beijing.')]),contains='tool_calls')
        expected = {'low':'low', 'medium':'low', 'high':'high'}
        for effort in ('low','medium','high','xhigh','max','other',None):
            for stream in (False,True):
                await check(f'messages-{effort}-{stream}','/v1/messages',dict(chat,stream=stream,
                            output_config=dict(effort=effort),thinking={'type':'adaptive'}),
                            contains='message_stop' if stream else 'Paris',
                            effort=expected.get(effort,'max'))
        await check('disabled','/v1/messages',dict(chat,thinking={'type':'disabled'}),contains='Paris',effort='off')
        await check('default','/v1/messages',chat,contains='Paris',effort='max')
    if failures:
        raise SystemExit('failed API checks: '+', '.join(failures))


if __name__ == '__main__':
    asyncio.run(main())
