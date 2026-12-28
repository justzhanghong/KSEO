#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
model_dir=${MODEL_DIR:-/data/b300/models/GLM-5.4}
image=${IMAGE:-docker.1ms.run/vllm/vllm-openai:glm54}
test -s "$model_dir/model.safetensors.index.json"
test -s "$model_dir/tokenizer.json"
mkdir -p cache
args=()
if [[ ${MTP:-0} != 0 ]]; then
    args+=(--speculative-config "{\"method\":\"mtp\",\"num_speculative_tokens\":$MTP}")
fi
if [[ -s kv.json ]]; then
    args+=(--kv-transfer-config "$(cat kv.json)")
fi
docker run --name glm54-day0 --gpus all --network host --ipc host \
    --ulimit memlock=-1 -v "$PWD/flash-cache:/root/.cache/flashinfer" -v "$model_dir:/model:ro" -v "$PWD:/task" \
    -e VLLM_USE_RUST_FRONTEND=1 -e VLLM_ENGINE_READY_TIMEOUT_S=3600 -e VLLM_CACHE_ROOT=/task/cache \
    -e MOONCAKE_CONFIG_PATH=/task/mooncake.json \
    --entrypoint vllm "$image" serve /model --served-model-name GLM-5.4 \
    --host 127.0.0.1 --port 19181 --tensor-parallel-size 8 \
    --attention-backend FLASHINFER_MLA_SPARSE --kv-cache-dtype nvfp4_ds_mla \
    --kernel-config '{"sparse_indexer_topk_backend":"flashinfer_gvr2"}' \
    --chat-template /task/glm.jinja --tool-call-parser glm47 --enable-auto-tool-choice --reasoning-parser glm47 \
    --enable-prompt-tokens-details --enable-prefix-caching --max-model-len 263168 --max-num-seqs 384 \
    --gpu-memory-utilization 0.93 --max-num-batched-tokens 16384 "${args[@]}"
