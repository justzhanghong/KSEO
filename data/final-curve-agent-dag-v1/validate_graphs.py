"""Independent raw-source, interval-order, control-event and whole-trace audit."""
from pathlib import Path
from collections import defaultdict,Counter
import gzip,hashlib,json,math,time
import argparse
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--dataset-root',type=Path,required=True);p.add_argument('--source-root',type=Path,required=True);p.add_argument('--forks',type=Path,required=True);p.add_argument('--contract',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
a=p.parse_args();D=a.dataset_root;SOURCE=a.source_root;FORKS=a.forks;CONTRACT=a.contract;OUTPUT=a.out

read=lambda p:json.loads(p.read_text());sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
def close(a,b):assert math.isclose(a,b,rel_tol=0,abs_tol=1e-8),(a,b)
def span(v):return max(v,0) if isinstance(v,(int,float)) and math.isfinite(v) else 0
def row_at(trace,address):
    row=trace['requests'][address[0]]
    return row['requests'][address[1]] if len(address)==2 else row
def main():
    contract=read(CONTRACT);assert sha(Path(__file__))==contract['auditor_sha256'] and not (OUTPUT).exists()
    for item in contract['assets']:assert sha(Path(item['path']))==item['sha256']
    manifest=read(D/'manifest.json');source=read(SOURCE/'manifest.json');counts=Counter();details=[];started=time.monotonic()
    frozen_forks={}
    with gzip.open(FORKS,'rt') as f:
        for line in f:
            row=json.loads(line);frozen_forks[(row['trace_ordinal'],row['session_id'])]=row
    for entry,original in zip(manifest['traces'],source['traces'],strict=True):
        assert entry['ordinal']==original['ordinal'];path=D/entry['file'];assert sha(path)==entry['sha256'];graph=json.loads(gzip.decompress(path.read_bytes()));trace=json.loads(gzip.decompress((SOURCE/original['file']).read_bytes()));assert sha(SOURCE/original['file'])==original['sha256']
        assert graph['trace_id']==trace['id']==entry['id'];nodes={n['id']:n for n in graph['nodes']};assert len(nodes)==len(graph['nodes']);requests={};address_nodes={};streams={s['session_id']:s for s in graph['streams']};forks={f['session_id']:f for f in graph['context_forks']};assert len(streams)==len(graph['streams']) and set(streams)==set(forks)
        raw_requests={};markers={}
        for i,row in enumerate(trace['requests']):
            if row['type']=='subagent':
                markers[i]=row
                for j,request in enumerate(row['requests']):raw_requests[(i,j)]=request
            else:raw_requests[(i,)]=row
        for n in nodes.values():
            if n['kind']!='request':continue
            address=tuple(n['source_path']);assert address in raw_requests and address not in address_nodes;raw=raw_requests[address];address_nodes[address]=n;requests[n['id']]=n
            t=raw['t']
            if len(address)==2:
                spawn=markers[address[0]]['t']
                if t+1e-6<spawn:t+=spawn
            close(n['source_start'],t);close(n['source_end'],t+span(raw.get('api_time')))
            assert n['input_tokens']==raw['in'] and n['original_output_budget']==raw['out'] and n['source_model']==raw['model'] and n['source_api_time_seconds']==raw.get('api_time')
        assert set(address_nodes)==set(raw_requests) and len(requests)==entry['requests']
        scopes=defaultdict(list)
        for sid,stream in streams.items():
            f=forks[sid];assert f==frozen_forks[(entry['ordinal'],sid)]
            for row in stream['nodes']:
                n=address_nodes[tuple(row['source_path'])];assert n['session_id']==sid and n['scope_id']==f['scope_id'];scopes[f['scope_id']].append(n)
            parent=f['context_parent_stream_id'];assert parent is None or (parent in streams and forks[parent]['scope_id']==f['scope_id'])
            if parent is not None:
                anchor=tuple(f['source_fork_anchor_address']);assert anchor in {tuple(x['source_path']) for x in streams[parent]['nodes']};first=tuple(stream['nodes'][0]['source_path']);a=row_at(trace,anchor)['hash_ids'];b=row_at(trace,first)['hash_ids'];lcp=0
                for x,y in zip(a,b):
                    if x!=y:break
                    lcp+=1
                assert lcp==f['fork_depth_blocks'];counts['context_parent_edges']+=1
            seen=set();current=sid
            while current is not None:
                assert current not in seen;seen.add(current);current=forks[current]['context_parent_stream_id']
        # Independent naive interval-order implementation, not compiler sweep.
        expected_frontier={}
        for scope,rows in scopes.items():
            by_stream=defaultdict(list)
            for n in rows:by_stream[n['session_id']].append(n)
            for target in rows:
                latest=[]
                for candidates in by_stream.values():
                    completed=[n for n in candidates if n['source_start']<target['source_start'] and n['source_end']<=target['source_start']]
                    if completed:latest.append(max(completed,key=lambda n:(n['source_end'],n['source_start'],n['id'])))
                maximal=[n for n in latest if not any(n['source_start']<other['source_start'] and n['source_end']<=other['source_start'] for other in latest if other is not n)]
                expected_frontier[target['id']]={n['id'] for n in maximal}
        actual={(e['parent'],e['child']):e for e in graph['edges']};assert len(actual)==len(graph['edges']);expected={}
        def expect(parent,child,lag):
            assert parent!=child and parent in nodes and child in nodes and lag>=-1e-8;pair=(parent,child)
            if pair in expected:close(expected[pair],max(0,lag))
            expected[pair]=max(0,lag)
        root=next(s for s in streams.values() if s['role']=='root');main_nodes=[address_nodes[tuple(n['source_path'])] for n in root['nodes']];scope_entries={trace['id']:'root:start'}
        implicit={n['session_id']:n for n in nodes.values() if n['kind']=='implicit_fork'}
        assert set(implicit)=={sid for sid,f in forks.items() if not f['is_scope_main']}
        for sid,n in implicit.items():
            f=forks[sid];first=address_nodes[tuple(streams[sid]['nodes'][0]['source_path'])];close(n['source_start'],first['source_start']);close(n['source_end'],first['source_start']);assert n['context_parent_stream_id']==f['context_parent_stream_id'] and n['source_fork_anchor_address']==f['source_fork_anchor_address'] and n['fork_depth_blocks']==f['fork_depth_blocks'];expect(n['id'],first['id'],0)
        for outer,marker in markers.items():
            key='sa:'+str(outer)+':spawn';n=nodes[key];close(n['source_start'],marker['t']);close(n['source_end'],marker['t']);assert n['kind']=='explicit_spawn'
            completed=[x for x in main_nodes if x['source_start']<marker['t'] and x['source_end']<=marker['t']]
            parent=max(completed,key=lambda x:(x['source_end'],x['source_start'],x['id'])) if completed else nodes['root:start'];expect(parent['id'],key,marker['t']-parent['source_end']);scope_entries[trace['id']+'::source-sa-index:'+str(outer)]=key
        for target,preds in expected_frontier.items():
            n=requests[target];f=forks[n['session_id']];first=streams[n['session_id']]['nodes'][0];is_first=tuple(first['source_path'])==tuple(n['source_path']);destination=implicit[n['session_id']]['id'] if is_first and not f['is_scope_main'] else target
            if preds:
                for parent in preds:expect(parent,destination,n['source_start']-nodes[parent]['source_end'])
            else:
                parent=scope_entries[n['scope_id']];expect(parent,destination,n['source_start']-nodes[parent]['source_end'])
        joins_by_outer={x['source_outer_index']:x for x in graph['explicit_joins']};assert set(joins_by_outer)==set(markers)
        for outer,marker in markers.items():
            scope=trace['id']+'::source-sa-index:'+str(outer);scope_nodes=scopes[scope];ids={n['id'] for n in scope_nodes};predecessors=set().union(*(expected_frontier[n['id']] for n in scope_nodes));sinks=ids-predecessors;assert sinks
            declared=marker['t']+span(marker.get('duration_ms'))/1000;end=max([declared]+[n['source_end'] for n in scope_nodes]);key='sa:'+str(outer)+':join';n=nodes[key];assert n['kind']=='explicit_join';close(n['source_start'],end);close(n['source_end'],end)
            for parent in sinks:expect(parent,key,end-nodes[parent]['source_end'])
            eligible=[x for x in main_nodes if x['source_path'][0]>outer and x['source_start']+1e-6>=end];target=min(eligible,key=lambda x:(x['source_path'][0],x['source_start'])) if eligible else None
            assert joins_by_outer[outer]['target_request']==(target['id'] if target else None) and joins_by_outer[outer]['background']==(target is None)
            if target:expect(key,target['id'],max(0,target['source_start']-end))
        non_sinks={a for a,b in expected};sinks=set(nodes)-non_sinks-{'root:done'}
        for parent in sinks:expect(parent,'root:done',0)
        assert set(actual)==set(expected),(entry['ordinal'],'unexpected/missing edge',len(actual),len(expected))
        for key,lag in expected.items():close(actual[key]['lag_seconds'],lag)
        order=graph['topological_order'];assert len(order)==len(nodes) and set(order)==set(nodes) and order[0]=='root:start' and order[-1]=='root:done';positions={key:i for i,key in enumerate(order)}
        assert all(positions[a]<positions[b] for a,b in actual)
        permitted={'request','root_start','root_done','explicit_spawn','explicit_join','implicit_fork'};assert all(n['kind'] in permitted for n in nodes.values());assert len(nodes)==len(requests)+2+2*len(markers)+len(implicit)
        reasons=[]
        for address,row in raw_requests.items():
            if row['in']+row['out']>262144:reasons.append((address,'input_plus_original_output_over_native'))
            if row['out']<=0:reasons.append((address,'nonpositive_original_output'))
        assert {(tuple(x['source_path']),x['reason']) for x in graph['exclusion_reasons']}==set(reasons);eligible=not reasons;assert graph['eligible_complete_trace']==entry['eligible']==eligible
        counts['traces']+=1;counts['requests']+=len(requests);counts['nodes']+=len(nodes);counts['edges']+=len(actual);counts['selected_traces']+=int(eligible);counts['selected_requests']+=len(requests) if eligible else 0;counts['positive_native_requests_excluded_with_whole_trace']+=sum(row['out']>0 and row['in']+row['out']<=262144 for row in raw_requests.values()) if not eligible else 0
        details.append(dict(ordinal=entry['ordinal'],passed=True,requests=len(requests),nodes=len(nodes),edges=len(actual),eligible=eligible))
        if entry['ordinal']%25==0:print(json.dumps(dict(trace=entry['ordinal'],counts=dict(counts),elapsed_seconds=time.monotonic()-started)),flush=True)
    assert counts['traces']==393 and counts['requests']==98827 and counts['selected_traces']==215 and counts['selected_requests']==14436 and counts['positive_native_requests_excluded_with_whole_trace']==54530
    proof=dict(kind='independent_cpu_recorded_agent_dag_validation',role='evaluator',passed=True,counts=dict(counts),traces=details,checks=dict(all_original_requests_and_budgets_preserved=True,context_fork_ownership_and_lcp=True,ownership_graph_acyclic=True,interval_frontiers_recomputed_from_raw_timing=True,overlapping_and_equal_start_not_serialized=True,explicit_spawn_join_and_background_completion=True,exact_idle_lags_no_cap=True,all_execution_edges_recomputed=True,execution_dag_acyclic_and_all_nodes_accounted=True,whole_trace_native_selection_recomputed=True),dataset_manifest_sha256=sha(D/'manifest.json'),policy_sha256=sha(D/'policy.json'),source_manifest_sha256=sha(SOURCE/'manifest.json'),contract_sha256=sha(CONTRACT),auditor_sha256=sha(Path(__file__)),selected_scope='All215 complete native-budget supported traces/14436requests; excluded178traces/84391requests incl54530 individually legal requests to preserve complete graph integrity',native_endpoint_qualification=False,runtime_scheduler_qualified=False,model_requests_sent=0,curve_execution_ready=False,elapsed_seconds=time.monotonic()-started)
    (OUTPUT).write_text(json.dumps(proof,ensure_ascii=False,indent=2)+'\n');print(json.dumps({k:proof[k]for k in ['passed','counts','elapsed_seconds','curve_execution_ready']}),flush=True)
if __name__=='__main__':main()
