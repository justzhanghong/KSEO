"""GLM single-node fixed-shape acceptance, using actual streamed usage and wall clock."""
import asyncio
import json
import math
import os
import random
import statistics
import sys
import time
from pathlib import Path

import aiohttp

BASE = 'http://127.0.0.1:18080'
MODEL = 'GLM-5.4'
clock = time.monotonic
OUT = Path('results')
OUT.mkdir(exist_ok=True)


async def request(client, tokens, length, salt):
    body = dict(model=MODEL, prompt=tokens, max_tokens=length, temperature=0,
                ignore_eos=True, stream=True, stream_options={'include_usage': True})
    path = '/v1/completions'
    chat = isinstance(tokens, str)
    if chat:
        path = '/v1/chat/completions'
        body.pop('prompt')
        body.update(messages=[dict(role='user',content=tokens)],min_tokens=length,
                    temperature=1,top_p=1,chat_template_kwargs={'enable_thinking': False})
    if salt:
        body['cache_salt'] = salt
    start = clock()
    first = last = usage = None
    gap = 0
    done = False
    try:
        async with client.post(BASE+path, json=body) as res:
            if res.status != 200:
                raise RuntimeError((res.status, (await res.text())[:240]))
            async for line in res.content:
                if not line.startswith(b'data:'):
                    continue
                data = line[5:].strip()
                if data == b'[DONE]':
                    done = True
                    break
                event = json.loads(data)
                if event.get('usage'):
                    usage = event['usage']
                choice = (event.get('choices') or [{}])[0]
                delta = choice.get('delta') or {}
                if choice.get('text') or delta.get('content') or delta.get('reasoning') or delta.get('reasoning_content'):
                    now = clock()
                    if last:
                        gap = max(gap, now-last)
                    first = first or now
                    last = now
        cached = (usage.get('prompt_tokens_details') or {}).get('cached_tokens')
        ok = (done and first and (chat or usage['prompt_tokens'] == len(tokens))
              and usage['completion_tokens'] == length and type(cached) is int)
        return dict(start=start, end=clock(), ok=bool(ok), usage=usage,
                    hit=cached, gap=gap, ttft=first-start,
                    tpot=1000*(last-first)/max(1, length-1))
    except Exception as e:
        return dict(start=start, end=clock(), ok=False, error=repr(e)[:320])


def summary(rows, start, seconds, n, m, rate, c):
    valid = [r for r in rows if r['ok']]
    elapsed = clock()-start
    result = dict(n=n,m=m,rate=rate,c=c,seconds=seconds,elapsed=elapsed,
                  count=len(rows),success=len(valid),passed=False)
    if not valid:
        return result
    for field in ('ttft','tpot','gap'):
        values = sorted(r[field] for r in valid)
        result[field] = statistics.mean(values)
        for q in (50,99,100):
            result[field+str(q)] = values[math.ceil(len(values)*q/100)-1]
    result['hit'] = sum(r['hit'] for r in valid)/(n*len(valid))
    result['out_s'] = len(valid)*m/elapsed
    result['tpgs'] = len(valid)*(n+m)/elapsed/8
    result['passed'] = (result['ttft'] <= 10 and result['tpot'] <= 50 and
                        len(valid)/len(rows) >= .999 and abs(result['hit']-rate) <= max(.005, 256/n))
    return result


def frozen_cases():
    """Validate the entire Day0 load manifest before the first cache reset."""
    source = os.environ.get("FROZEN_CASES")
    if not source:
        return None
    cases = json.loads(Path(source).read_text(encoding="utf-8"))
    expected = {f"slo-{c}": [100000, 768, .95, c, 900] for c in (104, 122, 126, 128, 129, 130, 131, 140)}
    for k in (1, 8, 32, 64, 96, 128, 256):
        for rate in (0, 80, 95):
            for c in (1, 2, 4, 8, 16, 32, 48):
                expected[f"matrix-{k}k-{rate}-c{c}"] = [k * 1024, 256, rate / 100, c, 0]
    if cases.keys() != expected.keys():
        raise ValueError("Incomplete Day0 replay profiles")
    for point, shape in expected.items():
        entry = cases[point]
        if not isinstance(entry, list) or entry[1:] != shape or type(entry[0]) is not int:
            raise ValueError(f"Invalid replay shape for {point}")
    return cases


FROZEN = frozen_cases()


async def point(client, name, n, m, rate, c, seconds=0, *, replay_seed=None):
    if replay_seed is not None:
        if type(replay_seed) is not int or not name.startswith("matrix-") or seconds:
            raise ValueError("Expected an integer seed for a matrix replay")
        seed = replay_seed
    elif FROZEN is not None:
        case = FROZEN.get(name)
        if case is None or case[1:] != [n, m, rate, c, seconds]:
            raise ValueError(f"No matching frozen profile for {name}")
        seed = case[0]
    else:
        seed = random.SystemRandom().randrange(2**60)
    folder = OUT/name
    if (folder/'summary.json').exists():
        return json.loads((folder/'summary.json').read_text())['passed']
    if name.startswith('matrix-'):
        from campaign import reset
        reset(name)
    folder.mkdir()
    rng = random.Random(seed)
    salt = 'glm54-'+str(seed)
    target = round(n*rate)
    chat = os.getenv('WIRE','chat') == 'chat'
    def make(index):
        marker = ''.join(' note' if x=='1' else ' data' for x in f'{index:024b}'[::-1])
        return prefix + marker + ' data'*padding + '\\nContinue with a detailed technical essay.'
    if chat:
        prefix = 'Context '+str(seed)+'\n' + ' record'*max(0,target-20)
        padding = n-target
        for i in range(5):
            sample = await request(client,make(0),4,salt+'-calibration')
            (folder/f'calibrate-{i}.json').write_text(json.dumps(sample))
            usage = sample.get('usage')
            if not usage:
                raise RuntimeError(sample)
            if usage['prompt_tokens'] == n:
                break
            padding += n-usage['prompt_tokens']
        else:
            raise RuntimeError('failed to align chat tokens')
    else:
        prefix = rng.choices(range(1000, 60000), k=target)
    (folder/'case.json').write_text(json.dumps([seed,n,m,rate,c,seconds]))
    if rate:
        warm = await request(client,make(0) if chat else prefix,4,salt)
        (folder/'warm.json').write_text(json.dumps(warm))
        if not warm['ok']:
            raise RuntimeError(warm)
        if chat:
            replicas = 2 if Path('deploymentB.json').exists() else 1
            ready = 0
            for retry in range(5*replicas):
                await asyncio.sleep(2)
                check = await request(client,make(2**23 + retry),4,salt)
                (folder/f'warm-check-{retry}.json').write_text(json.dumps(check))
                if check['ok'] and abs(check['hit']-target) <= 256:
                    ready += 1
                    if ready >= replicas:
                        break
                else:
                    ready = 0
            else:
                raise RuntimeError(check)
    rows = []
    start = clock()
    import itertools
    sequence = itertools.count(1)
    with (folder/'requests.jsonl').open('x',buffering=1) as stream:
        async def worker():
            count = 0
            while (clock() < start+seconds if seconds else count < 3):
                prompt = make(next(sequence)) if chat else prefix + rng.choices(range(1000,60000), k=n-len(prefix))
                row = await request(client,prompt,m,salt if rate else salt+'-'+str(next(sequence)))
                if row.get('usage',{}).get('prompt_tokens') != n:
                    row['ok'] = False
                stream.write(json.dumps(row)+'\n')
                rows.append(row)
                count += 1
                if not row['ok'] and not any(r['ok'] for r in rows) and len(rows)>=c:
                    raise RuntimeError(row)
        await asyncio.gather(*(worker() for _ in range(c)))
    result = summary(rows,start,seconds,n,m,rate,c)
    (folder/'summary.json').write_text(json.dumps(result,indent=2))
    print(name,json.dumps(result),flush=True)
    return result['passed']


async def run(mode):
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=1024),
                                     timeout=aiohttp.ClientTimeout(total=3600)) as client:
        if mode == 'matrix':
            for rate in [0,.8,.95]:
                for k in [1,8,32,64,96,128,256]:
                    for c in [1,2,4,8,16,32,48]:
                        name = f'matrix-{k}k-{int(rate*100)}-c{c}'
                        if not (OUT/name/'summary.json').exists():
                            await point(client,name,k*1024,256,rate,c)
            return
        async def formal(c):
            name = f'slo-{c}'
            path = OUT/name/'summary.json'
            if path.exists():
                return json.loads(path.read_text())['passed']
            return await point(client,name,100000,768,.95,c,900)
        if mode == 'cache':
            # Compatibility for the original runner. Reuse the two 95% formal windows.
            for c in (104,140):
                await formal(c)
            return
        if mode == 'slo':
            a = await formal(104)
            b = await formal(140)
            lo, hi = (140,None) if b else ((104,140) if a else (0,104))
            if hi is None:
                for c in [192,256,320,384,448,512]:
                    if not await formal(c):
                        hi = c
                        break
                    lo = c
            while hi and hi-lo > 1:
                mid = (lo+hi)//2
                if await formal(mid):
                    lo = mid
                else:
                    hi = mid
            print('boundary',lo,hi)
        else:
            await point(client,mode,100000,768,.95,int(sys.argv[2]),int(sys.argv[3]))


if __name__ == '__main__':
    asyncio.run(run(sys.argv[1]))
