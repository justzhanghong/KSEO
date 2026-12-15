#!/usr/bin/env bash
set -euo pipefail

base=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
run=${1:?需指定候选目录}
test "$run" = "$(cat "$base/deployment/current-candidate")"
case "$run" in "$base/runs/"*) ;; *) exit 64 ;; esac
test "$(cat "$run/api-baseline/api-exit")" = 0
exec 9>"$run/load.lock"
flock -n 9
out="$run/replay-$(date +%Y%m%d%H%M%S)"
mkdir "$out"
printf '%s\n' "$out" > "$run/replay-current"
cp -- "$run/manifest.json" "$out/manifest.json"
source=$(realpath -- "${2:?需指定匿名源画像 .jsonl.gz}")
digest=${3:?需指定源画像 SHA-256}
[[ "$digest" =~ ^[0-9a-f]{64}$ ]]
printf '%s  %s\n' "$digest" "$source" | sha256sum -c -

compose() { docker compose --project-directory "$run" -f "$run/compose.json" "$@"; }
inspect() {
    compose ps -q --all | xargs -r docker inspect --format '{{.Name}} {{.Id}} {{.State.Status}} {{.State.OOMKilled}} {{.RestartCount}}'
}
observe() {
    while true; do
        {
            date -Is
            nvidia-smi --query-gpu=index,memory.used,utilization.gpu,power.draw,temperature.gpu --format=csv,noheader,nounits
            awk '/^(MemAvailable|SwapFree|AnonPages|Unevictable):/' /proc/meminfo
            inspect
        } >> "$out/resources.log"
        sleep 30
    done
}
observe 9>&- &
resource_pid=$!
trap 'kill -TERM "$resource_pid" 2>/dev/null || true' EXIT
date -Is > "$out/started"
inspect > "$out/containers-before"
image=nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.7.1
docker run --rm --network host --user 0:0 --cpuset-cpus 32-63 --entrypoint python3 \
    -v "$base/validation:/validation:ro" -v "$out:/evidence" \
    -v "${KSEO_MODEL_DIR:?须指定模型绝对路径}:/model:ro" \
    -v "$source:/source-profile.jsonl.gz:ro" \
    "$image" /validation/replay.py --source /source-profile.jsonl.gz \
    --candidate-manifest /evidence/manifest.json --source-sha256 "$digest" \
    --base http://127.0.0.1:19185 --out /evidence/run \
    > "$out/adapter.log" 2>&1 && status=0 || status=$?
date -Is > "$out/finished"
inspect > "$out/containers-after"
printf '%s\n' "$status" > "$out/adapter-exit"
compose logs --no-color --since "$(cat "$out/started")" frontend worker-a worker-b master provider > "$out/model-window.log"
test "$status" = 0
python3 "$base/validation/audit_raw.py" replay "$out/run" --source "$source" > "$out/audit.log"
