#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
nodes=(glm54-day0)
if [[ ${DUAL:-0} == 1 ]]; then
    nodes=(glm54-day0-A glm54-day0-B)
fi
while ! curl -fsS --max-time 5 http://127.0.0.1:18080/health >/dev/null 2>&1; do
    for node in "${nodes[@]}";do
        if [[ $(docker inspect -f '{{.State.Status}}' "$node" 2>/dev/null) == exited ]]; then
            echo "$node exited during startup"
            exit 1
        fi
    done
    sleep 5
done
date -Is
curl -fsS http://127.0.0.1:18080/v1/models >ready.json
curl -fsS http://127.0.0.1:18080/metrics >metrics-ready.prom
curl -fsS http://127.0.0.1:19003/metrics >pool-ready.prom
for node in "${nodes[@]}"; do
    suffix=${node#glm54-day0}
    suffix=${suffix#-}
    docker inspect "$node" --format '{{json .Config.Cmd}}' >"deployment$suffix.json"
    curl -fsS "http://127.0.0.1:18080/metrics/node${suffix:-A}" >"metrics-node${suffix:-A}.prom"
done
if [[ -f deploymentB.json ]]; then
    cp deploymentA.json deployment.json
fi
nvidia-smi --query-gpu=index,name,uuid,memory.total,driver_version --format=csv >gpu.csv
bench/bin/python fixed.py chat-short 2 12
