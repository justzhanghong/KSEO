"""Join matched native snapshots to the dispatch and drain intervals."""
import json
import sys
from pathlib import Path
from bisect import bisect_left
from queue_compare import summarize_passive


def load_ticks(file):
    samples = []
    with file.open('rb') as f:
        for line in f:
            if line.endswith(b"\n"):
                item = json.loads(line)
                if set(item["sides"]) == {"A", "B"}:
                    samples.append(item)
    return samples


def analyze(data):
    if len(data) < 2:
        return {"samples": len(data)}
    result = {"samples": len(data)}
    for side in ("A", "B", "pair"):
        if side == "pair":
            values = []
            for s in data:
                a, b = s["sides"]["A"], s["sides"]["B"]
                both = {k: a.get(k, 0)+b.get(k, 0) for k in a.keys() | b.keys()}
                both["kv"] = max(a["kv"], b["kv"])
                both["at"] = s["at"]
                values.append(both)
        else:
            values = [m["sides"][side] for m in data]
        stats = summarize_passive(values)
        waits = [v["wait"] for v in values]
        result[side] = dict(running=stats["run"]["avg"], waiting=stats["wait"]["avg"],
                            wait_max=max(waits), queue_dominant=sum(v["wait"]>v["run"] for v in values),
                            max_dominant_s=stats["longest_more_waiting_s"],
                            idle_waiting=sum(v["run"]==0 and v["wait"]>0 for v in values),
                            flat_s=stats["max_metric_flat_wait_s"], wait_area=stats["waiting_area"],
                            capacity_area=sum(int(v["capacity"])for v in values),
                            deferred_area=sum(int(v["deferred"])for v in values),
                            kv_peak=stats["kv"]["maximum"], max_gap_s=round(stats["max_gap_s"], 3),
                            counts={k:stats["increments"][k] for k in ("preempt","abort","error","prompt","out","load_ok_total")})
    return result


def main():
    root = Path(sys.argv[1])
    data = load_ticks(Path("matrix-samples.jsonl"))
    clocks = [v["at"] for v in data]
    assert all(x < y for x,y in zip(clocks,clocks[1:]))
    result = {}
    for profile in sorted((root / "results").glob("matrix-*/summary.json")):
        folder = profile.parent
        jobs = [json.loads(r) for r in (folder / "requests.jsonl").open()]
        left = min(r["start"] for r in jobs)
        right = max(r["end"] for r in jobs)
        chunk = analyze(data[bisect_left(clocks, left):bisect_left(clocks, right)])
        chunk["dispatch_to_end_s"] = round(right-left, 3)
        result[folder.name] = chunk
    print(json.dumps(result,separators=(',', ':')))


if __name__=="__main__":
    main()
