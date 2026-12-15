#!/usr/bin/env bash
set -euo pipefail

base=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
engine=${ENGINE_IMAGE:-nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.7.1}
frontend=${FRONTEND_IMAGE:-nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.8.0-qwen4-35B-dev.1}
engine_id=$(docker image inspect --format '{{.Id}}' "$engine")
frontend_id=$(docker image inspect --format '{{.Id}}' "$frontend")
test "$engine_id" = "${ENGINE_IMAGE_ID:-sha256:8306073109f81ffae91ef287f8e6718be613114d1fd0dcd3018bf2b71c7dfb6f}"
test "$frontend_id" = "${FRONTEND_IMAGE_ID:-sha256:d9c13bcdb84bfb6a0bed7849b749e97cd6edefa666686fa7b2a075aaa1035d06}"

exec 9>"$base/deployment/bootstrap.lock"
flock -n 9
if test -f "$base/deployment/current-candidate"; then
    printf '当前任务目录已有候选，使用新的任务目录启动，或按发布步骤平滑更新。\n' >&2
    exit 64
fi
test "$#" = 0
model_dir=${KSEO_MODEL_DIR:?须指定模型绝对路径}
rdma_host=${KSEO_RDMA_HOST:?须指定本机 RDMA IPv4}
rdma_a=${KSEO_RDMA_HCA_A:?须指定 Worker A 的 RDMA 设备}
rdma_b=${KSEO_RDMA_HCA_B:?须指定 Worker B 的 RDMA 设备}
test "$(nvidia-smi --query-compute-apps=pid --format=csv,noheader | sed '/^$/d' | wc -l)" = 0
test "$(nvidia-smi -L | wc -l)" = 8
test "$(awk '/MemAvailable/ {print $2}' /proc/meminfo)" -ge "$((2560 * 1024 * 1024))"
test -z "$(ss -H -lnt 'sport = :19181 or sport = :19182 or sport = :19183 or sport = :19184 or sport = :22379 or sport = :24222 or sport = :50051 or sport = :20080 or sport = :20081 or sport = :51001 or sport = :51002')"
run=$(python3 "$base/deployment/prepare.py" "$base" --model-manifest "$base/prepare/model-files.json" \
    --engine-image "$engine" --engine-id "$engine_id" --frontend-image "$frontend" --frontend-id "$frontend_id" \
    --model-dir "$model_dir" --rdma-host "$rdma_host" --rdma-hcas "$rdma_a" "$rdma_b")
docker compose --project-directory "$run" -f "$run/compose.json" config --quiet
printf '%s\n' "$run" > "$base/deployment/current-candidate"
nohup bash -c '
    set -e
    date -Is
    docker compose --project-directory "$1" -f "$1/compose.json" up -d etcd nats master provider frontend worker-a worker-b
    date -Is
    docker compose --project-directory "$1" -f "$1/compose.json" ps -a
' bash "$run" </dev/null >"$run/bootstrap.log" 2>&1 9>&- &
printf 'run=%s pid=%s engine=%s frontend=%s\n' "$run" "$!" "$engine_id" "$frontend_id"
