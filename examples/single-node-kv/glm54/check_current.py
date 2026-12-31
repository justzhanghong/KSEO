"""Check closed-window load, dual scheduler telemetry and archived outcomes."""
import hashlib
import json
import math
import re
from pathlib import Path


def require(value, message):
    if not value:
        raise ValueError(message)


def report_row(row):
    point = row["id"]
    agent = point.startswith("agentx-")
    workers = int(point.split("-")[1])
    data, base, trace = row["observed"], row["prior"], row["queue"]
    require(trace["point"] == point, "scheduler record mismatch")
    if agent:
        config = row["workload"]
        require(config["seed"] == 20261128 and config["concurrency"] == workers, "trace setup")
        ttft, tpot = data["mean_ttft_seconds"], data["mean_tpot_ms"]
        n, ok = data["posted_requests"], data["valid_requests"]
        duration = 1200
        require(config["duration_seconds"] == duration and data["raw_evidence_valid"], "AgentX evidence")
        require(config["request_receipts"] == ok == n and config["graph_pool_size"] == 215, "incomplete stream")
        require(math.isclose(config["recount_ttft_s"], ttft), "first token average")
        require(math.isclose(config["recount_tpot_ms"], tpot), "output token average")
        require(math.isclose(config["window_output"] / duration, data["output_tokens_per_second"]), "window rate")
        require(n == ok and not data["technical_failures"] and not data["failures"], "AgentX errors")
        require(0 < data["tpot_samples"] <= ok, "no eligible token samples")
        require(data["window_completed_requests"]+data["late_completed_requests"] == ok, "window completions")
        goal = data["latency_slo_pass"]
    else:
        require(row["workload"][1:] == [100000, 768, .95, workers, 900], "fixed profile")
        frozen = json.loads((Path(__file__).parent / "results" / "frozen-cases.json").read_text())
        require(row["workload"] == frozen[point], "changed seed or shape")
        digest = hashlib.sha256(json.dumps(row["workload"]).encode()).hexdigest()
        require(digest == row["hashes"]["case.json"], "case hash")
        n, ok = data["sent"], data["valid"]
        duration = 900
        ttft, tpot = data["ttft_s"], data["tpot_ms"]
        require(data["hit_check"] and data["finite_samples_ok"] and ok/n >= .999, "shape or timing")
        require(data["admitted_span"] <= duration and data["window_completed"] <= ok, "window definitions")
        require(abs(data["hits"] - .95) <= 128/100000, "cache target")
        goal = data["slo"]
    require(data["window_seconds"] == duration and ok > 0, "workload")
    require(math.isfinite(ttft) and math.isfinite(tpot) and min(ttft, tpot) >= 0, "latency")
    require(row["gate"] == goal == (ttft <= 10 and tpot <= 50), "mean SLO mismatch")
    require(abs(trace["deadline"]-trace["window_start"]-duration) < 0.01, "clock span")
    require(trace["drained"] >= trace["deadline"] - 0.01, "pending drain")
    a, b, pair = (trace["sample_2s"][k] for k in ("A", "B", "pair"))
    good = pair["coverage"]
    require(good + trace["failed_pair_samples"] == trace["midpoint_samples"], "sample coverage")
    for sample in a, b, pair:
        require(sample["coverage"] >= good, "partial worker pair")
        require(0 <= sample["w_gt_r_pct"] <= 100, "queue frequency")
        require(sample["waiting_area"] == sum(sample["waiting_by_reason"].values()), "invalid waiting reasons")
        require(sample["waiting_area"] == sum(sample["stage_area"]) + sample["unclassified_area"], "queue reasons")
    for side in ("A", "B", "pair"):
        for m in trace["service_time"].get(side, {}).values():
            require(m["count"] >= 0 and m["seconds"] >= 0, "counter rollover")
            if m["count"]:
                require(math.isclose(m["seconds"]/m["count"], m["mean_s"]), "histogram denominator")
    for name, v in trace["service_time"].get("pair", {}).items():
        for key in ("count", "seconds"):
            require(math.isclose(sum(trace["service_time"][s][name][key] for s in ("A","B")), v[key]), "weighted histograms")
    for side in ("A","B","pair"):
        summary = trace["sample_2s"][side]
        require(summary["coverage"] <= trace["midpoint_samples"], "invalid scrape count")
        require(summary["wait"]["avg"] >= 0 and summary["run"]["avg"] >= 0, "negative gauge")
        if side != "pair" and summary["coverage"]:
            expected_avg = summary["waiting_area"]/summary["coverage"]
            require(abs(summary["wait"]["avg"]-expected_avg) <= .000051, "scheduler area mismatch")
    if trace["failed_pair_samples"] == 0:
        for stat in ("waiting_area","unclassified_area"):
            require(a[stat]+b[stat] == pair[stat], "waiting area reconciliation")
        require([x+y for x,y in zip(a["stage_area"],b["stage_area"])]==pair["stage_area"], "reason totals")
        for stat in ("out","abort","error","preempt","load_ok_bytes_total","load_ok_total"):
            require(a["increments"][stat]+b["increments"][stat]==pair["increments"][stat], "invalid counter sum")
    if not agent:
        require(data["c"] == workers and data["n"] == 100000 and data["m"] == 768, "case mismatch")
        require(math.isclose(data["output_tps"], data["window_completed"]*768/duration, rel_tol=1e-6), "TPS")
    else:
        require(1 <= data["window_completed_requests"] <= data["valid_requests"], "empty window")
    alerts = []
    if any(v["longest_fetched_without_output_s"] >= 55 or v["max_metric_flat_wait_s"] >= 55 for v in (a,b)):
        alerts.append("stalled_with_kv_60s")
    new = trace["patched_log"]["pair"]
    old = trace["baseline_log"].get("pair")
    if good < .93*duration/2 or max(a["max_gap_s"],b["max_gap_s"]) > 16 or new["samples"] < duration*.08:
        alerts.append("inspect_gaps")
    if pair["w_gt_r_pct"] >= 25 or pair["longest_more_waiting_s"] >= 120:
        alerts.append("sustained_wait_dominance")
    if old and new["w_avg"] > max(old["w_avg"]*1.25,old["w_avg"]+2) and new["w_gt_r_pct"] > old["w_gt_r_pct"]+5:
        alerts.append("normalized_wait_regression")
    require(alerts == trace["flags"], "diagnostic flag mismatch")
    require(len(row["hashes"]) >= 4 and all(re.fullmatch("[a-f0-9]{64}", s) for s in row["hashes"].values()), "source digest")
    verdict = "stress" if point == "slo-140" else str(goal)
    print(f"{point:12s} {ok}/{n} {ttft:7.3f}s {tpot:7.3f}ms {verdict}  R {pair['run']['avg']:.2f} W {pair['wait']['avg']:.2f} W>R {pair['w_gt_r_pct']:.2f}% {alerts}")
    return workers, goal


def main():
    source = Path(__file__).with_name("results") / "acceptance-sharded.json"
    rows = json.loads(source.read_text(encoding="utf-8"))["sequence"]
    require(bool(rows), "no drained results")
    points = {}
    end = 0
    assets = None
    for row in rows:
        if row["id"].startswith("agentx-"):
            hashes = row["workload"]["all_asset_sha256"]
            if assets is None:
                assets = hashes
            require(assets == hashes and len(hashes) == 6, "asset mismatch")
        require(row["id"] not in points, "duplicate profile")
        require(row["queue"]["window_start"] >= end, "overlapping windows")
        end = row["queue"]["drained"]
        workers, ok = report_row(row)
        points[row["id"]] = ok
    order = ["slo-128", "slo-129", "slo-130", "agentx-48", "agentx-52"]
    if points.get("agentx-48") and points.get("agentx-52") is False:
        order.extend(f"agentx-{i}" for i in (49, 50, 51))
    if points.get("agentx-48") and points.get("agentx-52"):
        for cap in (56, 60, 64):
            order.append(f"agentx-{cap}")
            if points.get(f"agentx-{cap}") is False:
                order.extend(f"agentx-{k}" for k in range(cap-3, cap))
                break
    if points.get("agentx-64"):
        order.extend(f"slo-{c}" for c in (104, 122, 126, 131, 140))
        for cap in range(68, 129, 4):
            order.append(f"agentx-{cap}")
            if points.get(f"agentx-{cap}") is False:
                break
        if points.get("agentx-76") is False and points.get("agentx-72"):
            lower, upper = 72, 76
            reference = next(r["workload"] for r in rows if r["id"] == "agentx-72")
            assets = ("seed", "duration_seconds", "graph_pool_size", "all_asset_sha256",
                      "max_http_inflight", "request_timeout_seconds")
            for item in rows:
                if item["id"].startswith("agentx-"):
                    require(all(item["workload"][a] == reference[a] for a in assets), "changed task pool or settings")
            while upper - lower > 1:
                mid = (lower + upper) // 2
                name = f"agentx-{mid}"
                order.append(name)
                if name not in points:
                    break
                if points[name]:
                    lower = mid
                else:
                    upper = mid
            if upper == lower + 1:
                print(f"AgentX last pass {lower}, first over {upper}")
    require(list(points) == order[:len(rows)], "unexpected replay order")
    require(all(not r["queue"]["flags"] for r in rows[:-1]), "unreviewed queue alarm before advancing")


if __name__ == "__main__":
    main()
