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
nohup env GLM_API_KEY="$(cat gateway.key)" bench/bin/python gateway.py >gateway.log 2>&1 </dev/null &
echo $! >gateway-active.pid
bash pool.sh
bash serve.sh
