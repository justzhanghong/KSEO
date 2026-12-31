"""Replay each bisection from its frozen, previously collected observations."""
import json
from pathlib import Path
import itertools
from speed_grid import bracket, next_point


def key(r):
    return r['n']//1024, round(r['rate']*100)


def check(ok,reason):
    if not ok:
        raise ValueError(reason)


def boundary(obs, order):
    """Both endpoints are observations, never an interpolated load."""
    lo, hi=bracket(obs)
    check(hi == lo+1, "incomplete integer boundary")
    a=order.get(lo)
    b=order[hi]
    select=lambda p:None if not p else {k:p[k] for k in ('c','ttft','tpot','hit','profile')}
    return dict(last_pass=select(a),first_over=select(b),
                limiting=[k for k,limit in [('ttft',10),('tpot',50)]if b[k]>limit])


def replay(profiles, matrix, baseline, probe_ids):
    original=json.load(open(Path(__file__).with_name("results")/"frozen-cases.json"))
    index={}
    seen=set()
    for p in profiles:
        k,h=key(p)
        c=p["c"]
        check(p["profile"]==f'matrix-{k}k-{h}-c{c}',"profile name")
        check(p["profile"] not in seen,"duplicate concurrency point")
        seen.add(p['profile'])
        check(p["count"]==p["success"]==3*c and p["m"]==256,"point volume")
        check(p['hit_check'] and abs(p['hit']-h/100)<=max(.005,256/p['n']),"cache verification")
        check(p['qualified']==(p["ttft"]<=10 and p["tpot"]<=50)==p["latency_slo_pass"],"arithmetic mean SLO")
        check(p["source"] in ("matrix","supplement"),"provenance")
        index.setdefault((k,h),{})[c]=p
    expected=set(itertools.product((1,8,32,64,96,128,256),(0,80,95)))
    check(set(index)==expected,"missing scenario")
    summary=[]
    consumed=[]
    for k,h in sorted(expected,key=lambda item:item[::-1]):
        pts=index[k,h]
        seed=original[f'matrix-{k}k-{h}-c48'][0]
        base=[r for r in pts.values() if r["profile"] in baseline]
        check(sum(p['source']=='matrix'for p in base)==7,"seven base levels")
        booleans={r['c']:r['qualified'] for r in base}
        lo,hi=bracket(booleans)
        check(hi is not None and 0<hi-lo<=4,"old validity")
        steps=[]
        obs=dict(booleans)
        while (c:=next_point(obs)) is not None:
            row=pts[c]
            check(row['source']=='supplement' and row['profile'] not in baseline,'not a fresh point')
            if matrix is not None:
                check(matrix[row['profile']]==[seed,k*1024,256,h/100,c,0],"profile seed")
            obs[c]=row["qualified"]
            consumed.append(row['profile'])
            steps.append(dict(before=[lo,hi],level=c,passed=obs[c],after=list(bracket(obs)),receipt_digest=row["requests_sha256"]))
            lo,hi=bracket(obs)
        check(set(obs)==set(pts),"orphan load")
        success=boundary(obs,pts)
        summary.append(dict(n_k=k,hit_target_pct=h,before=bracket(booleans),steps=steps,**success))
    check(set(consumed)==set(probe_ids) and len(consumed)==len(probe_ids),"dispatch sequence")
    check(consumed==list(probe_ids),"dispatch order")
    return summary


def verify_workloads(folder):
    source=json.loads((folder/'acceptance-sharded.json').read_text())
    runs=source["sequence"]
    check(len({p['id']for p in runs})==len(runs),"duplicate scored window")
    windows={w["point"]:w for w in json.loads((folder/'agentx-windows.json').read_text())['after']}
    for name in ('agentx','slo'):
        observed={}
        for run in runs:
            if not run['id'].startswith(name+'-'):
                continue
            c=int(run['id'].split('-')[1])
            val=run['observed']
            check(not run['queue']['flags'] and run['queue']['failed_pair_samples']==0,"review monitoring")
            if name=='agentx':
                check(c==val["concurrency"] and val['window_seconds']==1200,"multiturn workload")
                check(val['raw_evidence_valid'] and val['valid_requests']==val['posted_requests']>0,"errors")
                check(val['tpot_samples']>0 and not val['technical_failures'] and not val['failures'],"invalid workload")
                first,token=val["mean_ttft_seconds"],val["mean_tpot_ms"]
                graph=windows[run['id']]
                check(graph['scheduling']['captured_requests']==val['posted_requests']+graph['not_sent_window'],"client cutoff")
            else:
                check(c==val['c'] and (val['n'],val['m'],val['window_seconds'])==(100000,768,900),"fixed workload")
                check(val['valid']==val['sent']>0 and val['hit_check'] and val['finite_samples_ok'],"fixed errors")
                first,token=val['ttft_s'],val['tpot_ms']
                if c==140:
                    continue
            check(run['gate']==(first<=10 and token<=50),"gate cannot be reproduced")
            observed[c]=run['gate']
        lo,hi=bracket(observed)
        check(lo>0 and hi==lo+1,"formal boundary unresolved")
        print(name,lo,hi)
if __name__ == '__main__':
    folder=Path(__file__).with_name("results")
    data=json.loads((folder/'speed-walk.json').read_text())
    audit=json.loads((folder/'integer-edges.json').read_text())
    verify_workloads(folder)
    measurements=audit["profiles"]
    check(audit["valid_requests"]==sum(p["success"] for p in data),"volume")
    baseline={p['profile']for p in data if p['profile'] not in measurements}
    check(len(baseline)==243 and len(data)==len(measurements)+243,"base profile count")
    compiled=replay(data,measurements,baseline,audit['sequence'])
    check(json.dumps(compiled,sort_keys=True)==json.dumps(audit['groups'],sort_keys=True),"proof differs")
    print(len(compiled), "integer brackets with",len(measurements),"integer probes")
