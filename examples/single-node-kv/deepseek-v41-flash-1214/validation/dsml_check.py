"""通过 Dynamo 的两种 HTTP API 回放畸形及合法 DSML 工具输出。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from parser_fixture import dsml_vectors
from tokenizers import Tokenizer

MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
BAD = {"ascii", "noinvoke", "xmlinvoke", "xmlclose"}
TOOL = {
    "name": "lookup_city",
    "description": "Look up a city",
    "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
}


def request(base, payload, messages):
    path = "/v1/messages" if messages else "/v1/chat/completions"
    headers = {"Content-Type": "application/json", "anthropic-version": "2023-06-01"}
    req = Request(base + path, json.dumps(payload).encode(), headers)
    try:
        response = build_opener(ProxyHandler({})).open(req, timeout=12)
    except HTTPError as error:
        response = error
    with response:
        status = response.status
        body = response.read().decode()
    if not payload["stream"] or status != 200:
        return status, [json.loads(body)]
    return status, [
        json.loads(line[5:].strip()) for line in body.splitlines()
        if line.startswith("data:") and line[5:].strip() not in {"[DONE]", ""}
    ]


def output_text(frames, messages, stream):
    if messages:
        if not stream:
            return "".join(block.get("text", "") for block in frames[0].get("content", []))
        return "".join(frame.get("delta", {}).get("text", "") for frame in frames)
    return "".join(
        choice.get("delta" if stream else "message", {}).get("content") or ""
        for frame in frames for choice in frame.get("choices", [])
    )


def run_case(base, case, cut, mode, api, stream, thinking, negative_baseline):
    messages = api == "messages"
    payload = {
        "model": MODEL, "messages": [{"role": "user", "content": f"DSMLTEST={case}-{mode}-{cut}"}],
        "stream": stream, "max_tokens": 2048,
    }
    if messages:
        payload["thinking"] = {"type": "enabled", "budget_tokens": 1024} if thinking else {"type": "disabled"}
        payload["tools"] = [TOOL]
    else:
        payload["chat_template_kwargs"] = {"thinking": thinking}
        payload["tools"] = [{
            "type": "function",
            "function": {"name": TOOL["name"], "description": TOOL["description"], "parameters": TOOL["input_schema"]},
        }]
    status, frames = request(base, payload, messages)
    errors = [
        event for event in frames
        if event.get("type") == "error" or "error" in event
        or (status >= 400 and event.get("code") == status and event.get("message"))
    ]
    result = {"case": case, "cut": cut, "mode": mode, "api": api, "stream": stream,
              "thinking": thinking, "http": status}
    body = json.dumps(frames, ensure_ascii=False)
    if case in BAD:
        visible = output_text(frames, messages, stream)
        raw = "< | DSML |" in visible or "<parameter name" in visible
        success_finish = any(event.get("type") == "message_stop" for event in frames)
        success_finish |= any(event.get("stop_reason") == "end_turn" for event in frames)
        if negative_baseline:
            passed = status == 200 and not errors and (case != "ascii" or raw)
        else:
            passed = bool(errors) and not raw and not success_finish and not (
                '"type": "tool_use"' in body or '"name": "lookup_city"' in body
            )
        result.update(raw=raw, success_finish=success_finish, errors=errors)
    else:
        passed = status == 200 and not errors
        if case in {"quoted", "quotedfull", "quotedblank", "literal"}:
            visible = output_text(frames, messages, stream)
            passed &= dsml_vectors()[case][0] == visible
        elif case == "cutoff":
            passed &= '"max_tokens"' in body or '"length"' in body
            passed &= '"type": "tool_use"' not in body and '"name": "lookup_city"' not in body
        else:
            passed &= "lookup_city" in body and "Shanghai" in body
            passed &= '"tool_use"' in body or '"tool_calls"' in body
        if not passed:
            result["sample"] = frames
    return {**result, "passed": bool(passed)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--out", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--baseline", action="store_true", help="复现旧版畸形工具输出")
    mode.add_argument("--controls-only", action="store_true", help="仅执行字面文本对照")
    args = parser.parse_args()
    tokenizer = Tokenizer.from_file("/model/tokenizer.json")
    jobs = []
    for case, (text, _) in dsml_vectors().items():
        if args.baseline and case not in BAD:
            continue
        if args.controls_only and case not in {"quoted", "quotedfull", "quotedblank", "literal"}:
            continue
        for thinking in (False, True):
            rendered = ("Consider the tool request.</think>" + text) if thinking else text
            cuts = {"char": set(range(1, len(rendered))) | {0}, "token": {
                1, max(1, len(tokenizer.encode(rendered, add_special_tokens=False).ids) // 2)
            }}
            for mode, positions in cuts.items():
                for cut in sorted(positions):
                    for api in ("messages", "chat"):
                        for stream in (False, True):
                            jobs.append((args.base, case, cut, mode, api, stream, thinking, args.baseline))
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(lambda job: run_case(*job), jobs))
    failures = [row for row in rows if not row["passed"]]
    args.out.write_text(json.dumps({"total": len(rows), "passed": len(rows) - len(failures),
                                   "rows": rows}, ensure_ascii=False, indent=2) + "\n")
    for row in failures[:3]:
        print(json.dumps(row, ensure_ascii=False)[:2200])
    print(f"DSML probes passed {len(rows) - len(failures)}/{len(rows)}", flush=True)
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
