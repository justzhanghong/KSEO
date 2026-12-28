"""Day0 GLM AgentX. Invoke from the task root with PYTHONPATH=src."""
import argparse
import concurrent.futures
import json
import time
from pathlib import Path

from kseo.serving_agentx_engine import GraphReplay
from kseo.serving_agentx_transport import Workload, capture, sha, write
from kseo.serving_agentx_auditor import statistics


def workload():
    paths = {
        'source_manifest':'source-frozen-v1/manifest.json',
        'graph_manifest':'agent-dag-v1/manifest.json',
        'graph_audit':'agent-dag-v1/independent_audit.json',
        'token_pool':'target-token-pool-v1/token_pool.json',
        'target_recipe':'target-recipe-v1/recipe.json',
    }
    assets = {}
    for key,name in paths.items():
        path = Path('data/final-curve-'+name).resolve()
        assets[key] = dict(path=str(path),sha256=sha(path))
    data = Workload(assets)
    # The Day0 graph uses explicit numeric IDs. Verify their entire domain
    # against this checkpoint before sending any of them to GLM.
    token_file = Path('/data/b300/models/GLM-5.4/tokenizer.json')
    tokenizer = json.loads(token_file.read_text())
    valid = set(tokenizer['model']['vocab'].values())
    valid.difference_update(row['id'] for row in tokenizer['added_tokens'] if row['special'])
    if not set(data.tokens + data.alphabet) <= valid:
        raise ValueError('AgentX ID pool contains invalid GLM input')
    assets['target_tokenizer'] = dict(path=str(token_file),sha256=sha(token_file))
    return data, assets


def point(concurrency, duration, out):
    data, assets = workload()
    config = dict(mode='measured',endpoint='http://127.0.0.1:18080/v1/completions',
                  model='GLM-5.4',gpu_count=8,assets=assets,concurrency=concurrency,
                  duration_seconds=duration,request_timeout_seconds=3600,seed=20261128,
                  max_http_inflight=2048,phase='day0_diagnostic')
    out.mkdir(parents=True)
    write(out/'config.json',config)
    (out/'raw').mkdir()
    jobs = {}
    records = []
    t0 = time.monotonic()
    engine = GraphReplay(data.graphs,concurrency=concurrency,start=t0,window_seconds=duration,
                         seed=config['seed'],context_length=data.context_length,
                         max_http_inflight=config['max_http_inflight'])
    window = dict(origin_monotonic=t0,deadline_monotonic=engine.deadline)
    write(out/'window.json',window)
    serial = 0
    with (out/'events.jsonl').open('x',buffering=1) as events, \
            (out/'requests.jsonl').open('x',buffering=1) as requests, \
            concurrent.futures.ThreadPoolExecutor(max_workers=config['max_http_inflight']) as pool:
        while True:
            for task in [t for t in jobs if t.done()]:
                work = jobs.pop(task)
                row = task.result()
                engine.complete_request(work['handle'],end_monotonic=row['end_monotonic'],
                                        status=row['status'],posted=row['posted'])
                if row['posted']:
                    requests.write(json.dumps(row)+'\n')
                    records.append(row)
            now = time.monotonic()
            for work in engine.ready_requests(now):
                folder = out/'raw'/f'{serial:07d}'
                jobs[pool.submit(capture,work,data,config,folder)] = work
                serial += 1
            for event in engine.drain_events():
                events.write(json.dumps(event)+'\n')
            if now >= engine.deadline and not jobs:
                break
            pause = min(.05,max(0,engine.next_due()-now)) if now<engine.deadline else .05
            if jobs:
                concurrent.futures.wait(jobs,timeout=pause,return_when=concurrent.futures.FIRST_COMPLETED)
            else:
                time.sleep(pause)
    state = engine.snapshot()
    write(out/'scheduler_state.json',state)
    summary = statistics(records,window,config)
    summary['independent_audit_required'] = True
    write(out/'summary.json',summary)
    print(json.dumps(summary),flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('concurrency',type=int)
    parser.add_argument('path',type=Path)
    parser.add_argument('--seconds',type=int,default=1200)
    args = parser.parse_args()
    point(args.concurrency,args.seconds,args.path)
