"""Reconcile existing Conditional PD router events with formal AgentX records."""
from collections import Counter, defaultdict
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
import json
from math import isclose
from pathlib import Path
import re
from statistics import mean
import subprocess

from verify_agentx import percentile, sha256, value

ANSI = re.compile(r"\x1b\[[0-9;]*m")
EVENT = "Conditional disagg routing to decode worker"
HEADER = re.compile(r'\bx_request_id="([^"\s]+)"')
FIELDS = re.compile(r"\b(worker_id|net_new_tokens|overlap_tokens)=(\d+)")
ISL_BOUNDS = (8_000, 32_000, 64_000, 96_000, 128_000, 256_000)
OSL_BOUNDS = (256, 768, 2_048, 8_192)
CACHE_BOUNDS = (.8, .95)


def formal_records(path):
    selected = {}
    with path.open() as source:
        for line in source:
            record = json.loads(line)
            meta = record["metadata"]
            if (meta["benchmark_phase"].casefold() != "profiling" or record.get("error")
                    or meta.get("was_cancelled") or meta.get("context_overflow_skip")):
                continue
            identity = meta.get("x_request_id")
            if not identity or identity in selected:
                raise ValueError("Missing or duplicate formal request identity")
            selected[identity] = record
    if not selected:
        raise ValueError("No successful formal AgentX requests")
    return selected


def capture_events(records, container, path):
    start = min(row["metadata"]["request_start_ns"] for row in records.values()) / 1e9
    stop = max(row["metadata"]["request_end_ns"] for row in records.values()) / 1e9
    since = (datetime.fromtimestamp(start, timezone.utc) - timedelta(seconds=1)).isoformat()
    until = (datetime.fromtimestamp(stop, timezone.utc) + timedelta(seconds=1)).isoformat()
    counts = Counter(event_lines=0, unparsed=0)
    incoming = path.with_suffix(".incoming")
    with incoming.open("x") as target:
        logs = subprocess.Popen(["docker", "logs", "--since", since, "--until", until,
                                 container], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace")
        for raw in logs.stdout:
            line = ANSI.sub("", raw)
            if EVENT not in line:
                continue
            counts["event_lines"] += 1
            header = HEADER.search(line)
            fields = dict(FIELDS.findall(line.split(EVENT, 1)[1]))
            if not header or set(fields) != {"worker_id", "net_new_tokens", "overlap_tokens"}:
                counts["unparsed"] += 1
                continue
            # Retain only request identifiers and numerical routing evidence on the node.
            target.write(json.dumps({"at": line.split(maxsplit=1)[0], "request_id": header[1], **fields}) + "\n")
    if logs.wait():
        raise RuntimeError("Docker log capture failed")
    incoming.rename(path)
    return {"since": since, "until": until, **counts}


def distribution(values):
    return {"count": len(values), "mean": mean(values), "p50": percentile(values, .5),
            "p90": percentile(values, .9), "p99": percentile(values, .99), "max": max(values)} if values else None


def request_stats(records):
    ttft, tpot = [], []
    prompt = output = cache = 0
    for row in records:
        metrics = row["metrics"]
        first = value(metrics, "time_to_first_token", "ms")
        latency = value(metrics, "request_latency", "ms")
        length = value(metrics, "input_sequence_length", "tokens")
        generated = value(metrics, "output_sequence_length", "tokens")
        reused = value(metrics, "usage_prompt_cache_read_tokens", "tokens")
        if None in (first, latency, length, generated, reused):
            raise ValueError("Formal request lacks performance or cache metrics")
        if latency < first or reused > length:
            raise ValueError("Nonphysical duration or cache usage")
        ttft.append(first)
        if generated >= 2:
            tpot.append((latency-first)/(generated-1))
        prompt += length
        output += generated
        cache += reused
    return {"requests": len(records), "ttft_ms": distribution(ttft), "tpot_ms": distribution(tpot),
            "prompt_tokens": prompt, "output_tokens": output, "cache_read_tokens": cache,
            "cache_read_fraction": cache/prompt if prompt else None}


def split_routes(records, events_path):
    routes = defaultdict(list)
    with events_path.open() as source:
        for line in source:
            row = json.loads(line)
            routes[row["request_id"]].append(row)
    local = []
    unmatched = []
    duplicate_local = 0
    for identity, row in records.items():
        events = routes.get(identity, [])
        if not events:
            unmatched.append(row)
            continue
        if len(events) != 1:
            duplicate_local += 1
            continue
        local.append((row, events[0]))
    return local, unmatched, duplicate_local


def reconcile(records, events_path, absolute_isl_threshold):
    local, unmatched, duplicate_local = split_routes(records, events_path)
    net_new = [int(event["net_new_tokens"]) for _, event in local]
    overlap = [int(event["overlap_tokens"]) for _, event in local]
    by_worker = Counter(event["worker_id"] for _, event in local)
    return {"formal_requests": len(records), "local": request_stats([row for row, _ in local]),
            "without_local_route_event": request_stats(unmatched), "ambiguous_local_requests": duplicate_local,
            "local_fraction": len(local)/len(records),
            "local_by_worker": dict(by_worker), "local_net_new_tokens": distribution(net_new),
            "local_overlap_tokens": distribution(overlap),
            "local_at_or_above_absolute_isl_threshold": sum(n >= absolute_isl_threshold for n in net_new),
            "absolute_isl_threshold": absolute_isl_threshold,
            "interpretation": "The local path is directly matched by request id. The complement is consistent with remote prefill only when frontend log coverage and phase totals are verified."}


def stratum(record):
    metrics = record["metrics"]
    prompt = value(metrics, "input_sequence_length", "tokens")
    output = value(metrics, "output_sequence_length", "tokens")
    reused = value(metrics, "usage_prompt_cache_read_tokens", "tokens")
    if prompt is None or output is None or reused is None or prompt <= 0 or reused > prompt:
        raise ValueError("Invalid request stratum")
    return (bisect_right(ISL_BOUNDS, prompt), bisect_right(OSL_BOUNDS, output),
            bisect_right(CACHE_BOUNDS, reused/prompt))


def stratify(records, events_path):
    local, unmatched, duplicate_local = split_routes(records, events_path)
    if duplicate_local:
        raise ValueError("Cannot stratify ambiguous local requests")
    cohorts = {"local": defaultdict(list), "without_local_route_event": defaultdict(list)}
    for key, rows in (("local", [row for row, _ in local]), ("without_local_route_event", unmatched)):
        for row in rows:
            cohorts[key][stratum(row)].append(row)
    return {"isl_bounds": ISL_BOUNDS, "osl_bounds": OSL_BOUNDS, "cache_fraction_bounds": CACHE_BOUNDS,
            "cohorts": {key: {"/".join(map(str, bucket)): request_stats(rows) for bucket, rows in buckets.items()}
                        for key, buckets in cohorts.items()}}


def estimated_isl_strata(records, events_path, absolute_isl_threshold):
    """Compare the router estimate with the actual cache miss cost of local routes."""
    if absolute_isl_threshold < 1:
        raise ValueError("Positive absolute effective ISL threshold required")
    local, _, duplicate_local = split_routes(records, events_path)
    if duplicate_local:
        raise ValueError("Cannot stratify ambiguous local requests")
    bounds = sorted({max(1, absolute_isl_threshold // 2), absolute_isl_threshold})
    groups = defaultdict(list)
    for row, event in local:
        estimated = int(event["net_new_tokens"])
        groups[bisect_right(bounds, estimated)].append((row, estimated))
    cohorts = []
    for index, items in sorted(groups.items()):
        stats = request_stats([row for row, _ in items])
        stats.update(lower_inclusive=bounds[index - 1] if index else 0,
                     upper_exclusive=bounds[index] if index < len(bounds) else None,
                     absolute_isl_condition_excluded=index == len(bounds),
                     estimated_net_new_tokens=sum(estimated for _, estimated in items),
                     actual_uncached_tokens=stats["prompt_tokens"] - stats["cache_read_tokens"])
        cohorts.append(stats)
    return {"local_count": len(local), "absolute_isl_threshold": absolute_isl_threshold,
            "cohorts": cohorts,
            "interpretation": "Actual uncached tokens use formal request cache metrics. The router's logged raw overlap is not its weighted cache credit, so the ratio condition is not inferred."}


def audit(attempt, container):
    records_path = attempt / "aiperf_artifacts/profile_export.jsonl"
    records = formal_records(records_path)
    manifest = json.loads((attempt / "input-config.json").read_text())["manifest"]
    threshold = manifest["conditional_disaggregation"]["eff_isl_threshold"]
    events = attempt / "conditional-decode-routes.jsonl"
    if events.exists():
        raise FileExistsError("Route event evidence already exists. Use reconcile() to read it.")
    capture = capture_events(records, container, events)
    result = reconcile(records, events, threshold)
    result.update(capture=capture, events_sha256=sha256(events))
    return result


def verify_saved(attempt):
    record_path = attempt / "aiperf_artifacts/profile_export.jsonl"
    event_path = attempt / "conditional-decode-routes.jsonl"
    saved = json.loads((attempt / "conditional-route-audit.json").read_text())
    summary = json.loads((attempt / "summary.json").read_text())
    records = formal_records(record_path)
    result = reconcile(records, event_path, saved["absolute_isl_threshold"])
    groups = (result["local"], result["without_local_route_event"])

    def aggregate(metric):
        distributions = [group[metric] for group in groups if group[metric]]
        return sum(v["count"] * v["mean"] for v in distributions) / sum(v["count"] for v in distributions)

    checks = {
        "route_summary_reconciled": all(saved.get(k) == v for k, v in result.items()),
        "event_hash_verified": saved["events_sha256"] == sha256(event_path),
        "records_hash_verified": summary["records_sha256"] == sha256(record_path),
        "counts_reconciled": result["formal_requests"] == summary["counts"]["formal_success"] == sum(g["requests"] for g in groups),
        "tokens_reconciled": all(sum(g[metric] for g in groups) == summary["tokens"][key]
                                 for metric, key in (("prompt_tokens", "input"), ("output_tokens", "output"), ("cache_read_tokens", "cache_read"))),
        "ttft_reconciled": isclose(aggregate("ttft_ms"), summary["ttft_ms"]["mean"], rel_tol=1e-10),
        "tpot_reconciled": isclose(aggregate("tpot_ms"), summary["tpot_ms"]["mean"], rel_tol=1e-10),
        "parsed_events": saved["capture"].get("unparsed", 0) == 0,
        "unique_local_routes": result["ambiguous_local_requests"] == 0,
    }
    return {"passed": all(checks.values()), **checks}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", type=Path)
    parser.add_argument("container", nargs="?")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify", action="store_true")
    modes.add_argument("--estimated-isl", action="store_true",
                       help="从通过复核的实际旁路事件统计估算有效 ISL 与真实未命中 tokens")
    args = parser.parse_args()
    if args.verify:
        result = verify_saved(args.attempt)
    elif args.estimated_isl:
        verified = verify_saved(args.attempt)
        if not verified["passed"]:
            raise ValueError("Existing route evidence did not pass verification")
        saved = json.loads((args.attempt / "conditional-route-audit.json").read_text())
        records = formal_records(args.attempt / "aiperf_artifacts/profile_export.jsonl")
        result = estimated_isl_strata(records, args.attempt / "conditional-decode-routes.jsonl",
                                      saved["absolute_isl_threshold"])
    else:
        if not args.container:
            parser.error("container is required for initial route log capture")
        result = audit(args.attempt, args.container)
    print(json.dumps(result, indent=2, allow_nan=False))
