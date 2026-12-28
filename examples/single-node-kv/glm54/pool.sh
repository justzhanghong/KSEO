#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
image=${IMAGE:-docker.1ms.run/vllm/vllm-openai:glm54}
# All eight TP ranks each register 256 GiB. Local transfer buffers are separate.
cat > mooncake.json <<'JSON'
{
  "metadata_server":"http://127.0.0.1:18088/metadata",
  "master_server_address":"127.0.0.1:50051",
  "protocol":"tcp",
  "device_name":"",
  "global_segment_size":274877906944,
  "local_buffer_size":1073741824
}
JSON
cat > kv.json <<'JSON'
{"kv_connector":"MooncakeStoreConnector","kv_role":"kv_both","kv_load_failure_policy":"recompute"}
JSON
docker run -d --name glm54-mooncake --network host --ipc host --ulimit memlock=-1 \
    --entrypoint mooncake_master "$image" --rpc_address=127.0.0.1 --metrics_host=127.0.0.1 --http_metadata_server_host=127.0.0.1 --rpc_port=50051 --enable_http_metadata_server=true \
    --http_metadata_server_port=18088 --metrics_port=19003 --default_kv_lease_ttl=120000
for i in {1..30}; do
    if curl -fsS http://127.0.0.1:19003/metrics >pool-initial.txt 2>/dev/null; then
        exit 0
    fi
    sleep 1
done
docker logs --tail 10 glm54-mooncake
exit 1
