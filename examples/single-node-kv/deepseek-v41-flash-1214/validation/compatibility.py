#!/usr/bin/env python3
"""Exercise Anthropic Messages protocol variants and multi-image limits."""

import argparse
from base64 import b64encode
import json
from pathlib import Path
import struct
import zlib

from api_probe import MODEL, Probe, TOOL, anthropic_text


def image_block(index):
    def chunk(kind, content):
        return struct.pack("!I", len(content)) + kind + content + struct.pack("!I", zlib.crc32(kind + content))

    side = 560
    header = struct.pack("!IIBBBBB", side, side, 8, 2, 0, 0, 0)
    accent = bytes((255, index % 255, index // 255))
    row = b"\0" + b"\xff\x00\x00" * side
    pixels = zlib.compress(b"\0" + accent + row[4:] + row * (side - 1))
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    return {"type": "image", "source": {
        "type": "base64", "media_type": "image/png", "data": b64encode(data).decode("ascii"),
    }}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:19182")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--worker-id")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    test = Probe(args.base, args.out, args.worker_id, timeout=1200)
    endpoint = "/v1/messages"
    core = {"model": MODEL, "max_tokens": 128, "temperature": 0, "thinking": {"type": "disabled"}}
    prompt = {"role": "user", "content": "Write a lengthy numbered list of thirty facts about books."}
    test.case("output-truncation", endpoint, lambda value, _: (
        value["stop_reason"] == "max_tokens" and value["usage"]["output_tokens"] == 5
    ), {**core, "max_tokens": 5, "messages": [prompt]})

    reasoning_prompt = [{"role": "user", "content": (
        "Find the smallest positive integer that is 2 modulo 3, 3 modulo 5, and 2 modulo 7. "
        "Verify each constraint. After your reasoning, put SOLUTION23 and a two-sentence explanation in your answer. "
        "Use a quoted literal and a short Markdown code block in the explanation."
    )}]
    thinking = {**core, "max_tokens": 2048, "thinking": {"type": "enabled", "budget_tokens": 1024},
                "messages": reasoning_prompt}
    test.case("messages-thinking", endpoint, lambda value, _: (
        any(block["type"] == "thinking" and block.get("thinking") for block in value["content"])
        and "SOLUTION23" in anthropic_text(value) and value["usage"]["output_tokens"] > 0
    ), thinking)
    test.case("messages-thinking-sse", endpoint, lambda frames, _: (
        frames[0]["type"] == "message_start" and frames[-1]["type"] == "message_stop"
        and any(frame.get("delta", {}).get("type") == "thinking_delta" for frame in frames)
        and "SOLUTION23" in "".join(frame.get("delta", {}).get("text", "") for frame in frames)
        and any(frame.get("usage", {}).get("output_tokens", 0) > 0 for frame in frames)
    ), {**thinking, "stream": True}, stream=True)
    openai = {"model": MODEL, "max_tokens": 2048, "temperature": 0, "messages": reasoning_prompt,
              "reasoning_effort": "high"}
    test.case("openai-thinking", "/v1/chat/completions", lambda value, _: (
        bool(value["choices"][0]["message"].get("reasoning_content"))
        and "SOLUTION23" in (value["choices"][0]["message"].get("content") or "")
        and value["usage"]["completion_tokens"] > 0
    ), openai)
    test.case("openai-thinking-sse", "/v1/chat/completions", lambda frames, _: (
        frames[-1] == "[DONE]"
        and any(choice.get("delta", {}).get("reasoning_content")
                for frame in frames if isinstance(frame, dict) for choice in frame.get("choices", []))
        and "SOLUTION23" in "".join(choice.get("delta", {}).get("content") or ""
                                    for frame in frames if isinstance(frame, dict) for choice in frame.get("choices", []))
        and any((frame.get("usage") or {}).get("completion_tokens", 0) > 0
                for frame in frames if isinstance(frame, dict))
    ), {**openai, "stream": True, "stream_options": {"include_usage": True}}, stream=True)

    messages = [{"role": "user", "content": "Use lookup_city separately for Shanghai and Tokyo. "
                 "Issue both independent tool calls before waiting for any result."}]
    tool_params = {
        **core, "max_tokens": 512, "tools": [{**TOOL, "strict": True}],
        "tool_choice": {"type": "auto", "disable_parallel_tool_use": False}, "messages": messages,
    }

    def parallel(value, _):
        calls = [item for item in value["content"] if item["type"] == "tool_use"]
        return (value["stop_reason"] == "tool_use" and len(calls) == 2 and len({c["id"] for c in calls}) == 2
                and {c["input"].get("city") for c in calls} == {"Shanghai", "Tokyo"})

    tool_result, reply = test.case("parallel-tool-calls", endpoint, parallel, tool_params)
    if tool_result["passed"]:
        output = [{"type": "tool_result", "tool_use_id": item["id"],
                   "content": {"Shanghai": "F2-91", "Tokyo": "B4-70"}[item["input"]["city"]]}
                  for item in reply["content"] if item["type"] == "tool_use"]
        follow = [{"role": "user", "content": output + [
            {"type": "text", "text": "Now report both exact codes from the tools in your response."},
        ]}]
        test.case("parallel-tool-results", endpoint, lambda value, _: (
            "F2-91" in anthropic_text(value) and "B4-70" in anthropic_text(value)
        ), {**tool_params, "messages": messages + [{"role": "assistant", "content": reply["content"]}] + follow})
    single = [{ "role": "user", "content": "Use lookup_city for Shanghai. Return its tool result."}]
    for label, choice in (("required", {"type": "any"}), ("named", {"type": "tool", "name": "lookup_city"})):
        def valid_tool(value, _):
            return value["stop_reason"] == "tool_use" and any(
                block.get("type") == "tool_use" and block.get("name") == "lookup_city" and block.get("id")
                and block.get("input", {}).get("city") == "Shanghai" for block in value["content"]
            )

        test.case(f"{label}-strict-tool", endpoint, valid_tool,
                  {**tool_params, "tool_choice": choice, "messages": single})
    test.case("max-token-truncated-tool", endpoint, lambda value, _: (
        value["stop_reason"] == "max_tokens" and value["usage"]["output_tokens"] == 1
        and all(block["type"] != "tool_use" for block in value["content"])
    ), {**tool_params, "tool_choice": {"type": "any"}, "max_tokens": 1, "messages": single})

    for amount in (1, 16, 64, 150, 300, 600):
        mixed = [image_block(index) for index in range(amount)]
        mixed.append({"type": "text", "text": "What color covers nearly all pixels in these images? Answer with just the color name."})
        body = {**core, "messages": [{"role": "user", "content": mixed}]}
        result, _ = test.case(f"images-{amount}", endpoint, lambda value, _: (
            "red" in anthropic_text(value).lower() and value["usage"]["output_tokens"] > 0
        ), body)
        result["request_body_bytes"] = len(json.dumps(body, ensure_ascii=False).encode())
        if not result["passed"]:
            break
    (args.out / "result.json").write_text(json.dumps(test.results, ensure_ascii=False, indent=2) + "\n")
    outcomes = {case["case"]: case["passed"] for case in test.results}
    print(json.dumps(outcomes))
    return 0 if all(outcomes.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
