#!/usr/bin/env python3
"""Check that closing real Messages SSE frees the selected vLLM worker."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from time import monotonic, sleep
from urllib.request import build_opener, ProxyHandler, Request
from uuid import uuid4

from api_probe import MODEL


def work_metrics(opener, port):
    names = ("vllm:num_requests_running", "vllm:num_requests_waiting")
    with opener.open(f"http://127.0.0.1:{port}/metrics", timeout=4) as response:
        values = dict.fromkeys(names, 0.0)
        for line in response:
            sample = line.decode()
            for name in names:
                if sample.startswith((name + "{", name + " ")):
                    values[name] += float(sample.split()[-1])
    return {"running": values[names[0]], "waiting": values[names[1]]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--metrics-port", type=int, required=True)
    args = parser.parse_args()
    client = build_opener(ProxyHandler({}))
    request_id = f"day0-cancel-{uuid4().hex}"
    headers = {"Content-Type": "application/json", "Anthropic-Version": "2023-06-01",
               "x-request-id": request_id, "x-dynamo-worker-instance-id": args.worker_id}
    body = {"model": MODEL, "max_tokens": 16384, "temperature": 0, "stream": True,
            "thinking": {"type": "disabled"}, "messages": [
                {"role": "user", "content": "List all integers from 1 through 99999, one per line, with no omissions."}
            ]}
    request = Request("http://127.0.0.1:19185/v1/messages", json.dumps(body).encode(), headers=headers)
    initial = work_metrics(client, args.metrics_port)
    result = {"request_id": request_id, "worker": args.worker_id, "initial": initial}
    deltas = 0
    with client.open(request, timeout=60) as response:
        for line in response:
            if not line.startswith(b"data: "):
                continue
            frame = json.loads(line[6:])
            if frame["type"] == "content_block_delta" and frame["delta"].get("text"):
                deltas += 1
            if deltas >= 4:
                running = work_metrics(client, args.metrics_port)
                if running["running"] > initial["running"]:
                    result["active_before_close"] = running
                    break
            if frame["type"] == "message_stop":
                result["terminal_before_close"] = True
                break
        result["client_closed_at"] = datetime.now(timezone.utc).isoformat()

    since_close = monotonic()
    observations = []
    while monotonic() - since_close <= 30:
        current = work_metrics(client, args.metrics_port)
        observations.append({"seconds_after_close": monotonic() - since_close, **current})
        if current == initial:
            break
        sleep(0.5)
    result.update({"content_deltas_before_close": deltas, "observations": observations,
                   "passed": "active_before_close" in result and observations[-1]["running"] == initial["running"]
                   and observations[-1]["waiting"] == initial["waiting"]})
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
    return int(not result["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
