"""Recompute matrix means from raw replay receipts and publish only aggregate fields."""

import argparse
import hashlib
import itertools
import json
import math
from pathlib import Path
from statistics import mean

SHAPES = tuple(itertools.product((0, 80, 95), (1, 8, 32, 64, 96, 128, 256), (1, 2, 4, 8, 16, 32, 48)))


def check(ok, field):
    if not ok:
        raise ValueError(field)


def summarize(folder, rate, size, concurrency):
    raw = (folder / "requests.jsonl").read_bytes()
    rows = [json.loads(line) for line in raw.splitlines()]
    n = size * 1024
    data = json.loads((folder / "summary.json").read_text())
    check(len(rows) == 3 * concurrency == data["count"] == data["success"], "request count")
    check((n, 256, rate / 100, concurrency, 0) == tuple(data[k] for k in ("n", "m", "rate", "c", "seconds")), "profile")
    for row in rows:
        check(row["ok"] and row["usage"]["completion_tokens"] == 256, "completion length")
        check(row["usage"]["prompt_tokens"] == n, "input shape")
        check(0 <= row["hit"] <= n and row["end"] >= row["start"], "cache or timing")
        for field in ("ttft", "tpot", "gap"):
            check(math.isfinite(row[field]) and row[field] >= 0, "stream timing")
    ttft = mean(row["ttft"] for row in rows)
    tpot = mean(row["tpot"] for row in rows)
    hits = mean(row["hit"] for row in rows) / n
    for key, value in (("ttft", ttft), ("tpot", tpot), ("hit", hits)):
        check(math.isclose(value, data[key], abs_tol=1e-9), key)
    latency_ok = ttft <= 10 and tpot <= 50
    hit_ok = abs(hits - rate / 100) <= max(0.005, 256/n)
    check(data["passed"] == (latency_ok and hit_ok), "runner grade")
    check(math.isclose(data["out_s"], len(rows) * 256 / data["elapsed"]), "throughput")
    result = {k: data[k] for k in ("n", "m", "rate", "hit", "c", "count", "success", "elapsed", "ttft", "tpot", "out_s", "tpgs")}
    result.update(latency_slo_pass=latency_ok, hit_check=hit_ok, qualified=hit_ok and latency_ok,
                  zero_hit_count=sum(row["hit"] == 0 for row in rows),
                  max_sse_gap_s=max(row["gap"] for row in rows), requests_sha256=hashlib.sha256(raw).hexdigest())
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("results", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    records = []
    for rate, size, c in SHAPES:
        folder = args.results / f"matrix-{size}k-{rate}-c{c}"
        if not (folder / "summary.json").is_file() and args.out is None:
            continue
        records.append(summarize(folder, rate, size, c))
    check(len(list(args.results.glob("matrix-*/summary.json"))) == len(records), "extra or changing points")
    print("cases", len(records), "success", sum(r["success"] for r in records),
          "mean_latency_pass", sum(r["latency_slo_pass"] for r in records),
          "cache_deviations", sum(not r["hit_check"] for r in records))
    if args.out:
        check(len(records) == 147 and sum(r["count"] for r in records) == 6993, "matrix coverage")
        with args.out.open("x", encoding="utf-8") as output:
            json.dump(records, output, indent=2, allow_nan=False)
            output.write("\n")


if __name__ == "__main__":
    main()
