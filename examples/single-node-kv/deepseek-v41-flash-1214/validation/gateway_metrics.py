#!/usr/bin/env python3
"""通过真实入口核对 Frontend 及两个指定 worker 的 Prometheus 指标。"""

import argparse
from datetime import datetime
import json
import re
from urllib.request import ProxyHandler, build_opener


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--worker-a-hex", required=True)
    parser.add_argument("--worker-b-hex", required=True)
    args = parser.parse_args()
    expected = {"/metrics": None, "/metrics/nodeA": args.worker_a_hex, "/metrics/nodeB": args.worker_b_hex}
    workers = [args.worker_a_hex, args.worker_b_hex]
    if len(set(workers)) != 2 or any(not re.fullmatch(r"[0-9a-f]+", worker) for worker in workers):
        parser.error("须从 worker 原生系统口取得两个不同的十六进制 worker ID")

    opener = build_opener(ProxyHandler({}))
    routes = {}
    for path, worker_id in expected.items():
        with opener.open(args.base.rstrip("/") + path, timeout=10) as response:
            body = response.read().decode("utf-8")
            if worker_id is None:
                matches = "# HELP dynamo_" in body
            else:
                native_ids = set(re.findall(r'worker_id="([0-9a-f]+)"', body))
                matches = native_ids == {worker_id} and all(
                    re.search(rf"^vllm:num_requests_{state}(?:{{|\s)", body, re.MULTILINE)
                    for state in ("running", "waiting")
                )
            routes[path] = {"status": response.status, "worker_id_hex": worker_id, "matches": matches}
    passed = all(route["status"] == 200 and route["matches"] for route in routes.values())
    print(json.dumps({"observed_at": datetime.now().astimezone().isoformat(), "routes": routes,
                      "passed": passed}, indent=2))
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
