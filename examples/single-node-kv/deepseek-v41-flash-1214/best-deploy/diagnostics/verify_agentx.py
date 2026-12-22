#!/usr/bin/env python3
"""Independently verify one AgentX 1.0.14 point from its complete export."""
import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256 as hash_sha256
import json
from math import isclose, isfinite
from pathlib import Path
import re
from statistics import mean

DATASET = "semianalysis_cc_traces_weka_062126"
GPU_COUNT = 8
P90 = 0.90

WARMUP_BUDGET = re.compile(
    r"WARMUP count budget: ([\d,]+) additional requests per lane after ([\d,]+) mandatory snapshot primers"
)
PHASE_END = re.compile(
    r"Phase profiling \(profiling\) complete \| completed=([\d,]+), cancelled=([\d,]+), "
    r"errors=([\d,]+) \| .*?grace_period_timeout=(True|False)"
)


def value(metrics, key, unit, *, field="value"):
    entry = metrics.get(key)
    if entry is None:
        return None
    measured = entry.get(field)
    if entry["unit"] != unit or type(measured) not in (float, int) or not isfinite(measured) or measured < 0:
        raise ValueError(f"Unexpected {key} in AgentX export")
    return measured


def percentile(values, q):
    items = sorted(values)
    position = q * (len(items) - 1)
    lower = int(position)
    remainder = position - lower
    return items[lower] + remainder * (items[min(lower + 1, len(items) - 1)] - items[lower])


def distribution(values):
    return {"count": len(values), "mean": mean(values) if values else None,
            "p90": percentile(values, P90) if values else None}


def phase_logs(log, concurrency):
    warmup_count = warmup_primers = per_lane = None
    runner_phase = None
    for line in log.read_text(errors="replace").splitlines():
        if match := WARMUP_BUDGET.search(line):
            per_lane, warmup_primers = [int(item.replace(",", "")) for item in match.groups()]
            warmup_count = warmup_primers + concurrency * per_lane
        if match := PHASE_END.search(line):
            if runner_phase is not None:
                raise ValueError("Found several formal phases in a single attempt")
            numbers = [int(item.replace(",", "")) for item in match.groups()[:3]]
            runner_phase = dict(zip(("completed", "cancelled", "errors"), numbers, strict=True))
            runner_phase["grace_period_timeout"] = match[4] == "True"
    return {"planned_total": warmup_count, "snapshot_primers": warmup_primers, "additional_per_lane": per_lane,
            "profiling": runner_phase}


def records(path):
    counts = Counter()
    reasons = Counter()
    input_tokens = output_tokens = cached_tokens = 0
    ttft = []
    tpot = []
    itl = []
    seconds_per_token = []
    with path.open() as source:
        for line in source:
            row = json.loads(line)
            meta = row["metadata"]
            phase = meta["benchmark_phase"].casefold()
            if phase == "warmup":
                counts["warmup_exported"] += 1
                if row.get("error") or meta.get("was_cancelled"):
                    counts["warmup_exported_error"] += 1
                continue
            if phase != "profiling":
                continue
            counts["formal_exported"] += 1
            if meta.get("context_overflow_skip"):
                counts["context_overflow"] += 1
                continue
            start, end = meta.get("request_start_ns"), meta.get("request_end_ns")
            if not (type(start) is int and type(end) is int and 0 < start <= end):
                counts["missing_timestamps"] += 1
            if row.get("error") or meta.get("was_cancelled"):
                kind = (row.get("error") or {}).get("type") or "UnknownError"
                reasons[kind] += 1
                if meta.get("was_cancelled"):
                    counts["formal_cancelled_exported"] += 1
                elif "timeout" in kind.casefold():
                    counts["timeouts"] += 1
                else:
                    counts["other_errors"] += 1
                continue
            counts["formal_success"] += 1
            metrics = row["metrics"]
            prompt = value(metrics, "input_sequence_length", "tokens")
            completion = value(metrics, "output_sequence_length", "tokens")
            usage_prompt = value(metrics, "usage_prompt_tokens", "tokens")
            usage_output = value(metrics, "usage_completion_tokens", "tokens")
            cache = value(metrics, "usage_prompt_cache_read_tokens", "tokens")
            first = value(metrics, "time_to_first_token", "ms")
            latency = value(metrics, "request_latency", "ms")
            native_itl = value(metrics, "inter_token_latency", "ms")
            if prompt is None or completion is None or first is None or latency is None:
                counts["missing_performance_fields"] += 1
                continue
            if latency < first or completion != int(completion) or prompt != int(prompt):
                raise ValueError("Found nonphysical duration or nonintegral token count")
            if usage_prompt is not None and usage_output is not None:
                counts["final_usage_records"] += 1
                if (usage_prompt, usage_output) != (prompt, completion):
                    counts["final_usage_differs"] += 1
            if cache is not None:
                counts["cache_usage_records"] += 1
                cached_tokens += cache
            input_tokens += prompt
            output_tokens += completion
            ttft.append(first)
            if completion:
                seconds_per_token.append(latency / (1000 * completion))
            if completion >= 2:
                tpot.append((latency - first) / (completion - 1))
            if native_itl is not None:
                itl.append(native_itl)
    return counts, reasons, (input_tokens, output_tokens, cached_tokens), ttft, tpot, itl, seconds_per_token


def verify(attempt, concurrency):
    artifact = attempt / "aiperf_artifacts"
    profile_path = artifact / "profile_export_aiperf.json"
    records_path = artifact / "profile_export.jsonl"
    profile = json.loads(profile_path.read_text())
    phase, = [phase for phase in profile["input_config"]["phases"] if phase["name"] == "profiling"]
    phases = phase_logs(attempt / "agentx.log", concurrency)
    rollup = records(records_path)
    counts, reasons, (prompt, output, cache), ttft, tpot, itl, interactivity_ratios = rollup
    started = datetime.fromisoformat(profile["start_time"])
    ended = datetime.fromisoformat(profile["end_time"])
    export_window = (ended - started).total_seconds()
    if export_window < 900 or not interactivity_ratios:
        raise ValueError("Formal export window or interactivity records are incomplete")
    p90_ratio = percentile(interactivity_ratios, P90)
    total_tps = (prompt + output) / export_window
    aiperf_tps = value(profile, "total_token_throughput", "tokens/sec", field="avg")
    aiperf_interactivity = value(profile, "e2e_normalized_interactivity_p90", "tokens/sec/user", field="avg")
    overflow = value(profile, "context_overflow_count", "requests", field="avg") or 0
    workload = profile["metadata"]["dataset"]
    protocol = {
        "harness_version": profile["aiperf_version"] == "1.0.14",
        "dataset": workload["loader"] == DATASET and workload["num_dataset_entries"] == 393,
        "seed": profile["run_info"]["random_seed"] == 42,
        "formal_phase": phase["concurrency"] == concurrency and phase["duration"] == 900
            and phase["grace_period"] == 30,
        "trajectory_range": (phase["trajectory_start_min_ratio"], phase["trajectory_start_max_ratio"]) == (0.25, 0.75),
        "warmup": phase["warmup_requests_per_lane"] == phases["additional_per_lane"] == 10 and
            counts["warmup_exported"] == phases["planned_total"],
        "throughput_reconciled": aiperf_tps is not None and isclose(total_tps, aiperf_tps, rel_tol=1e-7),
        "interactivity_reconciled": aiperf_interactivity is not None and isclose(1 / p90_ratio, aiperf_interactivity, rel_tol=1e-7),
        "profile_not_cancelled": profile["was_cancelled"] is False,
        "submission_valid": profile["metadata"]["submission_valid"] is True,
        "timestamps_complete": counts["missing_timestamps"] == 0,
        "no_context_overflow": counts["context_overflow"] == overflow == 0,
        "performance_fields_complete": counts["missing_performance_fields"] == 0,
        "phase_log": phases["profiling"] is not None and phases["profiling"]["completed"] == counts["formal_exported"],
    }
    return {
        "status": "invalid" if not all(protocol.values()) or not ttft or not tpot else
            ("pass" if mean(ttft) <= 10_000 and mean(tpot) <= 50 else "fail"),
        "protocol": protocol, "concurrency": concurrency, "gpu_count": GPU_COUNT, "seed": 42,
        "nominal_duration_seconds": phase["duration"], "aiperf_export_window_seconds": export_window,
        "counts": dict(counts), "error_types": dict(reasons), "phases": phases,
        "tokens": {"input": prompt, "output": output, "cache_read": cache},
        "ttft_ms": distribution(ttft), "tpot_ms": distribution(tpot), "native_itl_ms": distribution(itl),
        "total_tpgs": total_tps / GPU_COUNT,
        "output_tps_per_gpu": output / export_window / GPU_COUNT,
        "p90_interactivity": 1 / p90_ratio,
        "profile_sha256": sha256(profile_path), "records_sha256": sha256(records_path),
    }


def sha256(path):
    digest = hash_sha256()
    with path.open("rb") as data:
        for chunk in iter(lambda: data.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", type=Path)
    parser.add_argument("--concurrency", type=int, required=True)
    args = parser.parse_args()
    result = verify(args.attempt, args.concurrency)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
