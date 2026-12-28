#!/usr/bin/env bash
# Start a new isolated service instance only with free GPUs.
set -euo pipefail
cd "$(dirname "$0")"
umask 077
mkdir -p results
if [[ ! -s gateway.key ]]; then
    openssl rand -hex 32 >gateway.key
fi
if [[ ! -x bench/bin/python ]]; then
    python3 -m venv bench
    bench/bin/python -m pip install -r requirements.txt
fi
export DUAL=${DUAL:-0}
nohup env GLM_API_KEY="$(cat gateway.key)" bench/bin/python gateway.py >gateway.log 2>&1 </dev/null &
echo $! >gateway-active.pid
bash pool.sh
if [[ $DUAL == 1 ]]; then
    for node in A B; do
        bash serve.sh "$node" >"engine$node.log" 2>&1 &
        echo $! >"engine$node.pid"
        sleep 4
        docker inspect "glm54-day0-$node" --format '{{json .Config.Cmd}}' >"deployment$node.json"
    done
    cp deploymentA.json deployment.json
    wait -n
    exit 1
fi
bash serve.sh
