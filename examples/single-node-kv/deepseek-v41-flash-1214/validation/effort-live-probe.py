#!/usr/bin/env python3
"""Smoke-test real Anthropic requests and image admission through an effort release."""

import argparse
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import struct
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4
from zlib import compress, crc32


MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1214"


def red_png():
    def chunk(name, payload):
        return (
            struct.pack(">I", len(payload)) + name + payload
            + struct.pack(">I", crc32(name + payload))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", compress((b"\0" + b"\xff\0\0" * 8) * 8))
        + chunk(b"IEND", b"")
    )


def request(base, path, body=None, worker=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json", "Anthropic-Version": "2023-06-01"}
    if worker is not None:
        headers["X-Dynamo-Worker-Instance-Id"] = worker
    req = Request(base.rstrip("/") + path, data=data, headers=headers)
    try:
        response = build_opener(ProxyHandler({})).open(req, timeout=30)
    except HTTPError as error:
        response = error
    with response:
        return response.status, response.read()


def messages(base, case):
    name, output_config, thinking_type = case
    payload = {
        "model": MODEL,
        "max_tokens": 2048 if thinking_type == "enabled" else 64,
        "stream": True,
        "messages": [{"role": "user", "content": "Reply with the word OK."}],
        "thinking": {"type": thinking_type},
    }
    if thinking_type == "enabled":
        payload["thinking"]["budget_tokens"] = 1024
    if output_config is not False:
        payload["output_config"] = output_config
    code, raw = request(base, "/v1/messages", payload)
    assert code == 200, (name, code, raw[:250])
    frames = [json.loads(line[6:]) for line in raw.split(b"\n") if line.startswith(b"data: ")]
    assert frames[-1]["type"] == "message_stop", (name, frames[-3:])
    usage = next(frame["usage"] for frame in reversed(frames) if frame["type"] == "message_delta")
    assert usage["output_tokens"] > 0, (name, usage)
    if thinking_type == "disabled":
        for frame in frames:
            assert frame.get("content_block", {}).get("type") != "thinking", name
    return name, {"http": code, "terminal": True, "usage": usage}


def image_checks(base):
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": b64encode(red_png()).decode()}}
    text = {"type": "text", "text": "Answer with the color in this image."}
    payload = {"model": MODEL, "max_tokens": 32, "output_config": {"effort": "medium"},
               "thinking": {"type": "disabled"},
               "messages": [{"role": "user", "content": [image, text]}]}
    image_ok, raw = request(base, "/v1/messages", payload)
    assert image_ok == 200, raw[:350]
    result = json.loads(raw)
    assert result["usage"]["output_tokens"] > 0 and result["content"]
    payload["messages"][0]["content"] = [image] * 601
    image_limit, raw = request(base, "/v1/messages", payload)
    assert image_limit == 400 and "maximum is 600" in json.loads(raw)["error"]["message"], raw[:350]
    return {"one_image": image_ok, "601_images": image_limit}


def prompt_cache_check(base, worker_id_hex):
    worker = str(int(worker_id_hex, 16))
    content = f"Trial {uuid4().hex}." + " notebook" * 2_000 + "\nReply with the word OK."
    cases = (
        ("low", {"effort": "low"}, False),
        ("medium", {"effort": "medium"}, True),
        ("high", {"effort": "high"}, False),
        ("high-repeat", {"effort": "high"}, True),
        ("xhigh", {"effort": "xhigh"}, False),
        ("max", {"effort": "max"}, True),
        ("null", {"effort": None}, True),
        ("omitted", False, True),
    )
    observed = {}
    for case, config, should_hit in cases:
        payload = {
            "model": MODEL, "max_tokens": 16, "thinking": {"type": "adaptive"},
            "messages": [{"role": "user", "content": content}],
        }
        if config is not False:
            payload["output_config"] = config
        code, raw = request(base, "/v1/messages", payload, worker)
        assert code == 200, (case, code, raw[:350])
        usage = json.loads(raw)["usage"]
        cached = usage.get("cache_read_input_tokens", 0)
        total = usage["input_tokens"] + cached + usage.get("cache_creation_input_tokens", 0)
        ratio = cached / total
        assert (ratio > 0.75 if should_hit else ratio < 0.10), (case, usage)
        observed[case] = {"cached_input_tokens": cached, "total_input_tokens": total,
                          "same_effective_prompt_as_warmed_level": should_hit}
    return observed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--worker-id-hex")
    args = parser.parse_args()
    cases = [(effort, {"effort": effort}, "adaptive") for effort in
             ("low", "medium", "high", "xhigh", "max", "other")]
    cases += [("null", {"effort": None}, "adaptive"), ("omitted", False, "adaptive"),
              ("disabled", {"effort": "max"}, "disabled"),
              ("enabled", {"effort": "medium"}, "enabled")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = dict(pool.map(lambda case: messages(args.base, case), cases))
    images = image_checks(args.base)
    output = {"at": datetime.now().astimezone().isoformat(), "base": args.base,
              "messages": results, "image_admission": images, "passed": True}
    if args.worker_id_hex:
        output["prompt_cache"] = prompt_cache_check(args.base, args.worker_id_hex)
    text = json.dumps(output, indent=2) + "\n"
    if args.out is not None:
        args.out.write_text(text)
    print(text, end="")


if __name__ == "__main__":
    main()
