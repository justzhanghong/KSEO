"""Formal-window Dynamo, Mooncake and transport metrics from immutable snapshots."""
from collections import defaultdict
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
from statistics import mean

PREFIXES = (
    "dynamo_component_router_", "dynamo_component_kv_cache_", "dynamo_frontend_router_",
    "dynamo_backend_admission_", "dynamo_work_handler_queue_", "dynamo_router_overhead_",
    "vllm:mooncake_store_", "vllm:nixl_", "vllm:external_prefix_cache_",
    "vllm:prefix_cache_", "vllm:prompt_tokens_", "vllm:generation_tokens_",
    "vllm:request_success_", "vllm:num_preemptions_", "vllm:num_requests_kv_fetch_",
    "mem_cache_", "file_cache_", "master_client_", "ha_pending_mutation_queue",
    "ha_writer_", "mooncake_process_", "mooncake_jemalloc_allocated_bytes",
)
FIELD = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+([^\s]+)')
LABEL = re.compile(r'(\w+)="((?:\\.|[^"\\])*)"')
PHASE = re.compile(r"PhaseRecordsStats\(phase=CreditPhase.PROFILING,[^\n]+?start_ns=(\d+), sent_end_ns=(\d+)")


def profile_times(attempt):
    match = PHASE.search((attempt / "agentx.log").read_text(errors="replace"))
    if not match:
        raise ValueError("No formal AgentX profiling window")
    return tuple(datetime.fromtimestamp(int(value) / 1e9, timezone.utc) for value in match.groups())


def parse(path, prefixes=PREFIXES):
    types = {}
    rows = {}
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("# TYPE "):
            _, _, name, kind = line.split()[:4]
            types[name] = kind
            continue
        item = FIELD.match(line)
        if not item:
            continue
        name, label_text, raw = item.groups()
        if not name.startswith(prefixes) or name.endswith(("_bucket", "_created", "_info")):
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if not math.isfinite(value):
            continue
        labels = tuple(sorted((key, val) for key,val in LABEL.findall(label_text or "")))
        kind = types.get(name)
        if kind is None:
            base = re.sub(r"_(?:total|count|sum)$", "", name)
            kind = types.get(base)
        counter = (kind in ("counter", "histogram", "summary") if kind is not None
                   else name.endswith(("_total", "_sum", "_count")))
        rows[(name,labels)] = (value,counter)
    return rows


def series_stats(snapshots, port, prefixes=PREFIXES, include_observations=False):
    observations=defaultdict(list)
    available=[]
    for stamp, path in snapshots:
        file=path/f"{port}.prom"
        if not file.is_file():
            continue
        available.append(stamp)
        for key,(value,counter) in parse(file,prefixes).items():
            observations[key].append((stamp,value,counter))
    result=[]
    for (name,labels),values in sorted(observations.items()):
        observed=[v for _,v,_ in values]
        record={"name":name,"labels":dict(labels),"samples":len(values)}
        if values[0][2]:
            span=(values[-1][0]-values[0][0]).total_seconds()
            if len(values)>=2 and span>0 and all(b>=a for a,b in zip(observed,observed[1:])):
                record.update(delta=observed[-1]-observed[0],span_seconds=span)
            else:
                record["delta"]=None
                record["reason"]="insufficient_samples_or_reset"
        else:
            record.update(mean=mean(observed),min=min(observed),max=max(observed))
            if include_observations:
                record["observations"]=[{"at":stamp.isoformat(),"value":value} for stamp,value,_ in values]
        result.append(record)
    return {
        "available": bool(available),
        "samples":len(available),
        "span_seconds":(available[-1]-available[0]).total_seconds() if len(available)>1 else 0,
        "series":result,
    }


def formal_snapshots(attempt,start,stop):
    snapshots=[]
    for path in sorted(attempt.glob("metrics-*")):
        try:
            stamp=datetime.fromisoformat(json.loads((path/"time.json").read_text())["at"])
        except (OSError,ValueError,KeyError):
            continue
        if start<=stamp<=stop:
            snapshots.append((stamp,path))
    return snapshots


def router_worker_metrics(attempt,start,stop):
    return series_stats(formal_snapshots(attempt,start,stop),19182,("dynamo_frontend_worker_",),include_observations=True)


def summarize(attempt, manifest, start, stop):
    snapshots=formal_snapshots(attempt,start,stop)
    ports={"frontend":19182,"mooncake_master":19184}
    ports.update({name:item["system_port"] for name,item in manifest["instances"].items()})
    result={key:series_stats(snapshots,port) for key,port in ports.items()}
    pool=[]
    for stamp,path in snapshots:
        file=path/"19184-summary.txt"
        if not file.is_file():
            continue
        raw=file.read_text(errors="replace")
        usage=re.search(r"Mem Storage: .*?\(([\d.]+)%\)",raw)
        eviction=re.search(r"\bMem Eviction: Success/Attempts=(\d+)/(\d+), keys=(\d+)",raw)
        if usage and eviction:
            pool.append({"at":stamp.isoformat(),"usage_pct":float(usage[1]),
                         "eviction_success":int(eviction[1]),"eviction_attempts":int(eviction[2]),"evicted_keys":int(eviction[3])})
    if pool:
        def pool_delta(key):
            if len(pool)<2 or any(b[key]<a[key] for a,b in zip(pool,pool[1:])):
                return None
            return pool[-1][key]-pool[0][key]
        result["mooncake_master"]["pool_summary"]={"samples":pool,"usage_peak_pct":max(v["usage_pct"] for v in pool),
            "eviction_success_delta":pool_delta("eviction_success"),"evicted_keys_delta":pool_delta("evicted_keys")}
    for name in manifest["instances"]:
        series=result[name]["series"]
        groups=defaultdict(dict)
        for item in series:
            if not item["name"].startswith("vllm:mooncake_store_operation"):
                continue
            labels=tuple(sorted(item["labels"].items()))
            groups[labels][item["name"]]=item.get("delta")
        operations=[]
        for labels,values in groups.items():
            total=values.get("vllm:mooncake_store_operation_time_seconds_sum")
            count=values.get("vllm:mooncake_store_operation_time_seconds_count")
            operations.append({"labels":dict(labels),"metrics":values,
                "mean_latency_ms":1000*total/count if total is not None and count else None})
        result[name]["mooncake_operations"]=operations
    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", type=Path)
    args = parser.parse_args()
    manifest = json.loads((args.attempt / "input-config.json").read_text())["manifest"]
    result = summarize(args.attempt, manifest, *profile_times(args.attempt))
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
