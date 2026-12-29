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


def image_url(size, fmt):
    f=io.BytesIO()
    Image.new('RGB',size,(240,20,20)).save(f,format=fmt)
    return 'data:image/'+fmt.lower()+';base64,'+base64.b64encode(f.getvalue()).decode()


async def run():
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300)) as s:
        cases = [
            ('basic', 1, (224,224), 'PNG', 200),
            ('jpeg', 1, (224,224), 'JPEG', 200),
            ('webp', 1, (224,224), 'WEBP', 200),
            ('eleven', 11, (224,224), 'PNG', 200),
            ('fifty', 50, (224,224), 'WEBP', 200),
            ('fifty-one', 51, (224,224), 'PNG', 400),
            ('width-limit', 1, (6000,512), 'JPEG', 200),
            ('height-limit', 1, (512,6000), 'PNG', 200),
            ('outside-width', 1, (6001,512), 'JPEG', 400),
            ('outside-height', 1, (512,6001), 'PNG', 400),
            ('oversize', 1, (224,224), 'PNG', 400),
            ('below-limit', 1, (224,224), 'PNG', 200),
        ]
        results=[]
        for key,num,shape,fmt,status in cases:
            url = image_url(shape, fmt)
            if key in ('oversize', 'below-limit'):
                header, encoded = url.split(',', 1)
                size = 5_000_000 if key == 'oversize' else 4_999_999
                blob = base64.b64decode(encoded).ljust(size, b'\0')
                url = header + ',' + base64.b64encode(blob).decode()
            item=dict(type='image_url',image_url={'url':url})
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
                record=dict(case=key,images=num,format=fmt,shape=shape,expected=status,http=r.status,ok=good)
                results.append(record)
                print(record,flush=True)
        (out/'summary.json').write_text(json.dumps(results,indent=2))
        if not all(x['ok'] for x in results):
            raise SystemExit(1)


if __name__=='__main__':
    asyncio.run(run())
