#!/usr/bin/env bash
set -euo pipefail

directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
mode=${1:?须指定 staging 或 gateway}
case "$mode" in
    staging) port=19185; name=dsv41-1214-image-admission-staging; restart=no ;;
    gateway) port=19180; name=dsv41-1214-image-admission-gateway; restart=unless-stopped ;;
    *) exit 64 ;;
esac

image=nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.7.1
test "$(docker image inspect --format '{{.Id}}' "$image")" = sha256:8306073109f81ffae91ef287f8e6718be613114d1fd0dcd3018bf2b71c7dfb6f
test -z "$(ss -H -lnt "sport = :$port")"
docker run --detach --name "$name" --network host --restart "$restart" --init \
    --cpuset-cpus 16-23 --user 65534:65534 --read-only \
    -v "$directory:/admission:ro" --workdir /admission --entrypoint python3 \
    -e PYTHONDONTWRITEBYTECODE=1 \
    --log-driver local --log-opt max-size=10m --log-opt max-file=3 \
    "$image" -m uvicorn admission:create_app --factory --host 127.0.0.1 --port "$port" \
    --workers 1 --no-access-log
for retry in {1..30}; do
    status=$(curl -sS --max-time 2 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/health") || status=000
    if test "$status" = 200; then
        printf '%s %s\n' "$name" "$port"
        exit 0
    fi
    sleep 1
done
docker logs --tail 30 "$name"
exit 1
