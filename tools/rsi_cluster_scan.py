"""Audit one gateway's 100K sweep. Inputs are per-request gateway observations."""
import argparse
import json
import math
from collections import Counter
from pathlib import Path


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def validate_point(point, profile):
    require(type(profile["input"]) is int and profile["input"] == 100000, "input contract")
    require(type(profile["output"]) is int and profile["output"] > 1, "output contract")
    concurrency = point["concurrency"]
    require(type(concurrency) is int and concurrency > 0, "bad concurrency")
    require(point["scope"] == "cluster" and point["gateway"] == profile["gateway"], "gateway")
    require(point["topology"] == profile["topology"] and point["workload"] == profile["workload"],
            "configuration drift")
    require(isinstance(profile["instances"], list) and all(isinstance(n, str) and n for n in profile["instances"]),
            "instance roster")
    members = set(profile["instances"])
    require(members and len(members) == len(profile["instances"]), "invalid inventory")
    require(isinstance(point["cold_members"], list) and len(point["cold_members"]) == len(members) and set(point["cold_members"]) == members
            and point["shared_cache_reset"] is True, "cold start proof")
    start, stop = point["start_ns"], point["stop_ns"]
    require(type(start) is int and type(stop) is int and 0 < start < stop and
            stop - start == 1200 * 10**9, "measurement interval")
    events, ratios, distribution, ids = [], [], Counter(), set()
    first_ms, tpot_ms = [], []
    generated = 0
    errors = Counter()
    for row in point["requests"]:
        require(type(row["id"]) is str and row["id"] not in ids and row["id"], "duplicate request")
        ids.add(row["id"])
        require(row["gateway"] == profile["gateway"] and row["instance"] in members, "route")
        require(type(row["input"]) is int and row["input"] == 100000, "truncated prompt")
        begin, end = row["sent_ns"], row["end_ns"]
        require(type(begin) is int and type(end) is int and start <= begin < stop and begin < end,
                "request window")
        events.extend([(begin, 1), (min(stop, end), -1)])
        distribution[row["instance"]] += 1
        require(type(row["status"]) is str and row["status"], "missing status")
        if row["status"] != "ok":
            errors[row["status"]] += 1
            continue
        require(type(row["cached"]) is int and 0 <= row["cached"] <= row["input"], "cache usage")
        require(row["cached"] == 0, "cold profile recorded a cache hit")
        require(type(row["output"]) is int and row["output"] == profile["output"], "short output")
        require(type(row["first_ns"]) is int and begin < row["first_ns"] <= end, "first token")
        first_ms.append((row["first_ns"] - begin) / 1e6)
        last = row.get("last_ns", end)
        require(type(last) is int and row["first_ns"] < last <= end, "last token")
        tpot_ms.append((last - row["first_ns"]) / (1e6 * (row["output"] - 1)))
        ratios.append((end - begin) / (1e9 * row["output"]))
        if end <= stop:
            generated += row["output"]
    current = peak = 0
    for _, change in sorted(events):
        current += change
        peak = max(current, peak)
    require(current == 0 and peak == concurrency, "unobserved aggregate concurrency")
    require(set(distribution) == members, "missing backend coverage")


    def q90(values):
        return sorted(values)[math.ceil(.90 * len(values)) - 1] if values else None

    complete = generated // profile["output"]
    return {"concurrency": concurrency, "routed": dict(distribution), "errors": dict(errors),
            "requests": len(ids), "succeeded": len(ratios), "window_completions": complete,
            "drained": len(ratios) - complete, "output_tokens_per_second": generated / 1200,
            "success_rate": len(ratios) / len(ids),
            "inverse_q90": 1 / q90(ratios) if ratios else None, "ttft_p90_ms": q90(first_ms),
            "tpot_p90_ms": q90(tpot_ms), "last_end_ns": max(row["end_ns"] for row in point["requests"])}


def propose(rows, *, initial_step, ttft_ms, tpot_ms, max_load=None):
    """Propose a load, never grant final acceptance or reinterpret failed transports."""
    require(type(initial_step) is int and initial_step >= 4 and initial_step.bit_count() == 1, "step")
    require(all(type(v) in (float, int) and math.isfinite(v) and v > 0
                for v in (ttft_ms, tpot_ms)), "latency limits")
    if max_load is not None:
        require(type(max_load) is int and max_load >= initial_step and max_load % 4 == 0,
                "load ceiling")
    seen = set()
    above, below = [], []
    for row in rows:
        c = row["concurrency"]
        require(type(c) is int and c >= 4 and not c % 4 and c not in seen, "point grid")
        seen.add(c)
        if row["errors"] or not row["window_completions"]:
            return dict(state="inspect_trace", next_load=None)
        if row["ttft_p90_ms"] <= ttft_ms and row["tpot_p90_ms"] <= tpot_ms:
            below.append(c)
        else:
            above.append(c)
    if not above:
        highest = max(seen, default=0)
        if highest == max_load:
            return dict(state="resource_limit", next_load=None, passing_through=highest)
        target = highest + initial_step
        if max_load is not None:
            target = min(target, max_load)
        return dict(state="coarse", next_load=target)
    upper = min(above)
    lower = max(below, default=0)
    if lower > upper:
        return dict(state="non_monotone", next_load=None)
    if upper - lower == 4:
        return dict(state="boundary_candidate" if lower else "no_passing_load",
                    next_load=None, bracket=[lower, upper] if lower else None)
    step = initial_step
    while step >= upper - lower:
        step //= 2
    require(step >= 4 and lower + step not in seen, "refinement conflict")
    return dict(state="refine", next_load=lower + step)


def audit(profile, points):
    require(profile["input"] == 100000 and type(profile["output"]) is int and profile["output"] >= 2,
            "frozen lengths")
    require(profile["gateway"] and profile["workload"] and profile["topology"], "profile")
    rows = []
    previous_end = 0
    request_ids = set()
    observed = set()
    for point in points:
        require(point["start_ns"] >= previous_end, "overlapping trials or incomplete drain")
        row = validate_point(point, profile)
        ids = {r["id"] for r in point["requests"]}
        require(ids.isdisjoint(request_ids), "request replay across points")
        request_ids.update(ids)
        require(row["concurrency"] not in observed, "repeated valid point")
        observed.add(row["concurrency"])
        previous_end = max(row["last_end_ns"], point["stop_ns"])
        rows.append(row)
    require(rows, "empty sweep")
    best = max(rows, key=lambda row: row["output_tokens_per_second"])
    peak = best["concurrency"] if best["window_completions"] else None
    report = {"points": rows, "observed_peak_concurrency": peak,
            "higher_load_measured": peak is not None and any(c > peak for c in observed),
            "adjacent_step_4_measured": peak is not None and {peak - 4, peak + 4} <= observed,
            "scope": "cluster", "saturation_review_required": True}

    if "scan_policy" in profile:
        policy = profile["scan_policy"]
        for index, row in enumerate(rows):
            expected = propose(rows[:index], **policy)["next_load"]
            require(row["concurrency"] == expected, "off-policy sweep")
        report["plan"] = propose(rows, **policy)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path)
    payload = json.loads(parser.parse_args().observations.read_bytes())
    print(json.dumps(audit(payload["profile"], payload["points"]), sort_keys=True, allow_nan=False))
