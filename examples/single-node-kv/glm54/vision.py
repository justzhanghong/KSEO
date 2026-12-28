"""Probe gateway admission around the exact policy; raw results are private."""
import asyncio
import base64
import io
import json
import time
from pathlib import Path
import aiohttp
from PIL import Image

out = Path('vision-'+str(int(time.time())))
out.mkdir()


def png(size):
    f=io.BytesIO()
    Image.new('RGB',size,(240,20,20)).save(f,format='PNG')
    return 'data:image/png;base64,'+base64.b64encode(f.getvalue()).decode()


async def run():
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300)) as s:
        cases=[('basic',1,(224,224),200),('ten',10,(224,224),200),
               ('eleven',11,(224,224),400),('small',1,(14,64),400),
               ('outside-width',1,(7681,512),400),('outside-height',1,(512,4321),400)]
        results=[]
        for key,num,shape,status in cases:
            item=dict(type='image_url',image_url={'url':png(shape)})
            content=[item]*num+[dict(type='text',text='What is the dominant color of every image? Answer RED only.')]
            payload=dict(model='GLM-5.4',max_tokens=128,temperature=0,
                         chat_template_kwargs={'enable_thinking':False},messages=[dict(role='user',content=content)])
            async with s.post('http://127.0.0.1:18080/v1/chat/completions',json=payload) as r:
                raw=await r.read()
                (out/(key+'.response')).write_bytes(raw)
                good=r.status==status
                if good and status==200:
                    answer=json.loads(raw)['choices'][0]['message']['content']
                    good=bool(answer and 'red' in answer.lower())
                record=dict(case=key,images=num,shape=shape,expected=status,http=r.status,ok=good)
                results.append(record)
                print(record,flush=True)
        (out/'summary.json').write_text(json.dumps(results,indent=2))
        if not all(x['ok'] for x in results):
            raise SystemExit(1)


if __name__=='__main__':
    asyncio.run(run())
