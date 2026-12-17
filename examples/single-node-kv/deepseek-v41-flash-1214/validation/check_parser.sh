#!/usr/bin/env bash
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
root=$(dirname -- "$source_dir")
candidate=${1:?需提供冻结的 Frontend 镜像}
parser_case=${2:-smoke}
frontend_core=${3:-}
model=${KSEO_MODEL_DIR:?须指定模型绝对路径}
id="dsv41-parser-$(date +%s)-$$"
output="$root/validation-evidence/$id"
mkdir -p "$output"
docker network create --label kseo.task=dsv41_1214_b300_v1 "$id"
cleanup() {
    for role in worker frontend etcd nats; do
        if docker container inspect "$id-$role" >/dev/null 2>&1; then
            docker logs "$id-$role" >"$output/$role.log" 2>&1
            docker rm -f "$id-$role" >/dev/null || true
        fi
    done
    docker network rm "$id" >/dev/null || true
}
trap cleanup EXIT

docker run -d --name "$id-etcd" --network "$id" --network-alias etcd \
    -e ALLOW_NONE_AUTHENTICATION=yes -e ETCD_ADVERTISE_CLIENT_URLS=http://etcd:2379 \
    -e ETCD_LISTEN_CLIENT_URLS=http://0.0.0.0:2379 bitnamilegacy/etcd:3.6.1
docker run -d --name "$id-nats" --network "$id" --network-alias nats nats:2.11.4 -js
for attempt in {1..25}; do
    if docker exec "$id-etcd" etcdctl endpoint health >/dev/null 2>&1; then
        break
    fi
    if test "$attempt" = 25; then exit 1; fi
    sleep 1
done
common=(
    --network "$id" --user "$(id -u):$(id -g)" --entrypoint python3
    -e "DYN_NAMESPACE=$id" -e ETCD_ENDPOINTS=http://etcd:2379
    -e "DYN_REQUEST_PLANE=tcp" -e "DYN_EVENT_PLANE=nats" -e NATS_SERVER=nats://nats:4222
    -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 -e NVIDIA_VISIBLE_DEVICES=none
    -v "$model:/model:ro" -v "$source_dir:/validation:ro" -v "$output:/evidence"
)
frontend_mount=()
if [[ -n "$frontend_core" ]]; then
    test -s "$frontend_core"
    library=$(docker run --rm --network none --entrypoint python3 "$candidate" \
        -c 'import dynamo._core; print(dynamo._core.__file__)' | tail -n1)
    [[ "$library" == /*/_core.abi3.so ]]
    frontend_mount=(-v "$frontend_core:$library:ro")
fi
docker run -d --name "$id-frontend" --network-alias frontend --cpuset-cpus 16-19 "${common[@]}" "${frontend_mount[@]}" "$candidate" \
    -m dynamo.frontend --http-port 8991 --router-mode round-robin --enable-anthropic-api --dyn-chat-processor dynamo
docker run -d --name "$id-worker" --cpuset-cpus 20-23 "${common[@]}" "$candidate" /validation/parser_fixture.py
docker run --rm "${common[@]}" "$candidate" -c '
from time import sleep
from urllib.request import urlopen
import json
for i in range(60):
    try:
        models = json.load(urlopen("http://frontend:8991/v1/models",timeout=3))["data"]
        if models:
            print([m["id"] for m in models])
            break
    except OSError:
        pass
    sleep(1)
else:
    raise RuntimeError("parser fixture did not register its model")
'
if [[ "$parser_case" == tool-output || "$parser_case" == tool-output-baseline ]]; then
    args=(--base http://frontend:8991 --out /evidence/tool-output.json
          --fixture /evidence/tool-output-worker.jsonl)
    if [[ "$parser_case" == tool-output-baseline ]]; then args+=(--baseline); fi
    docker run --rm "${common[@]}" "$candidate" /validation/tool_output_check.py "${args[@]}"
elif [[ "$parser_case" == effort || "$parser_case" == effort-baseline ]]; then
    args=(--base http://frontend:8991 --evidence /evidence)
    if [[ "$parser_case" == effort-baseline ]]; then args+=(--baseline); fi
    docker run --rm "${common[@]}" "$candidate" /validation/effort_check.py "${args[@]}"
elif [[ "$parser_case" == dsml || "$parser_case" == dsml-baseline || "$parser_case" == dsml-controls ]]; then
    args=(--base http://frontend:8991 --out /evidence/dsml.json)
    if [[ "$parser_case" == dsml-baseline ]]; then args+=(--baseline); fi
    if [[ "$parser_case" == dsml-controls ]]; then args+=(--controls-only); fi
    docker run --rm --cpuset-cpus 16-23 "${common[@]}" "$candidate" /validation/dsml_check.py "${args[@]}"
else
    args=(--base http://frontend:8991 --out /evidence/probe)
    if test "$parser_case" = full; then args+=(--full); fi
    docker run --rm "${common[@]}" "$candidate" /validation/parser_check.py "${args[@]}"
fi
printf 'evidence=%s\n' "$output"
