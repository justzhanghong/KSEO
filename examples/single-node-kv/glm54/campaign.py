"""Serial post-SLO validation. Preserve each cold epoch and measured raw evidence."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request as http

ROOT=Path(__file__).resolve().parent
os.chdir(ROOT)
LOG=ROOT/'results'
LOG.mkdir(exist_ok=True)


def execute(*args):
    print(time.strftime('%F %T'),*args,flush=True)
    subprocess.run(args,check=True)


def read(path):
    return json.loads(path.read_text())


def marker(message):
    temp = Path('state.tmp')
    temp.write_text(json.dumps(dict(steps=[message],alerts=[]),ensure_ascii=False))
    temp.replace('progress.json')
    print(time.strftime('%F %T'),message,flush=True)


def nodes():
    return (19181,19182) if Path('deploymentB.json').exists() else (19181,)


def observe(folder,name):
    counters = {}
    for index, port in enumerate(nodes()):
        with http.urlopen(f'http://127.0.0.1:{port}/metrics',timeout=10) as response:
            text=response.read()
            suffix = '-B' if index else ''
            (folder/(name+suffix+'.prom')).write_bytes(text)
        metrics = {line.split('{')[0]:float(line.split()[-1]) for line in text.decode().splitlines()
                   if line.startswith(('vllm:num_requests_running{','vllm:kv_cache_usage_perc{','vllm:num_requests_waiting{'))}
        for key in ['vllm:num_requests_running','vllm:kv_cache_usage_perc','vllm:num_requests_waiting']:
            counters[key] = counters.get(key,0) + metrics[key]
    with http.urlopen('http://localhost:19003/metrics',timeout=10) as response:
        (folder/(name+'.pool.prom')).write_bytes(response.read())
    return counters


def reset(name):
    dest=Path('epochs')/name
    dest.mkdir(parents=True,exist_ok=True)
    dest = dest / str(time.time_ns())
    dest.mkdir()
    before=observe(dest,'before')
    if any(before.get(key,1) for key in ['vllm:num_requests_running','vllm:num_requests_waiting']):
        raise RuntimeError('engine is not idle')
    for port in nodes():
        url=f'http://127.0.0.1:{port}/reset_prefix_cache?reset_connector=true&reset_external=true'
        with http.urlopen(http.Request(url,method='POST'),timeout=180) as response:
            (dest/f'ack-{port}.json').write_text(json.dumps(dict(status=response.status,body=response.read().decode())))
    for i in range(15):
        counters=observe(dest,'after')
        log=subprocess.check_output(['docker','logs','--tail','2','glm54-mooncake'],stderr=subprocess.STDOUT,text=True)
        (dest/'pool.log').write_text(log)
        if counters.get('vllm:kv_cache_usage_perc') == 0 and 'Mem Storage: 0 B / 2.00 TB' in log:
            cold=dict(passed=True,ready_wall_time=time.time(),case_id=name,epoch=dest.name,
                      native_idle_counters_zero=True,proof=str(dest.resolve()),ports=nodes())
            (dest.parent/'cold.json').write_text(json.dumps(cold))
            return
        time.sleep(2)
    raise RuntimeError('cold cache reset unverified')


def agent(c):
    name=f'agentx-{c}'
    out=LOG/name
    if not (out/'summary.json').is_file():
        marker(f'AgentX C{c}，冷启动检查、1200 秒正式窗口与自然排空。')
        reset(name)
        execute(sys.executable,'agentx.py',str(c),str(out))
        observe(out,'final')
    d=read(out/'summary.json')
    if d['failures'] or not d['valid_requests']:
        raise RuntimeError('AgentX technical failure, check raw responses')
    return d['latency_slo_pass']


def curve():
    from agentx_integer import bisect
    left = 0
    for c in range(64, 2049, 64):
        if agent(c):
            left = c
            continue
        passed, over = bisect(left, c, agent)
        write = dict(last_pass=passed or None, first_fail=over, adjacent=True)
        Path("agent-boundary.json").write_text(json.dumps(write))
        return
    raise RuntimeError("no upper failure through the tested safety cap")


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('stage',choices=['agentx','matrix','replay','api','agentx-smoke'])
    args=parser.parse_args()
    if args.stage=='agentx':
        curve()
    if args.stage=='agentx-smoke':
        response=subprocess.run([sys.executable,'vision.py'],check=False)
        Path('vision-status.json').write_text(json.dumps({'http_check_exit':response.returncode}))
        print('vision checks',response.returncode,flush=True)
        if response.returncode:
            raise SystemExit(response.returncode)
        reset('ax-wire-check')
        execute(sys.executable,'agentx.py','4',str(LOG/'ax-wire-check'),'--seconds','60')
    if args.stage=='matrix':
        execute(sys.executable,'fixed.py','matrix')
    if args.stage=='replay':
        execute(sys.executable,'business.py')
    if args.stage=='api':
        execute(sys.executable,'smoke.py')
