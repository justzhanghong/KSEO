#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
out=results/replay-c140
test ! -e "$out"
proof=stability-evidence
mkdir "$proof"
nodes=(glm54-day0)
if [[ -s deploymentB.json ]];then
    nodes=(glm54-day0-A glm54-day0-B)
fi
snapshot() {
    date -Is
    docker inspect --format '{{.Name}} {{.Id}} {{.State.StartedAt}} {{.RestartCount}} {{.State.OOMKilled}} {{.State.Running}}' "${nodes[@]}"
    nvidia-smi --query-gpu=index,name,memory.used,temperature.gpu,power.draw --format=csv,noheader,nounits
}
start=$(date -Is)
snapshot >"$proof/before.txt"
(
    while :; do
        date -Is
        curl --max-time 8 -sS -w ' %{http_code} %{time_total}\n' http://127.0.0.1:18080/health || echo unavailable
        sleep 15
    done
) >"$proof/health.log" 2>&1 &
observer=$!
close() {
    kill "$observer" 2>/dev/null || true
    snapshot >"$proof/after.txt"
    for n in "${nodes[@]}" glm54-mooncake;do
        docker logs --since "$start" "$n" 2>&1 |grep -aiE 'out of memory|OutOfMemoryError|illegal memory access|fatal|EngineDeadError|Xid|Traceback|GPU fault|EngineCore failed' >"$proof/$n-issues.log" || true
    done
}
trap close EXIT
bench/bin/python -u business.py
bench/bin/python -u stability.py hourly
