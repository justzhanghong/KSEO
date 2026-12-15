#!/usr/bin/env bash
set -euo pipefail

base=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
run=${1:?需要指定当前候选目录}
mode=${2:-preflight}
test "$run" = "$(cat "$base/deployment/current-candidate")"
case "$run" in "$base/runs/"*) ;; *) exit 64 ;; esac
test "$(cat "$run/api-baseline/api-exit")" = 0
python3 - "$run" <<'PY'
import json,sys
from pathlib import Path
run=Path(sys.argv[1])
manifest=json.loads((run/"manifest.json").read_text())
ready=json.loads((run/"pool/state/provider.ready.json").read_text())
assert manifest["shared_pool_gib"] == 2048 and manifest["shared_pool_transport"] == "rdma"
assert ready["bytes"] == 2 * 1024**4 and ready["protocol"] == "rdma"
PY

exec 9>"$run/load.lock"
flock -n 9
out="$run/perf-${mode}-$(date +%Y%m%d%H%M%S)"
mkdir "$out"
printf '%s\n' "$out" > "$run/perf-${mode}-current"
cp -- "$run/manifest.json" "$out/manifest.json"
cp -- "$base/validation/performance-contract.json" "$out/contract.json"
image=nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.7.1

monitor() {
    while true; do
        {
            date -Is
            nvidia-smi --query-gpu=index,memory.used,utilization.gpu,power.draw,temperature.gpu --format=csv,noheader,nounits
            awk '/^(MemAvailable|SwapFree):/' /proc/meminfo
        } >> "$out/resources.log"
        sleep 15
    done
}
monitor 9>&- &
resource_pid=$!
trap 'kill -TERM "$resource_pid" 2>/dev/null || true' EXIT

adapter() {
    docker run --rm --network host --user 0:0 --cpuset-cpus 32-63 --entrypoint python3 \
        -v "$base/validation:/validation:ro" -v "$out:/evidence" \
        -v "${KSEO_MODEL_DIR:?须指定模型绝对路径}:/model:ro" \
        "$image" /validation/performance.py --contract /evidence/contract.json "$@"
}
if test "$mode" = preflight; then
    adapter --concurrency 104 --out /evidence/check --preflight-only
    date -Is > "$out/complete"
    exit
fi
test "$mode" = formal
test -f "$(cat "$run/perf-preflight-current")/complete"

result=0
for concurrency in 104 140; do
    date -Is > "$out/c${concurrency}.started"
    adapter --concurrency "$concurrency" --out "/evidence/c${concurrency}" \
        > "$out/c${concurrency}.log" 2>&1 && code=0 || code=$?
    printf '%s\n' "$code" > "$out/c${concurrency}.exit"
    date -Is > "$out/c${concurrency}.finished"
    if test "$code" != 0; then result=1; fi
done
printf '%s\n' "$result" > "$out/exit"
exit "$result"
