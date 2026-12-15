#!/usr/bin/env python3
"""Check 1214's native input-plus-output context using Anthropic wire usage."""

import argparse
import json
from pathlib import Path

from api_probe import MODEL, Probe

CONTEXT = 1048576
UNIT = " notebook"


def messages_for(repeats):
    prefix = "Read the material and follow the last instruction.\n"
    suffix = "\n\nRespond with this code and no additional text: CONTEXT520"
    return [{"role": "user", "content": prefix + UNIT * repeats + suffix}]


def actual_input(response):
    usage = response["usage"]
    return usage["input_tokens"] + usage.get("cache_read_input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)


def measure_template(test):
    actual = []
    for repeats in (2048, 8192):
        result, response = test.case(
            f"native-calibration-{repeats}", "/v1/messages",
            lambda value, _: actual_input(value) > 0,
            {"model": MODEL, "messages": messages_for(repeats), "thinking": {"type": "disabled"},
             "temperature": 0, "max_tokens": 16},
        )
        if not result["passed"]:
            raise RuntimeError(f"no actual prompt usage for calibration {repeats}")
        actual.append(actual_input(response))
    assert actual[1] - actual[0] == 8192 - 2048, actual
    return actual[0] - 2048


def has_context_error(payload):
    if payload.get("type") != "error" or payload.get("error", {}).get("type") != "invalid_request_error":
        return False
    message = payload["error"].get("message", "").lower()
    return any(word in message for word in ("context", "token", "length"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:19182")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--worker-id")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    test = Probe(args.base, args.out, args.worker_id, timeout=2400)

    template_tokens = measure_template(test)
    valid = messages_for(CONTEXT - 128 - template_tokens)
    options = {"model": MODEL, "max_tokens": 128, "temperature": 0, "messages": valid,
               "thinking": {"type": "disabled"}}
    test.case("native-budget-over", "/v1/messages", lambda body, _: has_context_error(body),
              {**options, "max_tokens": 129}, expect=400)

    invalid = messages_for(CONTEXT + 32 - template_tokens)
    test.case("native-input-over", "/v1/messages", lambda body, _: has_context_error(body),
              {**options, "messages": invalid, "max_tokens": 1}, expect=400)

    def healthy(frames, result):
        start = next(frame["message"] for frame in frames if frame["type"] == "message_start")
        final = next(frame for frame in reversed(frames) if frame["type"] == "message_delta")
        visible = [(index, frame["delta"]["text"]) for index, frame in enumerate(frames)
                   if frame.get("type") == "content_block_delta" and frame["delta"].get("text")]
        if visible:
            result["ttft_seconds"] = result["sse_event_seconds"][visible[0][0]]
        result["start_input_token_estimate"] = actual_input(start)
        result["actual_input_tokens"] = actual_input(final)
        result["actual_output_tokens"] = final["usage"]["output_tokens"]
        result["stop_reason"] = final["delta"]["stop_reason"]
        return (
            result["actual_input_tokens"] == CONTEXT - 128 and 0 < result["actual_output_tokens"] <= 128
            and frames[-1]["type"] == "message_stop" and "CONTEXT520" in "".join(text for _, text in visible)
        )

    test.case("native-legal", "/v1/messages", healthy, {**options, "stream": True}, stream=True)
    statuses = [
        {"case": result["case"], "passed": result["passed"]}
        for result in test.results
    ]
    print(json.dumps(statuses))
    return 0 if all(result["passed"] for result in statuses) else 1


if __name__ == "__main__":
    raise SystemExit(main())
