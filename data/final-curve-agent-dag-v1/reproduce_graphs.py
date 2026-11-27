"""Recorded interval DAG with true context ownership, no prompt/output clipping."""
from pathlib import Path
from collections import defaultdict,Counter,deque
import gzip,hashlib,heapq,json,math,time

import argparse
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--catalog-root',type=Path,required=True);p.add_argument('--source-root',type=Path,required=True);p.add_argument('--target-recipe',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
a=p.parse_args();S=a.catalog_root/'forks';P=a.catalog_root/'streams';SOURCE=a.source_root;D=a.out;RECIPE=a.target_recipe

read=lambda p:json.loads(p.read_text());sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
def write(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2)+'\n')

def duration(value):return max(0,value) if type(value) in (int,float) and math.isfinite(value) else 0
def frontiers(rows):
    """Maximal completed interval per stream; exact touches ordered, equal starts not."""
    ordered=sorted(rows,key=lambda x:(x['source_start'],x['id']));active=[];latest={};answer={};i=0
    while i<len(ordered):
        t=ordered[i]['source_start'];j=i
        while j<len(ordered) and ordered[j]['source_start']==t:j+=1
        while active and active[0][0]<=t:
            end,start,key,stream=heapq.heappop(active);candidate=(end,start,key)
            if candidate>latest.get(stream,(-math.inf,-math.inf,'')):latest[stream]=candidate
        candidates=list(latest.values())
        # Retain the maximal interval-order frontier, including own stream.
        maximal=[c for c in candidates if not any(c[1]<other[1] and c[0]<=other[1] for other in candidates if other is not c)]
        for row in ordered[i:j]:answer[row['id']]=[x[2] for x in maximal]
        for row in ordered[i:j]:heapq.heappush(active,(row['source_end'],row['source_start'],row['id'],row['session_id']))
        i=j
    return answer

def verify_acyclic(nodes,edges):
    degree={key:0 for key in nodes};children=defaultdict(list)
    for (a,b),value in edges.items():
        assert a in nodes and b in nodes and a!=b and math.isfinite(value['lag_seconds']) and value['lag_seconds']>=0
        degree[b]+=1;children[a].append(b)
    ready=deque(key for key,n in degree.items() if n==0);order=[]
    while ready:
        key=ready.popleft();order.append(key)
        for child in children[key]:
            degree[child]-=1
            if degree[child]==0:ready.append(child)
    assert len(order)==len(nodes),'Recorded dependency graph has a cycle'
    return order

def compile_trace(ordinal,trace_id,streams,forks):
    node_by_path={};nodes={};scopes=defaultdict(list);by_sid={x['session_id']:x for x in streams};fork_by_sid={x['session_id']:x for x in forks};edges={}
    assert set(by_sid)==set(fork_by_sid)
    for stream in streams:
        sid=stream['session_id'];scope=fork_by_sid[sid]['scope_id']
        for n in stream['nodes']:
            path=tuple(n['source_path']);key='q:'+'.'.join(map(str,path));assert path not in node_by_path;node_by_path[path]=key
            row=dict(id=key,kind='request',source_path=list(path),session_id=sid,scope_id=scope,source_start=n['normalized_start_seconds'],source_end=n['normalized_start_seconds']+duration(n['source_api_time_seconds']),source_api_time_seconds=n['source_api_time_seconds'],input_tokens=n['source_input_tokens'],original_output_budget=n['original_output_budget'],source_model=n['source_model'])
            nodes[key]=row;scopes[scope].append(row)
    nodes['root:start']=dict(id='root:start',kind='root_start',source_start=0,source_end=0)
    def edge(a,b,kind,lag=None):
        if lag is None:lag=max(0,nodes[b]['source_start']-nodes[a]['source_end'])
        pair=(a,b)
        if pair in edges:
            edges[pair]['kinds']=sorted(set(edges[pair]['kinds']+[kind]));edges[pair]['lag_seconds']=max(lag,edges[pair]['lag_seconds'])
        else:edges[pair]=dict(lag_seconds=lag,kinds=[kind])
    scope_headers={trace_id:'root:start'};markers={}
    for stream in streams:
        if stream['role']!='explicit_subagent':continue
        outer=stream['source_subagent_outer_index'];marker=markers.setdefault(outer,dict(start=stream['source_spawn_seconds'],duration_ms=stream['source_duration_ms'],streams=[]));assert marker['start']==stream['source_spawn_seconds'] and marker['duration_ms']==stream['source_duration_ms'];marker['streams'].append(stream['session_id'])
    main=next(s for s in streams if s['role']=='root');main_rows=[nodes[node_by_path[tuple(n['source_path'])]] for n in main['nodes']]
    for outer,marker in sorted(markers.items()):
        key='sa:'+str(outer)+':spawn';t=marker['start'];assert t>=0
        nodes[key]=dict(id=key,kind='explicit_spawn',source_start=t,source_end=t,source_outer_index=outer,child_session_ids=marker['streams'])
        candidates=[n for n in main_rows if n['source_start']<t and n['source_end']<=t]
        if candidates:parent=max(candidates,key=lambda n:(n['source_end'],n['source_start'],n['id']));edge(parent['id'],key,'explicit_spawn_completed_parent')
        else:edge('root:start',key,'explicit_spawn_root_anchor',t)
        scope=trace_id+'::source-sa-index:'+str(outer);scope_headers[scope]=key
    predecessors={}
    for scope,rows in scopes.items():predecessors.update(frontiers(rows))
    for key,preds in predecessors.items():
        if preds:
            for parent in preds:edge(parent,key,'recorded_completion_frontier')
        else:edge(scope_headers[nodes[key]['scope_id']],key,'scope_entry')
    # Explicitly retain implicit fork events and true ownership. These events
    # inherit recorded readiness; a context ancestor still streaming is not
    # fabricated into a completion prerequisite.
    for fork in forks:
        if fork['is_scope_main']:continue
        stream=by_sid[fork['session_id']];first=stream['nodes'][0];request=node_by_path[tuple(first['source_path'])];key='fork:'+hashlib.sha256(stream['session_id'].encode()).hexdigest()[:24];assert key not in nodes
        t=nodes[request]['source_start'];nodes[key]=dict(id=key,kind='implicit_fork',source_start=t,source_end=t,session_id=stream['session_id'],context_parent_stream_id=fork['context_parent_stream_id'],source_fork_anchor_address=fork['source_fork_anchor_address'],fork_depth_blocks=fork['fork_depth_blocks'])
        incoming=[(a,dict(value)) for (a,b),value in list(edges.items()) if b==request]
        for parent,value in incoming:
            del edges[(parent,request)];edges[(parent,key)]=dict(lag_seconds=value['lag_seconds'],kinds=value['kinds']+['implicit_fork_readiness'])
        edge(key,request,'implicit_fork_request',0)
    joins=[]
    for outer,marker in sorted(markers.items()):
        scope=trace_id+'::source-sa-index:'+str(outer);requests=scopes[scope];declared=marker['start']+duration(marker['duration_ms'])/1000 if marker['duration_ms'] is not None else marker['start'];end=max([declared]+[n['source_end'] for n in requests]);key='sa:'+str(outer)+':join'
        nodes[key]=dict(id=key,kind='explicit_join',source_start=end,source_end=end,source_outer_index=outer,declared_end_seconds=declared,observed_last_request_end=max(n['source_end'] for n in requests))
        request_ids={n['id'] for n in requests};non_sinks={a for (a,b) in edges if a in request_ids and (b in request_ids or nodes[b]['kind']=='implicit_fork')}
        sinks=sorted(request_ids-non_sinks);assert sinks
        for parent in sinks:edge(parent,key,'explicit_join_child_completion')
        targets=[n for n in main_rows if n['source_path'][0]>outer and n['source_start']+1e-6>=end]
        target=min(targets,key=lambda n:(n['source_path'][0],n['source_start'])) if targets else None
        if target is not None:edge(key,target['id'],'explicit_join_parent_continuation')
        joins.append(dict(source_outer_index=outer,join_node=key,target_request=target['id'] if target else None,background=target is None))
    end=max(n['source_end'] for n in nodes.values());nodes['root:done']=dict(id='root:done',kind='root_done',source_start=end,source_end=end)
    non_sinks={a for a,b in edges};sinks=set(nodes)-non_sinks-{'root:done'}
    for parent in sorted(sinks):edge(parent,'root:done','root_tree_completion',0)
    order=verify_acyclic(nodes,edges);assert order[0]=='root:start' and order[-1]=='root:done'
    reasons=[]
    for n in nodes.values():
        if n['kind']!='request':continue
        if n['input_tokens']+n['original_output_budget']>262144:reasons.append(dict(source_path=n['source_path'],reason='input_plus_original_output_over_native'))
        if n['original_output_budget']<=0:reasons.append(dict(source_path=n['source_path'],reason='nonpositive_original_output'))
    return dict(schema='recorded_agent_interval_dag_v1',trace_ordinal=ordinal,trace_id=trace_id,streams=streams,context_forks=forks,nodes=list(nodes.values()),edges=[dict(parent=a,child=b,**value) for (a,b),value in sorted(edges.items())],topological_order=order,explicit_joins=joins,eligible_complete_trace=not reasons,exclusion_reasons=reasons)

def main():
    assert not D.exists();fm=read(S/'fork_manifest.json');pm=read(P/'manifest.json');assert fm['passed'] and read(P/'independent_coverage.json')['passed'] and sha(S/'forks.jsonl.gz')==fm['forks_sha256'] and sha(P/'streams.jsonl.gz')==pm['streams_sha256']
    source=read(SOURCE/'manifest.json');streams=defaultdict(list);forks=defaultdict(list)
    for path,target in [(P/'streams.jsonl.gz',streams),(S/'forks.jsonl.gz',forks)]:
        with gzip.open(path,'rt') as f:
            for line in f:row=json.loads(line);target[row['trace_ordinal']].append(row)
    D.mkdir();(D/'graphs').mkdir();counts=Counter();entries=[];started=time.monotonic()
    policy=dict(schema='agentx_curve_workload_policy_v1',selection='all_complete_traces_whose_every_request_has_positive_original_output_and_input_plus_output_within262144',selection_based_on_performance=False,input_or_output_clipping=False,zero_output_flooring=False,native_context_tokens=262144,
        graph='recorded maximal completion frontier including same stream; equal-start requests unordered, observed overlaps retained',context_ownership='true detector index resolved to source-address stream; ownership alone is not a completion dependency',explicit_spawn='latest completed main request before recorded spawn; otherwise root-start anchor',explicit_join='all child sink completions plus recorded residual tool delay; join first subsequent main request at/after max(declared marker end,last child interval end)',
        readiness='each edge waits actual predecessor completion plus recorded nonnegative end-to-start lag; no absolute-source-time throttle for later requests',idle_gap_cap_seconds=None,source_api_duration='defines recorded idle gaps only; replaced by actual model duration',root_concurrency='active complete Agent trees including background descendants; HTTP concurrency measured separately',root_replacement='work-conserving cyclic deterministic template order; new instance IDs, same template IDs within point allow ordinary natural reuse',cold_start='all owned KV layers cleared before T0; no business POST before window',window_seconds=1200,post_window='stop all new requests and tree starts at deadline; let existing HTTP requests drain; record every unposted node',payload='explicit Qwen token IDs from separately frozen recipe; original out is fixed generation budget with ignore_eos=true; synthetic anonymous workload, not semantic task replay')
    write(D/'policy.json',policy)
    for entry in source['traces']:
        g=compile_trace(entry['ordinal'],entry['id'],streams[entry['ordinal']],forks[entry['ordinal']]);path=D/'graphs'/('trace-'+str(entry['ordinal']).zfill(4)+'.json.gz');wire=(json.dumps(g,ensure_ascii=False,separators=(',',':'))+'\n').encode()
        with path.open('xb') as raw:
            with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as gz:gz.write(wire)
        n=sum(x['kind']=='request' for x in g['nodes']);assert n==entry['requests'];counts['traces']+=1;counts['requests']+=n;counts['nodes']+=len(g['nodes']);counts['edges']+=len(g['edges']);counts['selected_traces']+=int(g['eligible_complete_trace']);counts['selected_requests']+=n if g['eligible_complete_trace'] else 0
        entries.append(dict(ordinal=entry['ordinal'],id=entry['id'],file=str(path.relative_to(D)),sha256=sha(path),requests=n,nodes=len(g['nodes']),edges=len(g['edges']),eligible=g['eligible_complete_trace'],exclusion_counts=dict(Counter(x['reason'] for x in g['exclusion_reasons']))))
        if entry['ordinal']%25==0:print(json.dumps(dict(trace=entry['ordinal'],counts=dict(counts),elapsed_seconds=time.monotonic()-started)),flush=True)
    assert counts['traces']==393 and counts['requests']==98827 and counts['selected_traces']==215 and counts['selected_requests']==14436
    write(D/'manifest.json',dict(schema='agentx_complete_recorded_dag_dataset_v1',kind='synthetic_anonymous_target_workload_with_complete_source_dags',counts=dict(counts),traces=entries,source_manifest_sha256=sha(SOURCE/'manifest.json'),streams_manifest_sha256=sha(P/'manifest.json'),fork_manifest_sha256=sha(S/'fork_manifest.json'),target_recipe_sha256=sha(RECIPE),policy_sha256=sha(D/'policy.json'),compiler_sha256=sha(Path(__file__)),independent_validation='PENDING',native_endpoint_qualification=False,model_requests_sent=0,curve_execution_ready=False,elapsed_seconds=time.monotonic()-started))
    print(json.dumps(dict(counts=dict(counts),elapsed_seconds=time.monotonic()-started,model_requests_sent=0)),flush=True)
if __name__=='__main__':main()
