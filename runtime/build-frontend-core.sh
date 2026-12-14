#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 ]]; then
    echo "用法: $0 <纯净Dynamo源码目录> <构建环境目录> <新输出目录>" >&2
    exit 2
fi

recipe=$(cd "$(dirname "$0")" && pwd)
upstream=$(realpath "$1")
build=$(realpath "$2")
output=$(realpath -m "$3")
role_file=lib/llm/src/preprocessor/structural_tag.rs
mkdir -- "$output"
scope_sha=$(sha256sum "$upstream/$role_file" | cut -d ' ' -f1)
original=$(awk '$2 == "structural_tag.rs.upstream" {print $1}' "$recipe/structural-tag.sha256")
scope_auto=$(awk '$2 == "structural_tag.rs.scope-auto" {print $1}' "$recipe/structural-tag.sha256")
if [[ "$scope_sha" != "$original" && "$scope_sha" != "$scope_auto" ]]; then
    echo "Unrecognized structural-tag source checksum" >&2
    exit 1
fi
cp -a -- "$upstream" "$output/source"
if [[ "$scope_sha" == "$original" ]]; then
    python3 "$recipe/patch_scope_auto.py" "$output/source"
fi
cp -- "$output/source/$role_file" "$output/structural_tag.rs.scope-auto"
awk '$2 == "structural_tag.rs.scope-auto"' "$recipe/structural-tag.sha256" | (cd "$output" && sha256sum -c -)
python3 "$recipe/prepare-parser-recovery.py" "$output/source" "$build/cargo"

export CARGO_HOME="$build/cargo" RUSTUP_HOME="$build/rustup" CARGO_TARGET_DIR="$build/target"
export PATH="$build/build-venv/bin:$CARGO_HOME/bin:$PATH"
export CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-12} CARGO_NET_OFFLINE=true
export LIBCLANG_PATH=${LIBCLANG_PATH:-"$build/build-venv/lib/python3.12/site-packages/clang/native"}
export BINDGEN_EXTRA_CLANG_ARGS=${BINDGEN_EXTRA_CLANG_ARGS:-"-isystem $(gcc -print-file-name=include)"}
export SWAGGER_UI_DOWNLOAD_URL=${SWAGGER_UI_DOWNLOAD_URL:-"file://$build/swagger-ui-v5.33.1.zip"}

mkdir "$output/wheel"
(cd "$output/source/lib/bindings/python" && maturin build --locked --offline --release \
    --interpreter "$build/build-venv/bin/python" --out "$output/wheel")
python3 - "$output" <<'PY'
from pathlib import Path
import sys
from zipfile import ZipFile

output = Path(sys.argv[1])
wheel, = (output / 'wheel').glob('ai_dynamo_runtime-*.whl')
with ZipFile(wheel) as archive:
    (output / '_core.abi3.so').write_bytes(archive.read('dynamo/_core.abi3.so'))
PY
chmod 0444 "$output/_core.abi3.so"
(cd "$output" && sha256sum _core.abi3.so > core.sha256 && cat core.sha256)
