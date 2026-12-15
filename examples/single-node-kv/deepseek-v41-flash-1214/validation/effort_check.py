#!/usr/bin/env python3
"""Check Claude effort settings against the prompt received by the native worker."""

import argparse
import json
from pathlib import Path

import httpx


MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
CASES = (
    ("low", {"effort": "low"}, 50, "adaptive"),
    ("medium", {"effort": "medium"}, 50, "adaptive"),
    ("high", {"effort": "high"}, 75, "adaptive"),
    ("extra-high", {"effort": "xhigh"}, 100, "adaptive"),
    ("max", {"effort": "max"}, 100, "adaptive"),
    ("other", {"effort": "unknown"}, 100, "adaptive"),
    ("null", {"effort": None}, 100, "adaptive"),
    ("omitted", None, 100, None),
    ("explicit-off", {"effort": "max"}, None, "disabled"),
)


def probe(client, name, config, mode, streaming):
    body = {"model": MODEL, "max_tokens": 64, "stream": streaming,
            "messages": [{"role": "user", "content": f"EFFORTTEST={name} Return OK."}]}
    if config is not None:
        body["output_config"] = config
    if mode is not None:
        body["thinking"] = {"type": mode}
    if not streaming:
        response = client.post("/v1/messages", json=body)
        response.raise_for_status()
        data = response.json()
        assert any(item["type"] == "text" and "OK" in item["text"] for item in data["content"]), data
        return response.status_code
    with client.stream("POST", "/v1/messages", json=body) as response:
        response.raise_for_status()
        events = [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")]
        assert events[-1]["type"] == "message_stop", events
        body_text = "".join(event.get("delta", {}).get("text", "") for event in events)
        assert "OK" in body_text, events
        return response.status_code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    results = {}
    with httpx.Client(base_url=args.base, trust_env=False, timeout=15,
                      headers={"Anthropic-Version": "2023-06-01"}) as client:
        for index, (name, config, mapped, mode) in enumerate(CASES):
            expected = 75 if args.baseline and mapped is not None else mapped
            status = probe(client, name, config, mode, bool(index % 2))
            results[name] = {"expected_budget": expected, "status": status, "stream": bool(index % 2)}
    prompts = {
        row["case"]: row
        for line in (args.evidence / "effort-prompt-observations.jsonl").read_text().splitlines()
        if (row := json.loads(line))
    }
    for name, expected in results.items():
        actual = prompts[name]
        assert actual["budget"] == expected["expected_budget"], (name, actual, expected)
        assert actual["thinking"] == (expected["expected_budget"] is not None), (name, actual, expected)
        expected["observed_budget"] = actual["budget"]
        expected["thinking"] = actual["thinking"]
    (args.evidence / "effort-check.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
