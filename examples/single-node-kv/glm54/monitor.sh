#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
exec 9>collect.lock
flock -n 9 || exit 73
while :; do
    date -Is
    bench/bin/python audit.py >audit-current.log 2>audit-error.log || tail -4 audit-error.log
    bench/bin/python evidence.py >last-evidence.json
    PYTHONPATH=src bench/bin/python - <<'PY'
from pathlib import Path
from time import time
from json import dumps, loads
from statistics import mean
items=[]
flags=[]
if Path('agent-boundary.json').exists():
    agent=loads(Path('agent-boundary.json').read_text())
    items.append('AgentX 通过和未达标相邻边界 '+str(agent))
if Path('formal.log').exists():
    for text in Path('formal.log').read_text().splitlines()[-2:]:
        if text.startswith('boundary'):
            items.append('100K 稳态边界 '+text.removeprefix('boundary '))
if Path('results/replay-c140').exists():
    items.append('匿名画像回放已创建独立归档目录。')
if Path('results/ax-wire-check/summary.json').exists():
    d=loads(Path('results/ax-wire-check/summary.json').read_text())
    items.append('AgentX 预检收到 %s 条有效响应，预检不占正式档位。'%d['valid_requests'])
if Path('formal.pid').exists() and Path('formal.log').exists():
    if 'Traceback' in Path('formal.log').read_text()[-1200:]:
        flags.append('SLO 测量遇到异常，正在核查首个失败样本。')
p=Path('progress.tmp')
p.write_text(dumps(dict(items=items,flags=flags),ensure_ascii=False))
p.replace('progress.json')
PY
    sleep 60
done
