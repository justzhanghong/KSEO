#!/usr/bin/env python3
"""Independently recompute acceptance facts from frozen request and metric evidence."""

import argparse
from base64 import b64decode
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
from pathlib import Path
from re import compile
from statistics import mean, quantiles

METRIC = compile(r"^([^\s{]+)(?:\{[^\n]*\})?\s+([-+0-9.eE]+)(?:\s+\d+)?$")
BUCKET_BOUND = compile(r'(?:\{|,)le="([^"]+)"')
REQUESTS_METRICS = {
    "vllm:request_success_total",
    "vllm:generation_tokens_total",
    "vllm:prompt_tokens_total",
    "vllm:spec_decode_num_draft_tokens_total",
    "vllm:spec_decode_num_accepted_tokens_total",
    "vllm:external_prefix_cache_hits_total",
}


def read_rows(path):
    with path.open() as stream:
        return [json.loads(line) for line in stream if line.strip()]


def counters(path):
    result = defaultdict(float)
    for line in path.read_text().splitlines():
        match = METRIC.fullmatch(line)
        if match and match[1] in REQUESTS_METRICS:
            result[match[1]] += float(match[2])
    return dict(result)


def observed_workers(before, after):
    evidence = {}
    for role in ("worker-a", "worker-b"):
        opening = counters(before / (role + ".prom"))
        closing = counters(after / (role + ".prom"))
        evidence[role] = {name: closing[name] - opening.get(name, 0) for name in closing}
    return evidence


def latency_stats(samples):
    if not samples:
        return None
    percentiles = quantiles(samples, n=100, method="inclusive") if len(samples) > 1 else samples * 99
    return {"mean": mean(samples), "p50": percentiles[49], "p90": percentiles[89], "p99": percentiles[98],
            "max": max(samples), "samples": len(samples)}


def histogram_samples(directory, sources, family):
    values = defaultdict(float)
    for source in sources:
        with (directory / f"{source}.prom").open() as stream:
            for line in stream:
                match = METRIC.fullmatch(line.rstrip())
                if not match:
                    continue
                name, value = match.groups()
                if name == f"{family}_sum":
                    values["sum"] += float(value)
                elif name == f"{family}_count":
                    values["count"] += float(value)
                elif name == f"{family}_bucket":
                    bound = BUCKET_BOUND.search(line)
                    if bound:
                        values[float(bound[1])] += float(value)
    return values


def histogram_delta(before, after, sources, family):
    opening = histogram_samples(before, sources, family)
    closing = histogram_samples(after, sources, family)
    delta = {key: closing[key] - opening[key] for key in closing}
    count = delta.get("count", 0.0)
    if not count or any(value < 0 for value in delta.values()):
        return None
    buckets = sorted((key, value) for key, value in delta.items() if isinstance(key, float))
    target, prior_count, prior_upper = 0.9 * count, 0.0, 0.0
    p90 = None
    for upper, cumulative in buckets:
        if cumulative >= target:
            if upper != float("inf") and cumulative > prior_count:
                p90 = prior_upper + (upper - prior_upper) * (target - prior_count) / (cumulative - prior_count)
            break
        prior_upper, prior_count = upper, cumulative
    return {"samples": int(count), "mean_seconds": delta["sum"] / count, "p90_seconds": p90}


def audit_performance(root):
    report = json.loads((root / "summary.json").read_text())
    contract = report["contract"]
    rows = read_rows(root / "requests.jsonl")
    ids = {row["id"] for row in rows}
    assert len(ids) == len(rows) == report["requests_started"]
    assert report["concurrency"] in contract["required_concurrencies_in_order"]
    window = contract["formal_window_seconds"]
    assert window == 900 and report["duration_s"] == window
    assert all(0 <= row["start_s"] < window + 0.1 and row["end_s"] >= row["start_s"] for row in rows)
    raw_count = 0
    with gzip.open(root / "sse.jsonl.gz", "rt", encoding="utf-8") as stream:
        for line in stream:
            raw = json.loads(line)
            if raw["id"] not in ids:
                raise ValueError(f"Unmatched raw SSE row {raw['id']}")
            raw_count += 1
            ids.remove(raw["id"])
    assert not ids and raw_count == len(rows)
    valid = []
    for row in rows:
        usage = row.get("usage") or {}
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        if (row.get("http_status") == 200 and row["terminal"] and not row.get("error")
                and row["first_s"] is not None and usage.get("prompt_tokens") == 100000
                and usage.get("completion_tokens") == 768 and isinstance(cached, int) and 0 <= cached <= 100000):
            assert row["start_s"] <= row["first_s"] <= row["end_s"]
            valid.append((row, cached))
    success = len(valid) / len(rows)
    ratio = sum(cached for _, cached in valid) / (100000 * len(valid)) if valid else None
    ttft = mean(row["first_s"] - row["start_s"] for row, _ in valid) if valid else None
    tpot = mean((row["end_s"] - row["first_s"]) / 767 for row, _ in valid) if valid else None
    completions = sum(row["end_s"] <= window for row, _ in valid)
    tpgs = completions * (100000 + 768) / (window * contract["gpu_count"])
    assert len(valid) == report["successful_fixed_shape"] and completions == report["completed_within_window"]
    assert abs(tpgs - report["window_total_tpgs"]) < 1e-7
    if valid:
        assert abs(ttft - report["ttft_s"]["mean"]) < 1e-8
        assert abs(tpot - report["tpot_s"]["mean"]) < 1e-8
        assert abs(ratio - report["actual_cache_ratio"]) < 1e-8
    per_worker = observed_workers(root / "window-before", root / "window-after")
    return {
        "scope": "performance", "concurrency": report["concurrency"], "started": len(rows),
        "fixed_shape_success": len(valid), "success_ratio": success, "actual_cache_ratio": ratio,
        "mean_ttft_s": ttft, "mean_tpot_s": tpot, "total_tpgs": tpgs,
        "workers_metric_delta": per_worker,
        "both_workers_generated": all(
            delta.get("vllm:generation_tokens_total", 0) > 0 for delta in per_worker.values()
        ),
        "both_workers_dspark_activity": all(
            delta.get("vllm:spec_decode_num_draft_tokens_total", 0) > 0
            and delta.get("vllm:spec_decode_num_accepted_tokens_total", 0) > 0
            for delta in per_worker.values()
        ),
    }


def audit_replay(root, source):
    report = json.loads((root / "summary.json").read_text())
    contract = json.loads((root / "contract.json").read_text())
    rows = read_rows(root / "requests.jsonl")
    unsent = json.loads((root / "unsent.json").read_text())
    profiles = {}
    with gzip.open(source, "rt", encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                row = json.loads(line)
                profiles[row["id"]] = row
    universe = set(profiles)
    sent = {row["id"] for row in rows}
    assert len(sent) == len(rows) == report["sent"]
    distinct = {row["source_id"] for row in rows}
    assert len(distinct) == report["distinct_source_rows_sent"]
    assert len(unsent) == len(set(unsent)) == report["not_sent"]
    assert distinct.isdisjoint(unsent) and distinct | set(unsent) == universe
    assert len(universe) == 46848
    assert all(row["id"] == f'{row["cohort"]}:{row["source_id"]}' for row in rows)
    hour = defaultdict(Counter)
    hourly_ttft = defaultdict(list)
    hourly_tpot = defaultdict(list)
    last_dispatch = {}
    bins = {"prompt": Counter(), "output": Counter()}
    wire_timeline = []
    approximate_inputs = Counter()
    output_gaps = []
    for row in sorted(rows, key=lambda item: item["dispatch_index"]):
        assert 0 <= row["started_s"] < 10801 and row["ended_s"] >= row["started_s"]
        profile = profiles[row["source_id"]]
        assert row["session"] == profile["session"] and row["source_scheduled_s"] == profile["replay_offset_seconds"]
        session = (row["cohort"], row["session"])
        if session in last_dispatch:
            predecessor = last_dispatch[session]
            assert predecessor["source_scheduled_s"] <= row["source_scheduled_s"]
            assert predecessor["ended_s"] <= row["started_s"]
        last_dispatch[session] = row
        wire_timeline.extend(((row["started_s"], 1), (row["ended_s"], -1)))
        hour_number = int(row["started_s"] // 3600) + 1
        hour[hour_number][row["status"]] += 1
        if "error_body_base64" in row:
            error = b64decode(row["error_body_base64"], validate=True)
            assert len(error) == row["error_body_bytes"] and sha256(error).hexdigest() == row["error_body_sha256"]
        if row["status"] == "success":
            assert row["input_tokens"] >= row["cache_read_tokens"] >= 0
            assert row["output_tokens"] > 0 and row["stop_event"]
            bins["prompt"][row["input_tokens"] // 16384] += 1
            bins["output"][row["output_tokens"] // 16384] += 1
            approximate_inputs[row["input_tokens"] - row["source_input_target"]] += 1
            if row["first_s"] is not None:
                hourly_ttft[hour_number].append(row["first_s"] - row["started_s"])
                if row["output_tokens"] >= 2:
                    hourly_tpot[hour_number].append((row["ended_s"] - row["first_s"]) / (row["output_tokens"] - 1))
        if row.get("max_sse_gap_s") is not None:
            output_gaps.append((row["max_sse_gap_s"], row["id"], row["started_s"], row["ended_s"]))
    active = peak = 0
    occupied_seconds = previous_s = 0
    for at, change in sorted(wire_timeline):
        clipped = min(at, contract["duration_seconds"])
        occupied_seconds += (clipped - previous_s) * active
        previous_s = clipped
        active += change
        peak = max(peak, active)
    assert contract["concurrency_cap"] == 140 and contract["closed_loop"] is True
    assert active == 0 and peak <= report["peak_requests_on_wire"] <= contract["concurrency_cap"]
    native = sorted((root / "metrics").glob("*/observation.json"))
    timestamps = [json.loads(path.read_text())["relative_s"] for path in native]
    workers = observed_workers(native[0].parent, native[-1].parent) if native else {}
    native_latency = {}
    if native:
        opening, ending = native[0].parent, native[-1].parent
        native_latency["worker_tpot"] = histogram_delta(
            opening, ending, ("worker-a", "worker-b"), "vllm:request_time_per_output_token_seconds"
        )
        native_latency["frontend_ttft"] = histogram_delta(
            opening, ending, ("frontend",), "dynamo_frontend_time_to_first_token_seconds"
        )
    before = set((root.parent / "containers-before").read_text().splitlines())
    after = set((root.parent / "containers-after").read_text().splitlines())
    resource_lines = (root.parent / "resources.log").read_text().splitlines()
    states = {line for line in resource_lines if line.startswith("/dsv41-")}
    memory_kib = [int(line.split()[1]) for line in resource_lines if line.startswith("MemAvailable:")]
    runtime_states = before | after | states
    stable = bool(states) and len(before) == 7 and before == after and states == before and all(
        " running false " in line for line in runtime_states
    )
    evidence_size = len(rows)
    return {
        "scope": "replay", "source_archive_sha256": sha256(source.read_bytes()).hexdigest(),
        "all_accounted_for": True, "rows": evidence_size, "dispatched_by_hour": dict(hour),
        "distinct_source_rows_sent": len(distinct), "cohorts_admitted": report["cohorts_admitted"],
        "all_sent_success_by_hour": {key: counts.get("success", 0) / sum(counts.values())
                                     for key, counts in hour.items()},
        "hourly_ttft_s": {key: latency_stats(hourly_ttft[key]) for key in hour},
        "hourly_tpot_s": {key: latency_stats(hourly_tpot[key]) for key in hour},
        "per_request_maximum_sse_gap_s": latency_stats([gap[0] for gap in output_gaps]),
        "requests_with_sse_gap_over_30_s": sum(gap[0] > 30 for gap in output_gaps),
        "largest_sse_gaps": [dict(seconds=gap, id=request_id, started_s=start, ended_s=end)
                             for gap, request_id, start, end in sorted(output_gaps, reverse=True)[:10]],
        "peak_requests_on_wire": peak,
        "mean_requests_on_wire_during_window": occupied_seconds / contract["duration_seconds"],
        "actual_minus_target_prompt_token_counts": approximate_inputs,
        "token_bin_width": 16384, "token_bins": bins,
        "status_counts": Counter(row["status"] for row in rows),
        "native_observations": len(native), "last_observation_s": max(timestamps, default=None),
        "max_native_observation_gap_s": max((b-a for a,b in zip(timestamps,timestamps[1:])), default=None),
        "workers_metric_delta": workers, "scheduler_errors": report["scheduler_errors"],
        "native_latency_histograms": native_latency,
        "containers_stable": stable, "container_states": sorted(runtime_states),
        "host_mem_available_kib_min": min(memory_kib, default=None),
        "host_mem_available_kib_max": max(memory_kib, default=None),
        "resource_samples": len(memory_kib),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["performance", "replay"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()
    if args.mode == "replay" and args.source is None:
        parser.error("replay 需冻结源画像")
    result = audit_performance(args.root) if args.mode == "performance" else audit_replay(args.root, args.source)
    (args.root / "independent-audit.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
