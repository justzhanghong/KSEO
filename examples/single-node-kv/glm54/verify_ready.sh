#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
while ! curl -fsS --max-time 5 http://127.0.0.1:18080/health >/dev/null 2>&1; do
    if [[ $(docker inspect -f '{{.State.Status}}' glm54-day0) == exited ]]; then
        echo 'Service startup failed'
        exit 1
    fi
    sleep 5
done
date -Is
curl -fsS http://127.0.0.1:18080/v1/models >ready.json
curl -fsS http://127.0.0.1:18080/metrics >metrics-ready.prom
curl -fsS http://127.0.0.1:19003/metrics >pool-ready.prom
docker inspect glm54-day0 --format '{{json .Config.Cmd}}' >deployment.json
nvidia-smi --query-gpu=index,name,uuid,memory.total,driver_version --format=csv >gpu.csv
bench/bin/python fixed.py chat-short 2 12
