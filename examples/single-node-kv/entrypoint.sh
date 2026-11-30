#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/logs /run/state /run/cache /run/tmp
exec > /run/logs/process.log 2>&1
export HOME=/run/cache/home
export XDG_CACHE_HOME=/run/cache/xdg
export HF_HOME=/run/cache/hf
export HF_HUB_CACHE=/run/cache/hf/hub
export HF_DATASETS_CACHE=/run/cache/hf/datasets
export TMPDIR=/run/tmp
export TRITON_CACHE_DIR=/run/cache/triton
export TORCHINDUCTOR_CACHE_DIR=/run/cache/torchinductor
export CUDA_CACHE_PATH=/run/cache/cuda
export PYTHONDONTWRITEBYTECODE=1
mkdir -p "$HOME" "$XDG_CACHE_HOME" "$HF_HUB_CACHE" "$HF_DATASETS_CACHE" "$TRITON_CACHE_DIR" "$TORCHINDUCTOR_CACHE_DIR" "$CUDA_CACHE_PATH"
cd /run
exec "$@"
