"""Validate the two-worker queue observations and both speed thresholds offline."""
import json
from pathlib import Path
from slo_matrix_report import series, edges
from speed_grid import next_point


def require(test, message):
    if not test:
        raise ValueError(message)


def check(folder):
    def read(name):
        return json.loads((folder/name).read_text(encoding='utf-8'))
    measurements = read("speed-walk.json")
    root = read("matrix-scheduling.json")
    proof = root["observations"]
    require(len(measurements)==len(proof)>=243,"profile coverage")
    require(len(set(x["requests_sha256"]for x in measurements))==len(measurements),"duplicate ledger")
    require({r["profile"]for r in measurements}==set(proof),"profile map")
    groups=series(measurements)
    require(len(groups)==21,"shape coverage")
    total = count = qualified = 0
    for row in measurements:
        c = row["c"]
        observed = dict(zip(root["columns"], proof[row["profile"]],strict=True))
        require(row["success"] == row["count"] == 3*c, "bad response")
        require(abs(row["hit"]-row["rate"]) <= max(.005,256/row["n"]),"cache mismatch")
        require(row["qualified"] == (row["ttft"] <= 10 and row["tpot"] <= 50), "latency mismatch")
        key = f"matrix-{row['n']//1024}k-{round(row['rate']*100)}-c{c}"
        require(key == row["profile"],"mislabelled profile")
        require(observed["samples"] >= 2, "empty monitor")
        require(observed["wait_area"] == observed["capacity_area"]+observed["deferred_area"], "queue accounting")
        for side in ("A","B"):
            require(observed[f"{side}_max_gap_s"] < 4,"sampling gap")
            require(not any(observed[side+"_"+k]for k in ("flat_s","idle_waiting","errors","preempt")),"review sample")
        if row["qualified"]:
            require(observed["wait_gt_active"]<observed["samples"]*.25,"review pass with prolonged waiting")
        total+=row["success"]
        qualified+=int(row["qualified"])
        count+=observed["samples"]
    for profile,points in groups.items():
        last, _, upper, _ = edges(points)
        require(upper == (last or 0) + 1,"bracket")
        require(next_point({c:p['qualified'] for c,p in points.items()}) is None,"unfinished group")
    require(sum(1 for r in measurements if r["source"]=="matrix")==147, "baseline count")
    require(sum(r["count"] for r in measurements if r["source"]=="matrix")==6993, "baseline sample volume")
    require(all(row["count"]==row["success"]for row in measurements), "missing receipts")
    print("Rechecked", len(groups), "brackets", len(measurements), "points", total, "receipts", count, "paired samples")


if __name__=="__main__":
    check(Path(__file__).resolve().parent / "results")
