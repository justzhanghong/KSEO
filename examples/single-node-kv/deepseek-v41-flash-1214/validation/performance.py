#!/usr/bin/env python3
"""Measure a 100k / 768 / 95% cache point on the complete two-instance endpoint."""

import argparse
from collections import Counter
import asyncio
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import itertools
import json
from pathlib import Path
import re
from statistics import mean
from time import monotonic
from uuid import uuid4

import httpx
from tokenizers import Tokenizer

from api_probe import MODEL

METRICS = {
    "frontend": "http://127.0.0.1:19182/metrics",
    "worker-a": "http://127.0.0.1:19181/metrics",
    "worker-b": "http://127.0.0.1:19183/metrics",
    "mooncake": "http://127.0.0.1:19184/metrics",
}
RDMA_HCAS = ("mlx5_bond_0", "mlx5_bond_4")
PREFIX_TOKEN = " notebook"
SUFFIX_TOKEN = " record"
INSTRUCTION = "\nWrite continuously and in English. Invent distinct, short numbered descriptions of scientific research. Begin now."
SHARED_HEADER = "Source material follows. Keep this material unchanged when comparing records below.\n"


def now():
    return datetime.now(timezone.utc).isoformat()


def worker_ids(metrics):
    labels = re.findall(r'worker_id="([0-9a-f]+)"', metrics)
    if not labels:
        raise RuntimeError("指标中缺少可用于定向探针的 worker ID")
    label = Counter(labels).most_common(1)[0][0]
    return str(int(label, 16))


def payload(text, salt, *, limit, stream):
    body = {
        "model": MODEL,
        "messages": [{"role": "user", "content": text}],
        "max_tokens": limit, "temperature": 1.0, "top_p": 1.0,
        "stream": stream, "chat_template_kwargs": {"thinking": False},
        "nvext": {"cache_salt": salt},
    }
    if stream:
        body.update({
            "min_tokens": limit, "ignore_eos": True,
            "stream_options": {"include_usage": True},
        })
    return body


def cache_read(usage):
    details = usage.get("prompt_tokens_details")
    if details is None:
        return None
    return details.get("cached_tokens")


def record_marker(sequence):
    return f"\nCurrent record `{sequence:012d}`:"


def full_text(prefix, suffix_count, sequence, tokenizer):
    marker = record_marker(sequence)
    reference = tokenizer.encode(record_marker(0), add_special_tokens=False).ids
    actual = tokenizer.encode(marker, add_special_tokens=False).ids
    length = suffix_count + len(reference) - len(actual)
    return prefix + marker + SUFFIX_TOKEN * length + INSTRUCTION


async def scrape(client, paths=METRICS):
    async def fetch(name, url):
        try:
            response = await client.get(url, timeout=10)
            response.raise_for_status()
            return name, response.text
        except httpx.HTTPError as error:
            return name, f"# scrape_error {error!s}\n"

    return dict(await asyncio.gather(*(fetch(name, url) for name, url in paths.items())))


def save_scrapes(out, snapshots):
    for name, content in snapshots.items():
        (out / f"{name}.prom").write_text(content)


def rdma_counters():
    values = {}
    for device in RDMA_HCAS:
        counters = Path(f"/sys/class/infiniband/{device}/ports/1/counters")
        for name in ("port_rcv_data", "port_xmit_data", "port_rcv_packets", "port_xmit_packets"):
            path = counters / name
            try:
                values[f"{device}.{name}"] = int(path.read_text())
            except (OSError, ValueError):
                continue
    return values


async def short_request(client, path, text, salt, worker=None):
    headers = {"x-request-id": f"warm-{uuid4().hex}"}
    if worker:
        headers["x-dynamo-worker-instance-id"] = worker
    begin = monotonic()
    response = await client.post(path, json=payload(text, salt, limit=1, stream=False), headers=headers)
    report = {
        "request_headers": headers, "status": response.status_code,
        "elapsed_seconds": monotonic() - begin, "response": response.json(),
    }
    response.raise_for_status()
    return report


async def warm_and_calibrate(client, path, contract, tokenizer, out, snapshots):
    for token in [PREFIX_TOKEN, SUFFIX_TOKEN]:
        assert len(tokenizer.encode(token, add_special_tokens=False).ids) == 1, token
    target = contract["input_tokens"]
    target_cached = round(target * contract["target_token_weighted_cache_hit_ratio"])
    salt = "dsv41-perf-" + uuid4().hex
    prefix = SHARED_HEADER + PREFIX_TOKEN * (target_cached - 38)
    suffix = target - target_cached
    probe_salt = salt + "-calibration"
    calibration = []
    for _ in range(5):
        record = await short_request(client, path, full_text(prefix, suffix, 0, tokenizer), probe_salt)
        calibration.append(record)
        actual = record["response"]["usage"]["prompt_tokens"]
        if actual == target:
            break
        suffix += target - actual
    if actual != target:
        raise RuntimeError(f"无法校准完整输入 tokens: {actual}")

    a = worker_ids(snapshots["worker-a"])
    b = worker_ids(snapshots["worker-b"])
    if a == b:
        raise RuntimeError("两个实例指标暴露了相同 worker ID")
    warm = []
    for name, text, worker in (
        ("a-store", prefix + "\nReturn the word ready.", a),
        ("b-fetch", full_text(prefix, suffix, 1, tokenizer), b),
        ("default-route", full_text(prefix, suffix, 2, tokenizer), None),
    ):
        before = await scrape(client)
        rdma_before = rdma_counters()
        record = await short_request(client, path, text, salt, worker)
        await asyncio.sleep(1)
        rdma_after = rdma_counters()
        after = await scrape(client)
        for phase, metrics in (("before", before), ("after", after)):
            location = out / f"{name}-{phase}"
            location.mkdir()
            save_scrapes(location, metrics)
        record.update(case=name, rdma_before=rdma_before, rdma_after=rdma_after)
        warm.append(record)
    metadata = {
        "cache_salt": salt, "prefix_sha256": sha256(prefix.encode()).hexdigest(),
        "prefix_content_tokens": len(tokenizer.encode(prefix, add_special_tokens=False).ids),
        "suffix_repetitions": suffix, "warmup": warm, "calibration": calibration,
        "worker_ids": {"a": a, "b": b},
    }
    (out / "warmup.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
    warm_usage = [record["response"]["usage"] for record in warm[1:]]
    tolerance = 512 / target
    for usage in warm_usage:
        cached = cache_read(usage)
        if usage["prompt_tokens"] != target or not isinstance(cached, int) or abs(
            cached / target - contract["target_token_weighted_cache_hit_ratio"]
        ) > tolerance:
            raise RuntimeError(f"预热缓存或完整输入不符合冻结形状: {usage!r}")
    metadata["warmup_cache_tolerance_tokens"] = 512
    return prefix, suffix, salt, metadata


async def sse_lines(response):
    # Split Dynamo's wire frames on LF, preserving Unicode line separators inside JSON values.
    pending = bytearray()
    async for chunk in response.aiter_bytes():
        parts = chunk.split(b"\n")
        pending.extend(parts[0])
        if len(parts) > 1:
            yield bytes(pending).removesuffix(b"\r")
            for part in parts[1:-1]:
                yield part.removesuffix(b"\r")
            pending = bytearray(parts[-1])
    if pending:
        yield bytes(pending).removesuffix(b"\r")


async def stream_once(client, path, body, request_id, origin, raw):
    started = monotonic()
    record = {"id": request_id, "start_s": started - origin, "first_s": None, "usage": None, "terminal": False}
    last_event = None
    event_gaps = []
    streamed_events = []
    try:
        async with client.stream("POST", path, json=body, headers={"x-request-id": request_id}) as response:
            record["http_status"] = response.status_code
            if response.status_code != 200:
                record["error_body"] = (await response.aread()).decode(errors="replace")[:4000]
            else:
                async for line in sse_lines(response):
                    if not line.startswith(b"data: "):
                        continue
                    received = monotonic()
                    event = line[6:].decode("utf-8")
                    streamed_events.append([received - origin, event])
                    if event == "[DONE]":
                        record["terminal"] = True
                        continue
                    frame = json.loads(event)
                    if "error" in frame:
                        record["error"] = frame["error"]
                        continue
                    if frame.get("usage"):
                        record["usage"] = frame["usage"]
                    for choice in frame.get("choices", []):
                        delta = choice.get("delta", {})
                        if any(delta.get(field) for field in ("content", "reasoning_content", "tool_calls")):
                            if record["first_s"] is None:
                                record["first_s"] = received - origin
                            if last_event is not None:
                                event_gaps.append(received - last_event)
                            last_event = received
                        if choice.get("finish_reason"):
                            record["finish_reason"] = choice["finish_reason"]
    except (httpx.HTTPError, ValueError) as error:
        record["error"] = f"{type(error).__name__}: {error}"
    record["end_s"] = monotonic() - origin
    record["max_sse_output_gap_s"] = max(event_gaps, default=None)
    record["sse_output_gaps"] = event_gaps
    raw.write(json.dumps({"id": request_id, "events": streamed_events}, ensure_ascii=False) + "\n")
    return record


def statistics(values):
    if not values:
        return None
    ordered = sorted(values)

    def percentile(p):
        index = (len(ordered) - 1) * p
        base = int(index)
        weight = index - base
        return ordered[base] + weight * (ordered[min(base + 1, len(ordered) - 1)] - ordered[base])

    return {"mean": mean(ordered), "p50": percentile(0.5), "p90": percentile(0.9), "p99": percentile(0.99)}


def summarize(rows, contract, duration):
    successful = []
    http_ok = 0
    for row in rows:
        if row.get("http_status") != 200 or not row["terminal"] or "error" in row or row["first_s"] is None:
            continue
        http_ok += 1
        usage = row["usage"]
        if not usage or usage["prompt_tokens"] != contract["input_tokens"]:
            continue
        if usage["completion_tokens"] != contract["actual_output_tokens"]:
            continue
        cached = cache_read(usage)
        if type(cached) is int and 0 <= cached <= usage["prompt_tokens"]:
            successful.append(row)
    in_window = [row for row in successful if row["end_s"] <= duration]
    total_output = sum(row["usage"]["completion_tokens"] for row in in_window)
    total_input = sum(row["usage"]["prompt_tokens"] for row in in_window)
    total_cached = sum(cache_read(row["usage"]) for row in successful)
    all_input = sum(row["usage"]["prompt_tokens"] for row in successful)
    return {
        "requests_started": len(rows), "successful_fixed_shape": len(successful),
        "http_and_sse_success": http_ok, "completed_within_window": len(in_window),
        "completed_after_window": len(rows) - sum(row["end_s"] <= duration for row in rows),
        "actual_cache_ratio": total_cached / all_input if all_input else None,
        "fixed_shape_success_ratio": len(successful) / len(rows) if rows else None,
        "window_tokens_in": total_input, "window_tokens_out": total_output,
        "window_total_tpgs": (total_input + total_output) / duration / contract["gpu_count"],
        "window_output_tpgs": total_output / duration / contract["gpu_count"],
        "ttft_s": statistics([row["first_s"] - row["start_s"] for row in successful]),
        "tpot_s": statistics([
            (row["end_s"] - row["first_s"]) / (row["usage"]["completion_tokens"] - 1) for row in successful
        ]),
        "sse_output_gap_s": statistics(list(itertools.chain.from_iterable(row["sse_output_gaps"] for row in successful))),
        "max_sse_gap_s": max((row["max_sse_output_gap_s"] or 0 for row in successful), default=None),
    }


async def execute(args):
    contract = json.loads(args.contract.read_text())
    if args.concurrency not in contract["required_concurrencies_in_order"]:
        raise ValueError(f"并发档不在本次冻结任务范围内: {args.concurrency}")
    args.out.mkdir(parents=True, exist_ok=False)
    path = args.base + "/v1/chat/completions"
    connection_limits = httpx.Limits(max_connections=args.concurrency + 12, max_keepalive_connections=args.concurrency + 12)
    timeout = httpx.Timeout(300.0, connect=10.0, pool=10.0)
    async with httpx.AsyncClient(limits=connection_limits, timeout=timeout, trust_env=False) as client:
        tokenizer = Tokenizer.from_file(str(args.model / "tokenizer.json"))
        beginning = await scrape(client)
        setup = args.out / "prewarm-metrics"
        setup.mkdir()
        save_scrapes(setup, beginning)
        prefix, suffix, salt, metadata = await warm_and_calibrate(client, path, contract, tokenizer, args.out, beginning)
        before = args.out / "window-before"
        before.mkdir()
        save_scrapes(before, await scrape(client))

        if args.preflight_only:
            return
        duration = contract["formal_window_seconds"]
        started = now()
        origin = monotonic()
        deadline = origin + duration
        ids = itertools.count(100)
        rows = []
        closing = asyncio.Event()
        metrics = args.out / "timeline"
        metrics.mkdir()
        raw_path = args.out / "sse.jsonl.gz"
        with gzip.open(raw_path, "wt", compresslevel=3, encoding="utf-8") as raw, (args.out / "requests.jsonl").open("w") as receipt:
            async def sender():
                while monotonic() < deadline:
                    sequence = next(ids)
                    body = payload(full_text(prefix, suffix, sequence, tokenizer), salt,
                                   limit=contract["actual_output_tokens"], stream=True)
                    row = await stream_once(client, path, body, salt + f"-{sequence}", origin, raw)
                    rows.append(row)
                    receipt.write(json.dumps(row, ensure_ascii=False) + "\n")
                    receipt.flush()

            async def observe():
                index = 0
                while not closing.is_set():
                    sequence_dir = metrics / f"{index:05d}"
                    sequence_dir.mkdir()
                    snap = await scrape(client)
                    save_scrapes(sequence_dir, snap)
                    (sequence_dir / "time.json").write_text(json.dumps({"utc": now(), "relative_s": monotonic() - origin}) + "\n")
                    index += 1
                    try:
                        await asyncio.wait_for(closing.wait(), timeout=15)
                    except TimeoutError:
                        pass

            monitor = asyncio.create_task(observe())
            await asyncio.gather(*(sender() for _ in range(args.concurrency)))
            closing.set()
            await monitor
        after = args.out / "window-after"
        after.mkdir()
        save_scrapes(after, await scrape(client))

    summary = summarize(rows, contract, duration)
    ratio = summary["actual_cache_ratio"]
    success = summary["fixed_shape_success_ratio"]
    summary["acceptance"] = {
        "cache_ratio_in_block_alignment_tolerance": ratio is not None and abs(
            ratio - contract["target_token_weighted_cache_hit_ratio"]
        ) <= 512 / contract["input_tokens"],
        "success_ratio": success is not None and success >= contract["minimum_success_ratio"],
        "mean_ttft": summary["ttft_s"] is not None and summary["ttft_s"]["mean"] <= contract["mean_ttft_limit_seconds"],
        "mean_tpot": summary["tpot_s"] is not None and summary["tpot_s"]["mean"] <= contract["mean_tpot_limit_seconds"],
    }
    raw_checksum = sha256()
    with raw_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            raw_checksum.update(chunk)
    summary.update({
        "case": started, "completed_utc": now(), "concurrency": args.concurrency,
        "duration_s": duration, "elapsed_with_drain_s": monotonic() - origin,
        "contract": contract, "worker_ids": metadata["worker_ids"],
        "raw_sse_sha256": raw_checksum.hexdigest(),
    })
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:19182")
    parser.add_argument("--model", type=Path, default=Path("/model"))
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, required=True)
    parser.add_argument("--preflight-only", action="store_true")
    args = parser.parse_args()
    if args.concurrency < 1:
        parser.error("并发须为正整数")
    asyncio.run(execute(args))


if __name__ == "__main__":
    main()
