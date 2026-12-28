"""Exercise the largest observed business input once per backend through public gateway."""
import asyncio
import json
import time
from pathlib import Path

import httpx
import business


async def run():
    p=Path('results/native-context-check')
    p.mkdir(parents=True)
    rows=business.replay.freeze_source(Path('data/business-replay-v3/source_profile.jsonl.gz'),
                                       Path('replay.sha256').read_text().split()[0])
    target=max(r.get('source_input_tokens') or 0 for r in rows)
    worst=max((r.get('source_input_tokens') or 0)+(r.get('source_requested_output_budget') or 0) for r in rows)
    assert len(rows)==46848 and 263168 < worst <= business.replay.CONTEXT
    port='http://127.0.0.1:18080'
    out=[]
    async with httpx.AsyncClient(timeout=1200,trust_env=False) as client:
        for tag in ['nodeA','nodeB']:
            rr=await client.get(port+'/metrics/'+tag)
            rr.raise_for_status()
            (p/(tag+'.prom')).write_text(rr.text)
        for i in range(2):
            data=dict(model='GLM-5.4',prompt=[3010+i]+[1725]*(target-1),max_tokens=8,
                      ignore_eos=True,temperature=0)
            then=time.monotonic()
            reply=await client.post(port+'/v1/completions',json=data)
            entry=dict(status=reply.status_code,elapsed=time.monotonic()-then,usage=reply.json().get('usage'),
                       max_target=target,largest_budgeted=worst)
            out.append(entry)
            (p/'result.json').write_text(json.dumps(out,indent=2))
            print(json.dumps(entry),flush=True)
            reply.raise_for_status()
            assert entry['usage']['prompt_tokens']==target and entry['usage']['completion_tokens']==8


if __name__=='__main__':
    asyncio.run(run())
