"""Integer AgentX diagnostics. Service access requires explicit --run."""
import argparse
from pathlib import Path
import json


def read(file):
    return json.loads(file.read_text(encoding="utf-8"))


def gate(base, concurrency, control):
    name=f"agentx-{concurrency}"
    d=base/name
    conf=read(d/"task.json")
    results=read(d/"summary.json")
    for key in ("duration_seconds", "seed", "assets", "max_http_inflight", "request_timeout_seconds",
                "phase", "mode", "model", "gpu_count"):
        if conf[key] != control[key]:
            raise ValueError(f"changed replay parameter {key}")
    if conf["concurrency"]!=concurrency or conf["duration_seconds"]!=1200:
        raise ValueError("unmatched root concurrency or clock")
    if (results["window_seconds"] != 1200 or not results["raw_evidence_valid"]
            or not results["valid_requests"] or results["posted_requests"]!=results["valid_requests"]
            or results["failures"] or results["technical_failures"] or not results["tpot_samples"]):
        raise ValueError("check errors separately before using a performance point")
    accepted=results["mean_ttft_seconds"]<=10 and results["mean_tpot_ms"]<=50
    if accepted!=results["latency_slo_pass"]:
        raise ValueError("mean gate disagrees with collector")
    return bool(accepted)


def bisect(lo, hi, probe):
    if not lo < hi:
        raise ValueError("expected low < high")
    while hi-lo>1:
        c=(lo+hi)//2
        if probe(c):
            lo=c
        else:
            hi=c
    return lo,hi


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--run",action="store_true",help="Run missing probes on an idle, reserved gateway")
    opt=parser.parse_args()
    base=Path(__file__).resolve().parent / "results"
    ref=read(base/"agentx-72/task.json")
    if not gate(base,72,ref) or gate(base,76,ref):
        raise ValueError("expected C72 through and C76 over")

    def probe(level):
        folder=base/f"agentx-{level}"
        if not folder.exists():
            if not opt.run:
                raise SystemExit(f"Next midpoint C{level}. Dry run complete.")
            import campaign
            campaign.agent(level)
        result=gate(base,level,ref)
        print(f"C{level}", "pass"if result else"over")
        return result

    floor,cap=bisect(72,76,probe)
    print(f"highest through {floor}, next over {cap}")


if __name__=="__main__":
    main()
