#!/usr/bin/env python3
"""Check quote, fence and incomplete tool behavior across streaming chunks."""

import argparse
from collections import Counter
import json
from pathlib import Path

from api_probe import MODEL, TOOL, Probe
from parser_fixture import VISIBLE, FENCE_VISIBLE, vectors
from tokenizers import Tokenizer


def decode_openai(events):
    text, reasoning = [], []
    tools = {}
    finish = None
    for event in events:
        if event == "[DONE]":
            continue
        for row in event["choices"]:
            delta = row.get("delta", {})
            text.append(delta.get("content") or "")
            reasoning.append(delta.get("reasoning_content") or delta.get("reasoning") or "")
            finish = row.get("finish_reason") or finish
            for tool in delta.get("tool_calls") or []:
                entry = tools.setdefault(tool["index"], {"name": "", "arguments": "", "id": ""})
                function = tool.get("function", {})
                entry["arguments"] += function.get("arguments") or ""
                entry["name"] += function.get("name") or ""
                entry["id"] += tool.get("id") or ""
    return "".join(text), "".join(reasoning), list(tools.values()), finish, events[-1:] == ["[DONE]"]


def decode_anthropic(events):
    tools = {}
    text, reasoning = [], []
    finish = None
    for event in events:
        if event["type"] == "content_block_start":
            block = event["content_block"]
            if block["type"] == "tool_use":
                tools[event["index"]] = {"name": block["name"], "arguments": "", "id": block["id"]}
        elif event["type"] == "content_block_delta":
            delta = event["delta"]
            text.append(delta.get("text", ""))
            reasoning.append(delta.get("thinking", ""))
            if delta["type"] == "input_json_delta":
                tools[event["index"]]["arguments"] += delta["partial_json"]
        elif event["type"] == "message_delta":
            finish = event["delta"].get("stop_reason") or finish
    return "".join(text), "".join(reasoning), list(tools.values()), finish, events[-1]["type"] == "message_stop"


def accept(case, mode, frames):
    text, reasoning, tools, finish, ended = (
        decode_openai(frames) if mode == "openai" else decode_anthropic(frames)
    )
    if not ended or "</think>" in reasoning or "</think>" in text:
        return False
    if case in {"quote", "fence", "invalid"}:
        required = FENCE_VISIBLE if case == "fence" else VISIBLE
        return required.strip() in text and required.strip() not in reasoning and not tools
    if case == "truncated":
        return not tools and finish in {"length", "max_tokens"}
    return len(tools) == 1 and tools[0]["name"] == "lookup_city" and bool(tools[0]["id"]) and (
        json.loads(tools[0]["arguments"]) == {"city": "Shanghai"}
    ) and finish in {"tool_calls", "tool_use"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    test = Probe(args.base, args.out)
    tokenizer = Tokenizer.from_file("/model/tokenizer.json")
    counts = Counter()
    for name, (response, _) in vectors().items():
        marker = response.index("</think>")
        token_count = len(tokenizer.encode(response, add_special_tokens=False).ids)
        for mode, positions in [
            ("char", range(1, len(response)) if args.full else sorted({1, marker, marker + 2, marker + 8, len(response) - 1})),
            ("token", range(1, token_count) if args.full else sorted({1, token_count // 2, token_count - 1})),
        ]:
            for cut in positions:
                for api in ("openai", "anthropic"):
                    case = f"{name}-{mode}-{cut}-{api}"
                    params = {
                        "model": MODEL, "stream": True, "max_tokens": 256,
                        "messages": [{"role": "user", "content": f"DYNTEST={name}-{mode}-{cut}"}],
                    }
                    if api == "openai":
                        path = "/v1/chat/completions"
                        params["chat_template_kwargs"] = {"thinking": True}
                        if name not in {"quote", "fence"}:
                            params["tools"] = [{
                                "type": "function",
                                "function": {**{k: TOOL[k] for k in ("name", "description")}, "parameters": TOOL["input_schema"]},
                            }]
                    else:
                        path = "/v1/messages"
                        params["max_tokens"] = 2048
                        params["thinking"] = {"type": "enabled", "budget_tokens": 1024}
                        if name not in {"quote", "fence"}:
                            params["tools"] = [TOOL]
                    result, _ = test.case(case, path, lambda frames, _: accept(name, api, frames), params, stream=True)
                    counts[f"{name}.{mode}.{api}.{'passed' if result['passed'] else 'failed'}"] += 1
    (args.out / "summary.json").write_text(json.dumps(counts, indent=2, sort_keys=True) + "\n")
    print(json.dumps(counts, sort_keys=True))
    return 1 if any(key.endswith(".failed") for key in counts) else 0


if __name__ == "__main__":
    raise SystemExit(main())
