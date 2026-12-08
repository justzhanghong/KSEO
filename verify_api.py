#!/usr/bin/env python3
"""对指定 2P2D 入口做只读就绪检查和可选的小流量 API 验收。"""

import argparse
from base64 import b64encode
import json
import os
import struct
from urllib.request import ProxyHandler, Request, build_opener
import zlib


HTTP = build_opener(ProxyHandler({}))
MODEL = "moonshotai/Kimi-K3.1-Pro"


def png():
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", 32, 32, 8, 2, 0, 0, 0)
    pixels = (b"\0" + b"\x30\x80\xd0" * 32) * 32
    return b64encode(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels))
                     + chunk(b"IEND", b"")).decode()


def get(base, path, payload=None):
    headers = {"anthropic-version": "2023-06-01"}
    if key := os.environ.get("KSEO_API_KEY"):
        headers.update({"authorization": f"Bearer {key}", "x-api-key": key})
    body = None
    if payload is not None:
        headers["content-type"] = "application/json"
        body = json.dumps(payload).encode()
    with HTTP.open(Request(base + path, data=body, headers=headers), timeout=90) as response:
        return response.read(4 << 20)


def expect(condition, case):
    if not condition:
        raise RuntimeError(f"验收失败 {case}")
    print(f"OK {case}")


def verify(base, metrics_suffixes, inference):
    models = json.loads(get(base, "/v1/models"))
    expect(MODEL in {row["id"] for row in models["data"]}, "/v1/models")
    for path in ("/metrics", *(f"/metrics/{suffix}" for suffix in metrics_suffixes)):
        expect(b"# TYPE" in get(base, path), path)
    if not inference:
        return
    messages = [{"role": "user", "content": "Reply with OK only."}]
    base_message = {"model": MODEL, "max_tokens": 128, "messages": messages,
                    "output_config": {"effort": "low"}}
    answer = json.loads(get(base, "/v1/messages", base_message))
    expect(answer.get("usage", {}).get("output_tokens", 0) > 0, "Messages 文本和 usage")
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png()}}
    prompt = [{"role": "user", "content": [image, {"type": "text", "text": "Name the image color briefly."}]}]
    raw = get(base, "/v1/messages", {**base_message, "messages": prompt, "stream": True})
    events = [json.loads(line.removeprefix(b"data: ")) for line in raw.splitlines() if line.startswith(b"data: ")]
    types = {item.get("type") for item in events}
    expect("message_stop" in types and "error" not in types, "Messages 单帧图和 SSE 终帧")
    tools = [{"name": "record", "description": "Record a word.", "input_schema": {
        "type": "object", "properties": {"word": {"type": "string", "maxLength": 12}}, "required": ["word"]}}]
    request = {**base_message, "tools": tools, "tool_choice": {"type": "tool", "name": "record"},
               "messages": [{"role": "user", "content": "Call record with word ok."}]}
    answer = json.loads(get(base, "/v1/messages", request))
    expect(any(block.get("type") == "tool_use" and block.get("name") == "record"
               for block in answer.get("content", [])), "Messages Kimi 工具调用")
    chat = json.loads(get(base, "/v1/chat/completions", {"model": MODEL, "messages": messages,
                                                       "max_tokens": 128, "reasoning_effort": "low"}))
    expect(bool(chat.get("choices")) and chat.get("usage", {}).get("completion_tokens", 0) > 0,
           "Chat Completions 和 usage")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--metrics-suffix", action="append", default=[])
    parser.add_argument("--run-inference", action="store_true")
    args = parser.parse_args()
    verify(args.base_url.rstrip("/"), args.metrics_suffix, args.run_inference)


if __name__ == "__main__":
    main()
