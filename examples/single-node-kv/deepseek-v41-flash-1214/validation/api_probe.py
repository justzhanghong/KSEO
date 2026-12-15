#!/usr/bin/env python3
"""Run reduced API acceptance against a single native Dynamo endpoint."""

import argparse
from base64 import b64encode
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
from time import monotonic
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request
from uuid import uuid4
import zlib

MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
TOOL = {
    "name": "lookup_city",
    "description": "Return the verification code for a city.",
    "input_schema": {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
        "additionalProperties": False,
    },
}


def png_fixture():
    def chunk(kind, content):
        return struct.pack("!I", len(content)) + kind + content + struct.pack("!I", zlib.crc32(kind + content))

    side = 560
    header = struct.pack("!IIBBBBB", side, side, 8, 2, 0, 0, 0)
    pixels = zlib.compress((b"\0" + b"\xff\x00\x00" * side) * side)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    return b64encode(data).decode("ascii")


class Probe:
    def __init__(self, base, out, worker_id=None, timeout=240):
        self.base = base
        self.out = out
        self.worker_id = worker_id
        self.timeout = timeout
        self.opener = build_opener(ProxyHandler({}))
        self.results = []

    def request(self, case, path, payload=None, expect=200, stream=False):
        case_id = f"day0-{case}-{uuid4().hex}"
        headers = {"x-request-id": case_id}
        if self.worker_id:
            headers["x-dynamo-worker-instance-id"] = self.worker_id
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode()
            headers.update({"Content-Type": "application/json", "Anthropic-Version": "2023-06-01"})
        request = Request(self.base + path, data=data, headers=headers)
        begin = monotonic()
        result = {
            "case": case, "id": case_id, "path": path, "started_utc": datetime.now(timezone.utc).isoformat(),
            "worker_requested": self.worker_id, "expected_status": expect,
        }
        raw = self.out / f"{case}.response"
        items = []
        event_times = []
        try:
            try:
                response = self.opener.open(request, timeout=self.timeout)
            except HTTPError as error:
                response = error
            with response, raw.open("wb") as evidence:
                result["status"] = response.status
                result["headers"] = dict(response.headers.items())
                if stream and result["status"] == 200:
                    for line in response:
                        evidence.write(line)
                        if line.startswith(b"data: "):
                            data = line[6:].rstrip()
                            items.append(data.decode() if data == b"[DONE]" else json.loads(data))
                            event_times.append(monotonic() - begin)
                else:
                    content = response.read()
                    evidence.write(content)
                    if response.headers.get("Content-Type", "").startswith("application/json"):
                        items = json.loads(content)
        except (OSError, ValueError) as error:
            result["error"] = str(error)
        result.update({
            "e2e_seconds": monotonic() - begin, "sse_event_seconds": event_times,
            "evidence": raw.name if raw.exists() else None,
            "passed_http": result.get("status") == expect and "error" not in result,
        })
        self.results.append(result)
        return result, items

    def case(self, name, path, predicate, payload=None, expect=200, stream=False):
        result, evidence = self.request(name, path, payload, expect, stream)
        try:
            result["passed"] = bool(result["passed_http"] and predicate(evidence, result))
        except (AttributeError, KeyError, ValueError, StopIteration, TypeError, IndexError) as error:
            result["validation_error"] = str(error)
            result["passed"] = False
        (self.out / "result.json").write_text(json.dumps(self.results, ensure_ascii=False, indent=2) + "\n")
        return result, evidence


def anthropic_text(value):
    return "".join(block.get("text", "") for block in value.get("content", []) if block["type"] == "text")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:19182")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--worker-id")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    test = Probe(args.base, args.out, args.worker_id)

    messages = [{"role": "user", "content": "Reply with this exact code and nothing else: READY8729"}]
    default = {"model": MODEL, "max_tokens": 64, "temperature": 0, "messages": messages}
    test.case("health", "/health", lambda _, record: record["status"] == 200)
    test.case("models", "/v1/models", lambda body, _: MODEL in {item["id"] for item in body["data"]})
    test.case("metrics", "/metrics", lambda _, record: b"dynamo_" in (test.out / record["evidence"]).read_bytes())
    test.case("messages", "/v1/messages", lambda body, _: (
        "READY8729" in anthropic_text(body) and body["usage"]["output_tokens"] > 0
        and body["stop_reason"] in {"end_turn", "stop_sequence"}
    ), {**default, "thinking": {"type": "disabled"}})
    test.case("count-tokens", "/v1/messages/count_tokens",
              lambda body, _: body["input_tokens"] > 0, {"model": MODEL, "messages": messages})
    test.case("openai", "/v1/chat/completions", lambda body, _: (
        "READY8729" in body["choices"][0]["message"]["content"] and body["usage"]["completion_tokens"] > 0
    ), default)
    test.case("openai-sse", "/v1/chat/completions", lambda frames, _: (
        frames[-1] == "[DONE]"
        and any(isinstance(frame, dict) and (frame.get("usage") or {}).get("completion_tokens", 0) > 0 for frame in frames)
        and "READY8729" in "".join(
            choice.get("delta", {}).get("content") or ""
            for frame in frames if isinstance(frame, dict) for choice in frame.get("choices", [])
        )
    ), {**default, "stream": True, "stream_options": {"include_usage": True}}, stream=True)
    test.case("messages-sse", "/v1/messages", lambda frames, _: (
        frames[0]["type"] == "message_start" and frames[-1]["type"] == "message_stop"
        and any((frame.get("usage") or {}).get("output_tokens", 0) > 0 for frame in frames if frame["type"] == "message_delta")
        and "READY8729" in "".join(frame.get("delta", {}).get("text", "") for frame in frames)
    ), {**default, "thinking": {"type": "disabled"}, "stream": True}, stream=True)

    image_messages = [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png_fixture()}},
        {"type": "text", "text": "What single color fills the image? Reply with only its English name."},
    ]}]
    test.case("image", "/v1/messages",
              lambda body, _: "red" in anthropic_text(body).lower(), {**default, "messages": image_messages})
    tool_query = [{"role": "user", "content": "Use lookup_city with city exactly Shanghai to get a code."}]
    tool_payload = {
        **default, "messages": tool_query, "tools": [TOOL], "tool_choice": {"type": "auto"},
        "thinking": {"type": "disabled"}, "max_tokens": 256,
    }

    def valid_tool(body, _):
        return body["stop_reason"] == "tool_use" and any(
            item.get("name") == "lookup_city" and item.get("input", {}).get("city") == "Shanghai"
            and item.get("id") for item in body["content"] if item["type"] == "tool_use"
        )

    tool_result, call = test.case("tool", "/v1/messages", valid_tool, tool_payload)
    if tool_result["passed"]:
        tool = next(item for item in call["content"] if item["type"] == "tool_use")
        history = [*tool_query, {"role": "assistant", "content": call["content"]},
                   {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool["id"], "content": "CODE371F"}]}]
        test.case("tool-result", "/v1/messages",
                  lambda body, _: "CODE371F" in anthropic_text(body), {**tool_payload, "messages": history})
    test.case("invalid-messages", "/v1/messages",
              lambda body, _: body["type"] == "error" and bool(body["error"]["message"]),
              {"model": MODEL, "max_tokens": 6}, expect=400)
    print(json.dumps([{"case": item["case"], "passed": item["passed"]} for item in test.results]))
    return 0 if all(item["passed"] for item in test.results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
