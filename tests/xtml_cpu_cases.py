"""Drive the real Frontend against a deterministic, loopback CPU worker."""

import asyncio
import json
import os
import sys
from urllib.request import Request

import xtml_cpu_support as base


T = base.THINK_CLOSE
R = base.RESPONSE_OPEN
C = base.RESPONSE_CLOSE
END = "<|close|>message<|sep|><|end_of_msg|>"
S = base.SUMMARY
ARG = '<|open|>argument key="q" type="string"<|sep|>'
ARG_CLOSE = "<|close|>argument<|sep|>"
JSON = '<|open|>json type="object"<|sep|>'
JSON_CLOSE = "<|close|>json<|sep|>"
LITERAL_ARGUMENT = "before " + T + R + "protocol example" + C + " after"
TOOL = ('<|open|>tools<|sep|><|open|>call tool="probe" index="0"<|sep|>'
        + ARG + LITERAL_ARGUMENT + ARG_CLOSE + '<|close|>call<|sep|><|close|>tools<|sep|>')
EXAMPLE = 'quoted "' + T + R + 'example' + C + '" then '
WIRES = {
    "ordinary": T + R + S + C + END,
    "quote_cross": 'thought "here ' + T + R + S + '"' + C + END,
    "tick_cross": "thought `here " + T + R + S + "`" + C + END,
    "fence_cross": "\n```text\nthought " + T + R + S + "\n```\n" + C + END,
    "single_cross": "thought 'here " + T + R + S + "'" + C + END,
    "orphan_argument": ARG + "unfinished" + T + R + S + C + END,
    "orphan_header": '<|open|>argument key="q"' + T + R + S + C + END,
    "orphan_json": JSON + '{"q":"unfinished' + T + R + S + C + END,
    "closed_argument": ARG + "hidden" + ARG_CLOSE + T + R + S + C + END,
    "closed_json": JSON + '{"q":"hidden"}' + JSON_CLOSE + T + R + S + C + END,
    "quoted_example_then_response": EXAMPLE + T + R + S + C + END,
    "quoted_example_without_response": EXAMPLE + "continued" + END,
    "no_response_boundary": S + END,
    "tool_with_literal_markers": T + TOOL + END,
}
base.CASES = tuple(WIRES)


def fixture(case, ranks, special):
    prefix = [ranks[b" step"]] * (6_732 if case == "quote_cross" else 30)
    text = WIRES[case]
    parts = text.removesuffix("<|end_of_msg|>")
    tail = base.tokenize_fixture(parts, ranks, special)
    tail.append(special[b"<|end_of_msg|>"])
    at = text.find(S)
    return prefix, tail, len(prefix) + len(base.tokenize_fixture(text[:at], ranks, special)) if at >= 0 else None


def response(case, size, _api, trial):
    chat = os.environ.get("KSEO_CPU_API") == "chat"
    api = "/v1/chat/completions" if chat else "/v1/messages"
    if case == "quote_cross":
        size = 428_000 if trial.startswith("whole") else 979_820
    body = {"model": base.MODEL, "max_tokens": 32_000, "stream": True, "messages": [
        {"role": "user", "content": " sample" * size + " Write the fixture summary as text."},
    ]}
    if chat:
        body["stream_options"] = {"include_usage": True}
        body["reasoning_effort"] = "max"
    if case == "tool_with_literal_markers":
        schema = {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}
        tool = {"name": "probe", "description": "A suspended fixture, never executed"}
        body["tools"] = ([{"type": "function", "function": {**tool, "parameters": schema}}] if chat
                         else [{**tool, "input_schema": schema}])
    req = Request(base.BASE + api, json.dumps(body).encode(),
                  {"content-type": "application/json", "anthropic-version": "2023-06-01"})
    text, reasoning, names, args = [], [], [], []
    stop = None
    usage = None
    terminal = False
    with base.REQUEST(req, timeout=60) as res:
        status = res.status
        for line in res:
            if line.rstrip() == b"data: [DONE]":
                terminal = True
            if not line.startswith(b"data: {"):
                continue
            row = json.loads(line[6:])
            event = row.get("type")
            if row.get("error") or event == "error":
                raise RuntimeError(f"Stream error during {trial}")
            if row.get("usage"):
                usage = row["usage"]
            if chat:
                for part in row.get("choices", []):
                    delta = part.get("delta", {})
                    text.append(delta.get("content") or "")
                    reasoning.append(delta.get("reasoning_content") or "")
                    stop = part.get("finish_reason") or stop
                    for call in delta.get("tool_calls", []):
                        function = call.get("function", {})
                        if function.get("name"):
                            names.append(function["name"])
                        args.append(function.get("arguments") or "")
            else:
                delta = row.get("delta", {})
                if event == "content_block_delta":
                    if delta.get("type") == "text_delta":
                        text.append(delta.get("text") or "")
                    elif delta.get("type") == "thinking_delta":
                        reasoning.append(delta.get("thinking") or "")
                    elif delta.get("type") == "input_json_delta":
                        args.append(delta.get("partial_json") or "")
                if event == "content_block_start" and row["content_block"]["type"] == "tool_use":
                    names.append(row["content_block"]["name"])
                if event == "message_delta":
                    stop = delta.get("stop_reason") or stop
                if event == "message_stop":
                    terminal = True
    visible, thought = "".join(text), "".join(reasoning)
    return {"trial": trial, "case": case, "http": status, "terminal": terminal, "stop": stop,
            "output_tokens": (usage or {}).get("completion_tokens" if chat else "output_tokens"),
            "text_chars": len(visible), "text_has_summary": S in visible, "thinking_has_summary": S in thought,
            "thinking_has_example": 'example' in thought, "unexpected_markup": '<|' in visible,
            "tool_names": names, "tool_arguments": "".join(args)}


if sys.argv[1:] == ["worker"]:
    asyncio.run(base.worker(fixture))
else:
    base.drive(response)
