"""Read production and experiment metrics without logging request payloads."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path

from runtime import ADDR, MODEL, PROD, ROLES
import re
import shlex
import time

MEASURE = re.compile(r"^([^\s{]+)(?:\{([^}]*)\})?\s+([\d.eE+-]+)(?:\s|$)")
SUFFIX = re.compile(r'^segment_total_capacity_bytes\{segment="([0-9.]+):[0-9]+"\}')
WORKERS = {node: (ADDR[node], 29181 if role == "prefill" else 29182)
           for node, role in ROLES.items()}
NODES_BY_IP = {address: str(node) for node, address in ADDR.items()}


def command(run, node, body, timeout=25):
    for delay in (2, 5, 0):
        result = run(node, "set -euo pipefail\n" + body, timeout)
        before_login = (result["returncode"] == 255 and not result["stdout"]
                        and "Connection timed out during banner exchange" in result["stderr"])
        if not before_login or not delay:
            break
        time.sleep(delay)
    if result["returncode"]:
        raise RuntimeError(f"node {node} returned {result['returncode']}: {result['stderr'][-500:]}")
    return result["stdout"]


def metrics(run, node, address, port):
    url = shlex.quote(f"http://{address}:{port}/metrics")
    return command(run, node, f"curl --noproxy '*' -fsS --max-time 9 {url}", 16)


def select(text, key, *required, optional=False):
    measures = []
    for line in text.splitlines():
        match = MEASURE.match(line)
        if match and match[1] == key and all(token in (match[2] or "") for token in required):
            measures.append(float(match[3]))
    if not measures and not optional:
        raise RuntimeError(f"Missing Prometheus series for {key}")
    return sum(measures)


def worker(body, namespace):
    generate = 'dynamo_endpoint="generate"'
    wanted_namespace = 'dynamo_namespace="' + namespace.replace("-", "_") + '"'
    return dict(
        inflight=select(body, "dynamo_component_inflight_requests", generate, wanted_namespace),
        generate_total=select(body, "dynamo_component_requests_total", generate, wanted_namespace, optional=True),
        running=select(body, "vllm:num_requests_running", generate),
        waiting=select(body, "vllm:num_requests_waiting", generate),
        nixl_failures=select(body, "vllm:nixl_num_failed_transfers_total", generate, optional=True)
            + select(body, "vllm:nixl_num_failed_notifications_total", generate, optional=True),
        nixl_bytes=select(body, "vllm:nixl_bytes_transferred_sum", generate, optional=True),
        cache_query_tokens=select(body, "vllm:prefix_cache_queries_total", generate, optional=True),
        cache_hit_tokens=select(body, "vllm:prefix_cache_hits_total", generate, optional=True),
        external_cache_query_tokens=select(body, "vllm:external_prefix_cache_queries_total", generate, optional=True),
        external_cache_hit_tokens=select(body, "vllm:external_prefix_cache_hits_total", generate, optional=True),
        prompt_tokens=select(body, "vllm:prompt_tokens_total", generate, optional=True),
        cached_prompt_tokens=select(body, "vllm:prompt_tokens_cached_total", generate, optional=True),
        tpot_sum=select(body, "vllm:request_time_per_output_token_seconds_sum", generate, optional=True),
        tpot_count=select(body, "vllm:request_time_per_output_token_seconds_count", generate, optional=True),
    )


def frontend(body):
    match_model = f'model="{MODEL}"'
    errors = ('error_type="internal"', 'error_type="internal_server_error"')
    buckets = {}
    for line in body.splitlines():
        sample = MEASURE.match(line)
        if sample and sample[1] == "dynamo_frontend_time_to_first_token_seconds_bucket" and match_model in (sample[2] or ""):
            limit = re.search(r'\ble="([^"]+)"', sample[2])
            if limit:
                buckets[limit[1]] = float(sample[3])
    return dict(ttft_buckets=buckets,
        inflight=select(body, "dynamo_frontend_inflight_requests", match_model),
        success=select(body, "dynamo_frontend_requests_total", match_model, 'status="success"', optional=True),
        internal=sum(select(body, "dynamo_frontend_requests_total", match_model, label, optional=True) for label in errors),
        ttft_sum=select(body, "dynamo_frontend_time_to_first_token_seconds_sum", match_model, optional=True),
        ttft_count=select(body, "dynamo_frontend_time_to_first_token_seconds_count", match_model, optional=True),
    )


def production(run, nodes):
    def get(n):
        if n == "front":
            return frontend(metrics(run, 3, "127.0.0.1", 29680))
        address, port = WORKERS[n]
        return worker(metrics(run, n, address, port), PROD)
    targets = ["front", *nodes]
    with ThreadPoolExecutor(len(targets)) as pool:
        output = dict(zip(targets, pool.map(get, targets), strict=True))
    return {"at": datetime.now(timezone.utc).isoformat(), **output}


def segment_inventory(body):
    segments = {}
    for line in body.splitlines():
        if match := SUFFIX.match(line):
            node = NODES_BY_IP.get(match[1], match[1])
            segments[node] = segments.get(node, 0) + 1
    if not segments:
        raise RuntimeError("Mooncake did not expose any registered segments")
    return segments


def append_log(path: Path, row):
    with path.open("a") as log:
        log.write(json.dumps(row, ensure_ascii=False) + "\n")
        log.flush()
