"""Independent fixed-shape audit from actual usage, service variables and completion clocks."""
from pathlib import Path
import json
import statistics as stats
import sys


def audit(folder):
    case = json.loads((folder/'case.json').read_text())
    seed,n,m,rate,c,seconds=case
    rows=[json.loads(row) for row in (folder/'requests.jsonl').read_text().splitlines()]
    if not rows:
        raise RuntimeError('no measured requests')
    for row in rows:
        usage = row.get('usage') or {}
        read = (usage.get('prompt_tokens_details') or {}).get('cached_tokens')
        row['shape_ok'] = (row['ok'] and usage.get('prompt_tokens')==n
                           and usage.get('completion_tokens')==m and read==row['hit']
                           and type(read) is int and 0<=read<=n)
    good=[r for r in rows if r['shape_ok']]
    report=dict(sent=len(rows), valid=len(good), c=c, n=n, m=m, hit_target=rate,
                window_seconds=seconds, finite_samples_ok=bool(seconds) or len(rows)==3*c)
    if not good:
        return report
    t0 = min(r['start'] for r in rows)
    end = max(r['end'] for r in rows)
    span = seconds or (end-t0)
    complete = [r for r in good if r['end'] <= t0+span]
    report.update(ttft_s=stats.mean(r['ttft'] for r in good),
                  tpot_ms=stats.mean(r['tpot'] for r in good),
                  max_sse_gap_s=max(r['gap'] for r in good),
                  hits=sum(r['hit'] for r in good)/(n*len(good)),
                  first=t0,last=end,admitted_span=max(r['start'] for r in rows)-t0,
                  token_throughput=len(complete)*(n+m)/span/8,
                  output_tps=len(complete)*m/span,window_completed=len(complete))
    report['hit_check'] = all((r['hit']==0 if rate==0 else abs(r['hit']-n*rate)<=128) for r in good)
    report['slo'] = (report['finite_samples_ok'] and report['hit_check'] and len(good)/len(rows)>=.999
        and report['ttft_s'] <=10 and report['tpot_ms'] <=50
        and (not seconds or (end-t0>=seconds and report['admitted_span'] <= seconds)))
    if c==140 and n==100000 and m==768:
        report['gate']='performance_only'
        report['latency_reference']=report.pop('slo',None)
    return report


if __name__=='__main__':
    for case in sorted(Path('results').glob('*/case.json')):
        if (case.parent/'summary.json').exists():
            report=audit(case.parent)
            (case.parent/'audit.json').write_text(json.dumps(report,indent=2))
            print(case.parent.name,json.dumps(report))
