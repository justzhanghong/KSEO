"""Check transport and the rendered content for synthetic tool-result text."""

import argparse
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
MESSAGES = "/v1/messages"
CHAT = "/v1/chat/completions"
OPENER = build_opener(ProxyHandler({}))
START = "CTLPAYLOADSTART="
END = "=CTLPAYLOADEND"
NUL_REPRODUCTIONS = {"nul", "manynul", "controlparts", "controlstream", "chatcontrol", "chatparts"}


def binary_control(char):
    return (ord(char) < 32 or 127 <= ord(char) <= 159) and char not in "\t\r\n"


def printable(text):
    if not any(map(binary_control, text)):
        return text
    result = []
    for c in text:
        if c == "\\":
            result.append("\\\\")
        elif binary_control(c):
            result.append(f"\\u{ord(c):04x}")
        else:
            result.append(c)
    return "".join(result)


def body_for(label, path, text, parts=False, stream=False, user_nul=False):
    prompt = ("Use the fixture tool, then respond with just OK. "
              f"CONTROLTEST={label} ")
    wrapped = START + text + END
    tool = {"name": "control_fixture", "description": "Synthetic test result.",
            "input_schema": {"type": "object", "properties": {}}}
    if user_nul:
        history = [{"role": "user", "content": prompt + wrapped}]
    elif path == CHAT:
        content = [{"type": "text", "text": wrapped}] if parts else wrapped
        history = [
            {"role": "user", "content": prompt},
            {"role": "assistant", "tool_calls": [{"id": "call_control_fixture",
               "type": "function", "function": {"name": tool["name"], "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call_control_fixture", "content": content},
            {"role": "user", "content": "Reply OK."},
        ]
    else:
        content = [{"type": "text", "text": wrapped}] if parts else wrapped
        history = [
            {"role": "user", "content": prompt},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_control_fixture",
               "name": tool["name"], "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_control_fixture",
              "content": content}, {"type": "text", "text": "Reply OK."}]},
        ]
    body = {"model": MODEL, "messages": history}
    if path.endswith("/count_tokens"):
        body["tools"] = [tool]
        return body
    body.update(max_tokens=96, stream=stream, temperature=0)
    if path == CHAT:
        body["tools"] = [{"type": "function", "function": {
            "name": tool["name"], "description": tool["description"], "parameters": tool["input_schema"],
        }}]
        body["chat_template_kwargs"] = {"enable_thinking": False}
    else:
        body["tools"] = [tool]
        body["thinking"] = {"type": "disabled"}
    return body


def post(base, path, body):
    payload = json.dumps(body, ensure_ascii=True).encode()
    assert b"\x00" not in payload
    request = Request(base.rstrip("/") + path, payload, headers={
        "Content-Type": "application/json", "Anthropic-Version": "2023-06-01",
    })
    try:
        result = OPENER.open(request, timeout=45)
    except HTTPError as error:
        result = error
    with result:
        status = result.status
        request_id = result.headers.get("request-id")
        if status == 200 and body.get("stream"):
            stopped = False
            visible = False
            for line in result:
                if not line.startswith(b"data: "):
                    continue
                data = json.loads(line[6:])
                if data.get("type") == "error":
                    raise RuntimeError(f"SSE error for {request_id}")
                stopped = data.get("type") == "message_stop"
                visible |= bool(data.get("delta", {}).get("text"))
            return {"status": status, "terminal": stopped, "text_delta": visible,
                    "request_id": request_id}, stopped and visible
        raw = result.read()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {}
        success = status != 200 or bool(data.get("content") or data.get("choices") or
                                        data.get("input_tokens"))
        return {"status": status, "request_id": request_id,
                "error": data.get("error", {}).get("message") if status != 200 else None}, success


def run(args):
    controls = "\x07\x08\x0b\x0c\x1b[31m\x7f\u0085\u009b"
    specs = [
        ("plain", MESSAGES, "中文🙂\n\r\tlog", False, False),
        ("literal", MESSAGES, r"alpha\u0000" + "\u2400中文", False, False),
        ("nul", MESSAGES, "alpha\0end", False, False),
        ("manynul", MESSAGES, "alpha" + "\0" * 460 + "end", False, False),
        ("controls", MESSAGES, "alpha" + controls + "end", False, False),
        ("controlparts", MESSAGES, "alpha\x1b\0" + r"\u0000" + "\nend", True, False),
        ("controlstream", MESSAGES, "log\x1b\u0085\0done", False, True),
        ("chatcontrol", CHAT, "alpha\0" + controls + "end", False, False),
        ("chatparts", CHAT, "alpha\0" + controls + "end", True, False),
        ("countcontrol", MESSAGES + "/count_tokens", "alpha\0" + controls + "end", False, False),
        ("usernul", MESSAGES, "alpha\0end", False, False),
    ]
    if args.quick:
        specs = [spec for spec in specs if spec[0] in {"plain", "literal", "controlstream", "controlparts"}]
    results = []
    good = True
    for label, path, value, parts, stream in specs:
        body = body_for(label, path, value, parts, stream, label == "usernul")
        reply, parsed = post(args.base, path, body)
        expected = 400 if label == "usernul" or (args.baseline and label in NUL_REPRODUCTIONS) else 200
        result = {"case": label, "path": path, "expected": expected, "parsed": parsed, **reply}
        good &= reply["status"] == expected and parsed
        results.append(result)
        print(json.dumps(result, ensure_ascii=True), flush=True)
    if args.fixture:
        observations = [json.loads(line) for line in args.fixture.read_text().splitlines()]
        by_case = {item["case"]: item for item in observations}
        for result, (label, path, value, _, _) in zip(results, specs):
            if path.endswith("/count_tokens"):
                continue
            item = by_case.get(label)
            if result["status"] == 400:
                good &= item is None
                continue
            if not item:
                good = False
                continue
            expected = value if args.baseline else printable(value)
            if not args.baseline or label in {"plain", "literal"}:
                result["rendered_as_expected"] = item["payload"] == expected
                good &= result["rendered_as_expected"]
            result["token_sha256"] = item["tokens"]
    summary = {"passed": bool(good), "cases": results}
    if args.out:
        args.out.write_text(json.dumps(summary, ensure_ascii=True, indent=2) + "\n")
    print("TOOL_OUTPUT_CONTROL_CHECK " + json.dumps(summary, ensure_ascii=True), flush=True)
    return int(not good)


def compare(old_path, new_path):
    old, new = (json.loads(path.read_text()) for path in (old_path, new_path))
    if not (old["passed"] and new["passed"]):
        raise SystemExit("旧版负控或候选回放未通过")
    baseline, candidate = ({row["case"]: row for row in result["cases"]}
                           for result in (old, new))
    for name in ("plain", "literal"):
        old_hash = baseline[name].get("token_sha256")
        if not old_hash or old_hash != candidate[name].get("token_sha256"):
            raise SystemExit(f"{name} 的 prompt token 不一致或缺少原始证据")
    for name in sorted(NUL_REPRODUCTIONS):
        if (baseline[name]["status"] != 400 or candidate[name]["status"] != 200
                or not candidate[name].get("rendered_as_expected")):
            raise SystemExit(f"{name} 未证实从拒绝恢复到正确的工具结果")
    if not candidate["controls"].get("rendered_as_expected") or candidate["usernul"]["status"] != 400:
        raise SystemExit("其他控制字符的投影或普通用户消息负控未通过")
    print(json.dumps({"passed": True, "prompt_token_parity": ["plain", "literal"],
                      "recovered": sorted(NUL_REPRODUCTIONS)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--base", help="Anthropic Messages 与 Chat Completions 入口")
    target.add_argument("--compare", type=Path, nargs=2, metavar=("BASELINE", "CANDIDATE"),
                        help="核对两次隔离回放结果及正常输入的 prompt token 摘要")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    raise SystemExit(compare(*args.compare) if args.compare else run(args))
