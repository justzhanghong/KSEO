"""GLM stream-progress diagnostic and independent hourly business-replay accounting."""
import asyncio
import gzip
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx
import business

perf = business.performance
BASE = 'http://127.0.0.1:18080'


def inspect_replay(folder):
    rows = [json.loads(s) for s in (folder/'requests.jsonl').read_text().splitlines()]
    contract = json.loads((folder/'contract.json').read_text())
    measured = json.loads((folder/'summary.json').read_text())
    seconds = contract['duration_seconds']
    assert seconds == 10800 and contract['concurrency_cap'] == 140
    assert len(rows) == sum(measured['status_counts'].values())
    groups = []
    for hour in range(3):
        part=[r for r in rows if hour*3600 <= r['started_s'] < (hour+1)*3600]
        counts=Counter(r['status'] for r in part)
        groups.append(dict(hour=hour+1,counts=counts,
                      fraction=counts['success']/len(part) if part else None))
    gaps=[r['max_sse_gap_s'] for r in rows if r.get('max_sse_gap_s') is not None]
    evidence=dict(hours=groups,peak=measured['peak_requests_on_wire'],
                  worst_hour=min((x['fraction'] for x in groups if x['fraction'] is not None),default=None),
                  missing_terminal=sum(not r.get('stop_event') for r in rows),
                  timeout=sum(r['status']=='timeout' for r in rows),
                  sse_gap_over_1s=sum(g>1 for g in gaps),
                  sse_gap_over_30s=sum(g>30 for g in gaps),
                  worst_sse_gap_s=max(gaps,default=None),
                  receipt_sha256=hashlib.sha256((folder/'requests.jsonl').read_bytes()).hexdigest())
    (folder/'hourly.json').write_text(json.dumps(evidence,indent=2))


async def decode():
    import decode_probe
    decode_probe.MODEL = 'GLM-5.4'
    dest = Path('results/decode-probe')
    dest.mkdir(parents=True)
    count = decode_probe.REQUESTS_PER_MODE_AND_WORKER
    lanes = 2 if Path('deploymentB.json').exists() else 1
    perf.METRICS.clear()
    for node in ('nodeA','nodeB')[:lanes]:
        perf.METRICS[node] = BASE+'/metrics/'+node
    modes = ('plain','auto-tool','strict-tool')
    lock = asyncio.Semaphore(lanes*decode_probe.TARGET_PARALLEL_PER_WORKER)
    start = monotonic()
    prefix = uuid4().hex
    async with httpx.AsyncClient(timeout=180,trust_env=False) as client:
        (dest/'before').mkdir()
        perf.save_scrapes(dest/'before',await perf.scrape(client))
        with gzip.open(dest/'streams.jsonl.gz','wt',encoding='utf-8',compresslevel=3) as raw:
            async def send(mode,i):
                async with lock:
                    body = decode_probe.request_body(mode,i)
                    record = await perf.stream_once(client,BASE+'/v1/chat/completions',body,
                                                    f'glm54-{prefix}-{mode}-{i}',start,raw)
                    record.update(mode=mode)
                    record['passed']=decode_probe.valid(record)
                    return record
            rows=await asyncio.gather(*(send(mode,i) for i in range(count*lanes) for mode in modes))
        (dest/'after').mkdir()
        perf.save_scrapes(dest/'after',await perf.scrape(client))
    (dest/'requests.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rows))
    gaps=[g for r in rows for g in r['sse_output_gaps']]
    result=dict(total=len(rows),passed=sum(r['passed'] for r in rows),
                entry_concurrency=lanes*decode_probe.TARGET_PARALLEL_PER_WORKER,
                terminal_reasons=Counter(f"{r['mode']}:{r.get('finish_reason')}" for r in rows),
                sse_output_event_gap_s=perf.statistics(gaps),max_sse_output_gap_s=max(gaps,default=None))
    (dest/'result.json').write_text(json.dumps(result,indent=2))
    print(json.dumps(result),flush=True)


if __name__ == '__main__':
    if sys.argv[1]=='decode':
        asyncio.run(decode())
    elif sys.argv[1]=='hourly':
        inspect_replay(Path('results/replay-c140'))
    else:
        raise SystemExit('choose decode or hourly')
