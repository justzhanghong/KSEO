#!/usr/bin/env python3
"""Check status codes on the real admission server and native model path."""

import argparse
import json
from pathlib import Path
from time import monotonic

import httpx

from test_policy import IMAGE_LIMIT, LIMIT, MESSAGES, block, payload, png


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:19185")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--include-generation", action="store_true")
    args = parser.parse_args()
    evidence = {}
    fixture = block(png(560, 560))

    with httpx.Client(base_url=args.base, timeout=httpx.Timeout(1200, connect=5), trust_env=False) as client:
        def capture(name, path, body, status, contains=None):
            raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
            started = monotonic()
            response = client.post(path, content=raw, headers={
                "Content-Type": "application/json", "Anthropic-Version": "2023-06-01",
            })
            data = response.json()
            passed = response.status_code == status and (
                not contains or contains in data.get("error", {}).get("message", "")
            )
            evidence[name] = {"status": response.status_code, "elapsed_seconds": monotonic() - started,
                              "request_bytes": len(raw), "response": data, "passed": passed}
            args.out.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n")
            return data, passed

        capture("601-messages", MESSAGES, payload([fixture] * 601), 400, "maximum is 600")
        capture("601-count-tokens", MESSAGES + "/count_tokens", payload([fixture] * 601), 400, "maximum is 600")
        capture("dimension-15-4097", MESSAGES, payload([block(png(4097, 1))] + [fixture] * 14), 400, "4096px")
        raw = json.dumps(payload([])).encode()
        capture("body-limit-plus-one", MESSAGES, raw + b" " * (LIMIT + 1 - len(raw)), 413, "50331648 bytes")
        external = "https://image.example/"
        long_url = {"type": "image", "source": {
            "type": "url", "url": external + "a" * (8193 - len(external)),
        }}
        capture("url-8193", MESSAGES, payload([long_url]), 400, "8192 characters")
        capture("inline-image-limit-plus-one", MESSAGES, payload([block(png(1, 1, IMAGE_LIMIT + 1))]),
                400, "33554432 bytes")
        if args.include_generation:
            one, counted = capture("1-count-tokens", MESSAGES + "/count_tokens", payload([fixture]), 200)
            data, passed = capture("600-count-tokens", MESSAGES + "/count_tokens", payload([fixture] * 600), 200)
            evidence["600-count-tokens"]["passed"] = passed and counted and (
                data.get("input_tokens", 0) > 100 * one.get("input_tokens", 0) > 0
            )
            source = fixture["source"]
            body = {"model": "deepseek-ai/DeepSeek-V4.1-Flash-1214", "max_tokens": 128, "temperature": 0,
                    "thinking": {"type": "disabled"},
                    "messages": [{"role": "user", "content": [
                        {"type": "image", "source": source}, {"type": "text", "text": "Name the color of the image."},
                    ]}]}
            data, passed = capture("true-image-generation", MESSAGES, body, 200)
            evidence["true-image-generation"]["passed"] = passed and any(
                row.get("text") for row in data.get("content", []) if row["type"] == "text"
            )
            body["messages"][0]["content"][0]["source"] = block(png(32, 32, IMAGE_LIMIT))["source"]
            data, passed = capture("32MiB-image", MESSAGES, body, 200)
            evidence["32MiB-image"]["passed"] = passed and any(
                row.get("text") for row in data.get("content", []) if row["type"] == "text"
            )
            large_source = block(png(32, 32, 2 * 1024 * 1024))["source"]
            body["messages"][0]["content"][0:1] = [
                {"type": "image", "source": large_source} for _ in range(10)
            ]
            raw = json.dumps(body, separators=(",", ":")).encode()
            assert 24 * 1024 ** 2 < len(raw) < LIMIT
            data, passed = capture("48MiB-image-request", MESSAGES, raw + b" " * (LIMIT - len(raw)), 200)
            evidence["48MiB-image-request"]["passed"] = passed and any(
                row.get("text") for row in data.get("content", []) if row["type"] == "text"
            )
    args.out.write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps({name: row["passed"] for name, row in evidence.items()}, sort_keys=True))
    return int(not all(row["passed"] for row in evidence.values()))


if __name__ == "__main__":
    raise SystemExit(main())
