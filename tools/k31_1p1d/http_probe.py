#!/usr/bin/env python3
"""Run tiny service probes on the correct host without archiving request content."""
import argparse
import json
import time
from urllib.request import build_opener, ProxyHandler, Request

from runtime import INGRESS, LAB, MODEL, ROOT

HTTP = build_opener(ProxyHandler({}))
MESSAGES = "/v1/messages"
CHAT = "/v1/chat/completions"


def request(base, route, body=None, headers=None, timeout=70):
    return HTTP.open(Request(base + route, None if body is None else json.dumps(body).encode(), {
        "Content-Type": "application/json", "anthropic-version": "2023-06-01", **(headers or {}),
    }), timeout=timeout)


def body(prompt, max_tokens=24, **options):
    return dict(model=MODEL, max_tokens=max_tokens,
                messages=[{"role": "user", "content": prompt}], **options)


def attribution(value):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key in ("prefill_worker_id", "decode_worker_id") and type(item) is int:
                result[key] = item
            else:
                result.update(attribution(item))
        return result
    if isinstance(value, list):
        result = {}
        for item in value:
            result.update(attribution(item))
        return result
    return {}


def routes(ids):
    headers = dict(zip(("x-dynamo-prefill-instance-id", "x-dynamo-worker-instance-id"), ids))
    payload = body("Reply with READY.", nvext={"extra_fields": ["worker_id"]})
    output = []
    for path in (MESSAGES, CHAT):
        with request(INGRESS, path, payload, headers) as reply:
            value = json.load(reply)
        output.append({"api": path, "response_roles": attribution(value), "usage": value.get("usage")})
    return output


def stream(kind):
    if kind == "lab":
        base, route = LAB, CHAT
        payload = body("Synthetic validation. " + "The reference is a sunflower. " * 500 +
                       "Reply in one word.", 48, stream=True, stream_options={"include_usage": True})
    elif kind == "span":
        base, route = INGRESS, MESSAGES
        payload = body("List the integers from 1 to 800, one per line. Start immediately.", 850, stream=True,
                       thinking={"type": "adaptive"}, output_config={"effort": "low"})
    else:
        base, route = INGRESS, MESSAGES
        payload = body("Reply briefly with READY.", stream=True)
    result = dict(first_event_at=None, message_stop_at=None, final_usage={}, errors=[])
    with request(base, route, payload, timeout=100) as response:
        result["status"] = response.status
        for raw in response:
            if not raw.startswith(b"data: "):
                continue
            if raw.strip() == b"data: [DONE]":
                result["message_stop_at"] = time.time()
                break
            event = json.loads(raw[6:])
            if event.get("type") == "error" or event.get("error"):
                result["errors"].append("sse_error")
                break
            if event.get("type") == "content_block_delta" and result["first_event_at"] is None:
                result["first_event_at"] = time.time()
                if kind == "span":
                    with (ROOT / "span-first-event").open("x") as mark:
                        mark.write(str(result["first_event_at"]))
            result["final_usage"].update(event.get("message", {}).get("usage") or {})
            result["final_usage"].update(event.get("usage") or {})
            if event.get("type") == "message_stop":
                result["message_stop_at"] = time.time()
                break
    tokens = result["final_usage"]
    if result["errors"] or not result["message_stop_at"] or not (
        tokens.get("output_tokens") if route == MESSAGES else tokens.get("completion_tokens")
    ):
        raise RuntimeError("SSE 缺少正常终止帧或最终 usage")
    if kind == "lab" and tokens.get("prompt_tokens", 0) < 1000:
        raise RuntimeError("实验 SSE 未覆盖预期的长输入")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("routes", "span", "live", "lab", "lab-models", "prod-models"))
    parser.add_argument("worker_ids", nargs="*")
    args = parser.parse_args()
    if args.action == "routes":
        output = routes(args.worker_ids)
    elif args.action.endswith("-models"):
        with request(LAB if args.action == "lab-models" else INGRESS, "/v1/models") as reply:
            output = [row["id"] for row in json.load(reply)["data"]]
    else:
        output = stream(args.action)
    print(json.dumps(output))


if __name__ == "__main__":
    main()
