"""Reconcile public AgentX queue rollups. Use per-request means, including the drain."""
import argparse
import json
import math
from pathlib import Path


def latency_goal(s, ms):
    if s is None or ms is None:
        return False
    return math.isfinite(s) and math.isfinite(ms) and 0 <= s <= 10 and 0 <= ms <= 50


def check_rollup(row):
    a = row["A"]
    reasons = a["wait_reasons"]
    assert row["success"] <= row["admitted_resolved"]
    assert row["success"] + row["posted_failed"] == row["admitted_resolved"]
    assert a["over"] <= row["coverage"]
    assert a["R0Wpos"] <= a["over"]
    assert reasons["wait"] == reasons["capacity"] + reasons["deferred"]
    assert row["latency_pass"] == latency_goal(row["avg_ttft_s"], row["avg_tpot_ms"])


def check_window(point):
    row = point["whole"]
    check_rollup(row)
    assert point["stage"] == "complete" and point["numerical_evidence"]
    assert point["workload_audit"]["causal_edges_checked"]
    assert point["workload_audit"]["captured_requests"] == point["confirmed_requests"] == row["admitted_resolved"]
    assert point["workload_audit"]["peak_active_trees"] <= point["root_sessions"]
    assert not point["guard"] and not any(point["B_guard"].values())
    assert abs(row["elapsed"] - point["seconds"]) <= 0.001
    windows = point["quarters"]
    if point["seconds"] < 900:
        assert len(windows) == 1 and windows[0]["elapsed"] == point["seconds"]
        return
    if not windows:
        raise ValueError("quarter-hour evidence is missing")
    assert len(windows) * 900 == point["seconds"]
    for section in windows:
        check_rollup(section)
        assert section["elapsed"] == 900
    for key in ("success", "completions", "admitted_resolved", "inputs", "outputs", "coverage"):
        assert sum(item[key] for item in windows) == row[key], key
    for key in ("over", "R0Wpos"):
        assert sum(item["A"][key] for item in windows) == row["A"][key], key
    for key, total in row["A"]["wait_reasons"].items():
        assert sum(item["A"]["wait_reasons"][key] for item in windows) == total
    for metric, excluded in [("avg_ttft_s", None), ("avg_tpot_ms", "outputs_lt2")]:
        def weight(item):
            return item["success"] - (item[excluded] if excluded else 0)
        count = sum(weight(q) for q in windows)
        assert count == weight(row)
        if count:
            total = math.fsum(q[metric] * weight(q) for q in windows if weight(q))
            assert math.isclose(total/count, row[metric], abs_tol=1e-8)


def main(file):
    data = json.loads(file.read_text())
    assert data["worker"] == "A" and data["gpu_count"] == 4
    assert not data["formal_campaign"] and not data["cache_cleared"]
    for observation in data["windows"]:
        check_window(observation)
        r = observation["whole"]
        print("worker diagnostic", observation["root_sessions"], observation["seconds"],
              r["success"], round(r["avg_ttft_s"], 4), round(r["avg_tpot_ms"], 4), r["latency_pass"])
    for short in data["early_stops"]:
        assert short["admission_pause"] and not short["measurement_verified"]
        assert short["latency_slo_pass"] == latency_goal(short["mean_ttft_s"], short["mean_tpot_ms"])
        assert not any(row[k] for row in short["counters"]
                       for k in ("error", "abort", "preempt", "load_partial_failure_total"))
        print("admission stopped", short["success"], short["latency_slo_pass"])
    ref = data["reference"]
    for m in ref["prometheus"]:
        assert m["over"] <= m["samples"]
        assert m["stages"]["num_requests_waiting"] == m["stages"]["capacity"] + m["stages"]["deferred"]
    for worker in ("A", "B"):
        whole, early, late = [s for s in ref["prometheus"] if s["worker"] == worker]
        assert whole["samples"] == early["samples"] + late["samples"]
        assert whole["over"] == early["over"] + late["over"]
        # Counters exclude the interval between the last sample of one slice and the first of the next.
        for k in ("capacity", "deferred"):
            assert whole["stages"][k] == early["stages"][k] + late["stages"][k]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path, default=Path(__file__).with_name("results")/"agentx-queue.json")
    main(parser.parse_args().file)