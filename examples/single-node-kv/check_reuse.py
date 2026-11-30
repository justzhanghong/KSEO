#!/usr/bin/env python3
"""未来实机诊断：A预热→保留CPU池→重建B→三条阴性/三条共享前缀。"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import time
import urllib.error
import urllib.request
import uuid

import manage

HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get(url: str, path: Path) -> str:
    with HTTP.open(url, timeout=30) as response:
        raw = response.read()
    path.write_bytes(raw)
    return raw.decode()


def operation_bytes(text: str, operation: str) -> float | None:
    name = "vllm:mooncake_store_operation_bytes_total"
    family = False
    value = 0.0
    for line in text.splitlines():
        if line.startswith("# TYPE " + name + " "):
            family = True
        match = re.match(r"^" + re.escape(name) + r'\{(.*)\}\s+(\S+)', line)
        if match:
            family = True
            if f'operation="{operation}"' in match[1] and 'status="ok"' in match[1]:
                number = float(match[2])
                if not math.isfinite(number) or number < 0:
                    return None
                value += number
    # Missing family is unknown; an observed Counter family with no matching label
    # has no observations for that operation yet.
    return value if family else None


def send(url: str, body: dict, directory: Path) -> dict:
    directory.mkdir(parents=True)
    manage.write_json(directory / "request.json", body)
    started = time.monotonic()
    first = None
    chunks = []
    events = []
    usage = None
    finish = None
    done = False
    request = urllib.request.Request(url + "/v1/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with HTTP.open(request, timeout=7200) as response, (directory / "response.sse").open("wb") as raw:
            for line in response:
                raw.write(line)
                raw.flush()
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    done = True
                    continue
                if not data:
                    continue
                event = json.loads(data)
                elapsed = time.monotonic() - started
                events.append({"elapsed_seconds": elapsed, "event": event})
                if event.get("usage"):
                    usage = event["usage"]
                for choice in event.get("choices", []):
                    text = choice.get("text", "")
                    if text:
                        if first is None:
                            first = elapsed
                        chunks.append(text)
                    finish = choice.get("finish_reason") or finish
    except urllib.error.HTTPError as error:
        (directory / "error.body").write_bytes(error.read())
        manage.write_json(directory / "error.json", {"http_status": error.code})
        raise
    result = {"text": "".join(chunks), "ttft_seconds": first, "elapsed_seconds": time.monotonic() - started,
              "usage": usage, "finish_reason": finish, "done_received": done,
              "timing_scope": "client-observed SSE; chunk timings are not per-token ITL"}
    manage.write_json(directory / "events.json", events)
    manage.write_json(directory / "result.json", result)
    return result


def cached(result: dict) -> int | None:
    usage = result.get("usage") or {}
    details = usage.get("prompt_tokens_details") or {}
    value = details.get("cached_tokens")
    return value if type(value) is int and value >= 0 else None


def endpoints(config: dict, name: str) -> tuple[str, str]:
    item = next(i for i in config["instances"] if i["name"] == name)
    host = "127.0.0.1" if item["bind_ip"] == "0.0.0.0" else item["bind_ip"]
    metrics = f"http://{host}:19181/metrics"
    inference = "http://127.0.0.1:19180" if config["backend"] == "dynamo-vllm" else f"http://{host}:19181"
    return inference, metrics


def pool_identity(items: list[dict]) -> dict:
    return {x["Config"]["Labels"]["com.docker.compose.service"]:
            {"id": x["Id"], "started_at": x["State"]["StartedAt"], "restart_count": x.get("RestartCount", 0)}
            for x in items if x["Config"]["Labels"]["com.docker.compose.service"] in ("master", "provider")}


def verdict(warm: list[dict], negative: list[dict], positive: list[dict], before: float | None,
            after: float | None, same_pool: bool, expected: str) -> dict:
    complete = all(x.get("done_received") and x.get("finish_reason") == "stop" and
                   re.search(expected, x.get("text", "")) for x in warm + negative + positive)
    usage_known = all(cached(x) is not None for x in negative + positive)
    observed = (len(warm) == len(negative) == len(positive) == 3 and complete and usage_known and
                all(cached(x) == 0 for x in negative) and all(cached(x) > 0 for x in positive) and
                before is not None and after is not None and before == 0 and after > before and same_pool)
    return {"status": "cross_instance_reuse_observed" if observed else "not_confirmed",
            "remote_load_bytes_delta": after - before if before is not None and after is not None else None,
            "negative_cached_tokens": [cached(x) for x in negative], "positive_cached_tokens": [cached(x) for x in positive],
            "output_marker_and_completion_checks": complete, "same_pool_processes": same_pool,
            "accuracy_scope": "provided expected-regex smoke check only; not a full accuracy evaluation",
            "production_acceptance": "not_tested"}


def check(run: Path, a: str, b: str, expected: str, repeat: int, max_tokens: int) -> Path:
    manifest = manage.load_run(run)
    config = manifest["config"]
    if a == b or repeat < 128 or max_tokens < 1:
        raise ValueError("A/B必须不同，前缀重复≥128，原输出预算必须为正")
    re.compile(expected)
    status = manage.action(run, "status")
    active = manage.active_instances(status["containers"], config)
    if set(active) != {a}:
        raise ValueError("诊断前只允许A运行，B及其他worker必须停止，保证请求归属")
    folder = run / "reuse-checks" / manage.fresh()
    folder.mkdir(parents=True)
    manage.write_json(folder / "contract.json", {"a": a, "b": b, "samples_per_case": 3,
        "concurrency": 1, "expected_regex": expected, "prefix_repeat": repeat, "max_tokens": max_tokens,
        "scope": "diagnostic_only; not standard 100000/768 or a production benchmark"})
    pool_before = pool_identity(status["containers"])
    if set(pool_before) != {"master", "provider"}:
        raise ValueError("独立共享池未完整登记")
    manage.write_json(folder / "pool.before.json", pool_before)
    prompts = []
    for _ in range(3):
        nonce = uuid.uuid4().hex
        prompts.append(nonce + "\n" + ("Shared prefix for CPU KV reuse.\n" * repeat) +
                       "\nTask: reply with exactly KSEO_KV_OK.\nAnswer:")
    a_url, a_metrics = endpoints(config, a)
    before_put = operation_bytes(get(a_metrics, folder / "a.before.prom"), "save_put")
    warm = []
    def payload(prompt):
        return {"model": config["model"]["served_name"], "prompt": prompt, "temperature": 0,
                "max_tokens": max_tokens, "stream": True, "stream_options": {"include_usage": True}}
    for index, prompt in enumerate(prompts):
        warm.append(send(a_url, payload(prompt), folder / f"a-warm-{index}"))
    deadline = time.monotonic() + 120
    stored = None
    while time.monotonic() < deadline:
        stored = operation_bytes(get(a_metrics, folder / "a.after.prom"), "save_put")
        if stored is not None and stored > (before_put if before_put is not None else 0):
            break
        time.sleep(1)
    if stored is None or stored <= (before_put if before_put is not None else 0):
        raise ValueError(f"未观察到A的Store写入；保留原件：{folder}")
    manage.action(run, "stop-instance", a)
    manage.action(run, "start-instance", b)
    b_url, b_metrics = endpoints(config, b)
    negative = []
    for index, prompt in enumerate(prompts):
        # A different first-block nonce guarantees a different hash chain.
        control = uuid.uuid4().hex + prompt[32:]
        negative.append(send(b_url, payload(control), folder / f"b-negative-{index}"))
    before_get = operation_bytes(get(b_metrics, folder / "b.before-shared.prom"), "load_get")
    positive = [send(b_url, payload(prompt), folder / f"b-shared-{i}") for i, prompt in enumerate(prompts)]
    after_get = operation_bytes(get(b_metrics, folder / "b.after-shared.prom"), "load_get")
    pool_after = pool_identity(manage.action(run, "status")["containers"])
    manage.write_json(folder / "pool.after.json", pool_after)
    result = verdict(warm, negative, positive, before_get, after_get, pool_before == pool_after, expected)
    result.update(a=a, b=b, backend=config["backend"], task_type="measured_diagnostic",
                  note="Only actual future requests can create measured evidence; CPU fixtures are synthetic.")
    manage.write_json(folder / "result.json", result)
    if result["status"] != "cross_instance_reuse_observed":
        raise ValueError(f"跨实例复用尚未确认，不能记为通过：{folder}")
    return folder


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--a", default="a")
    parser.add_argument("--b", default="b")
    parser.add_argument("--expected-regex", required=True)
    parser.add_argument("--prefix-repeat", type=int, default=1024)
    parser.add_argument("--max-tokens", type=int, default=768)
    args = parser.parse_args()
    try:
        print(check(args.run_dir.resolve(), args.a, args.b, args.expected_regex, args.prefix_repeat, args.max_tokens))
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
