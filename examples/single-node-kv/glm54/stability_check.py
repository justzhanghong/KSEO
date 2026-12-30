"""Verify the stability contract and interval coverage from redacted statistics."""
from datetime import datetime
import hashlib
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path
from matrix_wait import load_ticks, analyze


def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def read(file):
    return json.loads(file.read_text())


def summarize(t):
    result = t / "results" / "replay-c140"
    proof = t / "stability-evidence"
    contract = read(result / "contract.json")
    summary = read(result / "summary.json")
    hours = read(result / "hourly.json")
    start = (proof / "health.log").read_text().splitlines()
    routes = Counter()
    times = []
    for line in start:
        fields = line.split()
        if len(fields) >= 2 and len(fields[-2]) == 3 and fields[-2].isdigit():
            routes[fields[-2]] += 1
            times.append(float(fields[-1]))
    assert times
    before = (proof / "before.txt").read_text().splitlines()
    after = (proof / "after.txt").read_text().splitlines()
    def identities(lines):
        return {s.split()[0]:s.split()[1:] for s in lines if s.startswith('/')}
    assert len(identities(after)) == 2 and identities(before)==identities(after)
    alerts = [f for f in proof.glob("*issues.log") if f.stat().st_size]
    assert len(list(proof.glob("*issues.log")))==3
    raw = result / "requests.jsonl"
    entries = [json.loads(line)for line in raw.open()]
    submitted = len(entries)
    assert len({r["dispatch_index"] for r in entries})==submitted==summary["sent"]
    assert contract["duration_seconds"]==10800 and contract["concurrency_cap"]==140
    assert summary["execution_completed"] and not summary["scheduler_errors"]
    assert 10795 <= max(row['started_s']for row in entries) <= 10800
    valid = [r for r in entries if r["status"]=="success"]
    multiple = [r for r in valid if r["output_tokens"]>=2]
    assert len(valid)==summary["status_counts"].get("success",0)
    assert sha(raw)==hours["receipt_sha256"]
    assert all(r["started_s"] <= r["first_s"] <= r["ended_s"] for r in valid)
    ttft = statistics.mean(r["first_s"]-r["started_s"] for r in valid)
    tpot = statistics.mean((r["ended_s"]-r["first_s"])*1000/(r["output_tokens"]-1)for r in multiple)
    assert math.isclose(ttft, summary["ttft_s"]["mean"], rel_tol=1e-7)
    assert math.isclose(tpot, summary["tpot_s"]["mean"]*1000, rel_tol=1e-7)
    proof_hours=[]
    for h in range(3):
        bucket = [r for r in entries if 3600*h<=r["started_s"]<3600*(h+1)]
        part = [r for r in bucket if r["status"]=="success"]
        assert len(bucket)==sum(hours['hours'][h]['counts'].values()) and len(part)==hours['hours'][h]['counts']['success']
        proof_hours.append(dict(hour=h+1,sent=len(bucket),valid=len(part),ratio=len(part)/len(bucket),
                                mean_ttft_s=statistics.mean(r["first_s"]-r["started_s"] for r in part),
                                mean_tpot_ms=statistics.mean((r["ended_s"]-r["first_s"])*1000/(r["output_tokens"]-1)for r in part if r["output_tokens"]>=2)))
    monitoring = Path("replay-samples.jsonl")
    slots = load_ticks(monitoring)
    # Use engine wall clock and a simultaneous monotonic reference for a live tick.
    tick = read(result / "progress.json")
    mean_offset = datetime.fromisoformat(summary["beginning_utc"].replace("Z","+00:00")).timestamp()
    anchor_deviation = abs((result / "progress.json").stat().st_mtime-tick["relative_s"]-mean_offset)
    assert anchor_deviation < 1.5
    active = [z for z in slots if mean_offset<=z['wall']<mean_offset+10800]
    history = analyze(active)
    max_gap = max(r.get("max_sse_gap_s")or 0 for r in entries)
    ok = len(valid)==submitted and hours["worst_hour"]>=contract["minimum_success_ratio"]
    ok = ok and not hours['missing_terminal']and not hours['timeout'] and max_gap<=30
    ok = ok and routes["200"]==len(times) and not alerts and summary["success_ratio_eligible"]>=contract["minimum_success_ratio"]
    assert len(active)>0.97*5400
    return dict(duration_s=10800,source_length=summary["source_rows"],source_unique=summary["distinct_source_rows_sent"],
                started_utc=summary["beginning_utc"],ended_utc=summary["final_utc"],sent_ratio=summary["sent"]/summary["source_rows"],cap=140,peak=hours["peak"],receipts=submitted,valid=len(valid),
                output_lt2_excluded=len(valid)-len(multiple),tpot_samples=len(multiple),mean_ttft_s=ttft,
                mean_tpot_ms=tpot,drain_s=max(r['ended_s'] for r in entries)-10800,
                service_rate=summary["success_ratio_eligible"],all_rate=len(valid)/submitted,minimum_ratio=contract["minimum_success_ratio"],
                first_drain_offset=max(r["started_s"]for r in entries),remaining=sum(r["ended_s"]>10800 for r in entries),
                hour_groups=proof_hours,missing_terminal=hours["missing_terminal"],timeouts=hours["timeout"],max_sse_gap_s=max_gap,
                status_codes=dict(routes),max_health_ms=max(times)*1000,containers_same=True,events=len(alerts),samples=history,
                clock_anchor_error_s=anchor_deviation,latency_gate_required=False,pass_stability=ok,
                checksums={p.name:sha(p) for p in [raw,proof/'health.log',result/'contract.json',result/'hourly.json',
                                                result/'summary.json',monitoring]})


if __name__ == "__main__":
    print(json.dumps(summarize(Path(sys.argv[1])), allow_nan=False))
