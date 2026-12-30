#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
model_dir=${MODEL_DIR:-/data/b300/models/GLM-5.4}
image=${IMAGE:-docker.1ms.run/vllm/vllm-openai:glm54}
test -s "$model_dir/model.safetensors.index.json"
test -s "$model_dir/tokenizer.json"
case "${1:-single}" in
    single) devices=all; suffix=''; port=19181; tp=8; seqs=384; batch=16384; utilization=0.93 ;;
    A) devices='"device=0,1,2,3"'; suffix=-A; port=19181; tp=4; seqs=192; batch=8192; utilization=0.953 ;;
    B) devices='"device=4,5,6,7"'; suffix=-B; port=19182; tp=4; seqs=192; batch=8192; utilization=0.953 ;;
    *) exit 2 ;;
esac
mkdir -p "cache$suffix" "flash-cache$suffix"
args=()
if [[ ${MTP:-0} != 0 ]]; then
    args+=(--speculative-config "{\"method\":\"mtp\",\"num_speculative_tokens\":$MTP}")
fi
kv_path=${KV_CONFIG_PATH:-kv.json}
if [[ -s $kv_path ]]; then
    args+=(--kv-transfer-config "$(cat "$kv_path")")
elif [[ -n ${KV_CONFIG_PATH:-} ]]; then
    printf 'Missing KV configuration file: %s\n' "$kv_path" >&2
    exit 2
fi
mounts=()
if [[ -n ${KV75724_DIR:-} ]]; then
    patch_dir=$(realpath "$KV75724_DIR")
    (cd "$patch_dir" && sha256sum -c ../sha256.after)
    docker run --rm --network none --entrypoint sh -v "$patch_dir/../sha256.before:/baseline:ro" \
        "$image" -ec 'cd /usr/local/lib/python3.14/dist-packages/vllm && sha256sum -c /baseline'
    for f in kv_cache_coordinator.py kv_cache_manager.py single_type_kv_cache_manager.py sched/scheduler.py; do
        mounts+=(-v "$patch_dir/v1/core/$f:/usr/local/lib/python3.14/dist-packages/vllm/v1/core/$f:ro")
    done
fi
docker run "${mounts[@]}" --name "glm54-day0$suffix" --gpus "$devices" --network host --ipc host \
    --ulimit memlock=-1 -v "$PWD/flash-cache$suffix:/root/.cache/flashinfer" -v "$model_dir:/model:ro" -v "$PWD:/task" -v "$PWD/cache$suffix:/task/cache" \
    -e OMP_NUM_THREADS="${OMP_NUM_THREADS:-4}" -e VLLM_SERVER_DEV_MODE="${CACHE_ADMIN:-1}" -e VLLM_USE_RUST_FRONTEND=1 -e VLLM_ENGINE_READY_TIMEOUT_S=3600 -e VLLM_CACHE_ROOT=/task/cache \
    -e MOONCAKE_CONFIG_PATH=/task/mooncake.json \
    --entrypoint vllm "$image" serve /model --served-model-name GLM-5.4 \
    --host 127.0.0.1 --port "$port" --tensor-parallel-size "$tp" \
    --attention-backend FLASHINFER_MLA_SPARSE --kv-cache-dtype nvfp4_ds_mla \
    --kernel-config '{"sparse_indexer_topk_backend":"flashinfer_gvr2"}' \
    --chat-template /task/glm.jinja --tool-call-parser glm47 --enable-auto-tool-choice --reasoning-parser glm47 \
    --enable-prompt-tokens-details --enable-prefix-caching --max-model-len "${MAX_CONTEXT:-1048576}" --max-num-seqs "$seqs" \
    --gpu-memory-utilization "$utilization" --max-num-batched-tokens "$batch" "${args[@]}"
