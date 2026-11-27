"""Pure-clock recorded DAG scheduler; HTTP transport and audit live separately."""
from collections import defaultdict,deque
import heapq,math,random

class GraphReplay:
    def __init__(self,templates,*,concurrency,start,window_seconds=1200,max_http_inflight=4096,seed=0,context_length=262144,repeat_templates=True):
        if type(concurrency)is not int or concurrency<1 or type(max_http_inflight)is not int or max_http_inflight<1:raise ValueError('Invalid root/client concurrency')
        if not math.isfinite(start) or not math.isfinite(window_seconds) or window_seconds<=0:raise ValueError('Invalid replay clock')
        self.repeat_templates=repeat_templates;self.start=start;self.deadline=start+window_seconds;self.limit=max_http_inflight;self.concurrency=concurrency;self.sequence=0;self.cursor=0;self.heap=[];self.client_wait=deque();self.active={};self.inflight={};self.events=[];self.completed=[];self.max_inflight=0;self.client_saturation_events=0;self.submitted_requests=0;self.templates=[];self.closed=False
        for graph in templates:
            nodes={n['id']:n for n in graph['nodes']};assert len(nodes)==len(graph['nodes']) and nodes['root:start']['kind']=='root_start' and nodes['root:done']['kind']=='root_done'
            incoming=defaultdict(list);outgoing=defaultdict(list);pairs=set()
            for edge in graph['edges']:
                a,b,lag=edge['parent'],edge['child'],edge['lag_seconds'];assert a in nodes and b in nodes and a!=b and (a,b)not in pairs and math.isfinite(lag) and lag>=0;pairs.add((a,b));incoming[b].append((a,lag));outgoing[a].append((b,lag))
            order=graph['topological_order'];assert len(order)==len(nodes) and set(order)==set(nodes);positions={k:i for i,k in enumerate(order)};assert all(positions[a]<positions[b]for a,b in pairs)
            assert not incoming['root:start'] and all(incoming[k]for k in nodes if k!='root:start') and not outgoing['root:done'] and all(outgoing[k]for k in nodes if k!='root:done')
            requests=[n for n in nodes.values() if n['kind']=='request'];assert requests
            for n in requests:assert type(n['input_tokens'])is int and n['input_tokens']>0 and type(n['original_output_budget'])is int and n['original_output_budget']>0 and n['input_tokens']+n['original_output_budget']<=context_length
            self.templates.append(dict(graph=graph,nodes=nodes,incoming=dict(incoming),outgoing=dict(outgoing),requests=len(requests)))
        if not self.templates:raise ValueError('No complete native-budget eligible graphs')
        random.Random(seed).shuffle(self.templates)
        for _ in range(concurrency):self._launch(start)

    def _queue(self,time,instance,node):
        self.sequence+=1;heapq.heappush(self.heap,(time,self.sequence,instance,node))

    def _launch(self,now):
        if now>=self.deadline or (not self.repeat_templates and self.cursor>=len(self.templates)):return
        template=self.templates[self.cursor%len(self.templates)];instance='tree-'+str(self.cursor).zfill(8);self.cursor+=1
        state=dict(template=template,start=now,remaining={k:len(template['incoming'].get(k,[]))for k in template['nodes']},ready_from={k:-math.inf for k in template['nodes']},done={},submitted=set(),not_posted=set(),errors=0)
        self.active[instance]=state;self.events.append(dict(kind='tree_start',instance_id=instance,trace_ordinal=template['graph']['trace_ordinal'],monotonic=now));self._queue(now,instance,'root:start')

    def _finish(self,instance,node,when,status=None):
        state=self.active[instance];assert node not in state['done'];state['done'][node]=when
        kind=state['template']['nodes'][node]['kind'];self.events.append(dict(kind='node_terminal',node_kind=kind,instance_id=instance,node_id=node,monotonic=when,status=status))
        if kind=='root_done':
            self.completed.append(dict(instance_id=instance,trace_ordinal=state['template']['graph']['trace_ordinal'],start_monotonic=state['start'],end_monotonic=when,request_errors=state['errors']));del self.active[instance]
            self._launch(when);return
        for child,lag in state['template']['outgoing'].get(node,[]):
            state['remaining'][child]-=1;state['ready_from'][child]=max(state['ready_from'][child],when+lag)
            if state['remaining'][child]==0:self._queue(state['ready_from'][child],instance,child)

    def ready_requests(self,now):
        """Execute due zero-duration controls, then return HTTP work once each."""
        if not math.isfinite(now) or now<self.start:raise ValueError('Replay time precedes T0')
        if now>=self.deadline:self.closed=True
        due=[]
        while self.heap and self.heap[0][0]<=now:
            eligible,_,instance,node=heapq.heappop(self.heap)
            if instance not in self.active:raise AssertionError('Stale tree event')
            state=self.active[instance];value=state['template']['nodes'][node]
            if value['kind']!='request':self._finish(instance,node,now)
            elif not self.closed:self.client_wait.append((eligible,instance,node))
            else:state['not_posted'].add(node)
        if self.closed:return due
        while self.client_wait and len(self.inflight)<self.limit:
            eligible,instance,node=self.client_wait.popleft();state=self.active[instance];assert node not in state['submitted'];state['submitted'].add(node);handle=instance+'/'+node
            work=dict(handle=handle,instance_id=instance,node_id=node,trace_ordinal=state['template']['graph']['trace_ordinal'],ready_monotonic=eligible,submitted_monotonic=now,node=state['template']['nodes'][node],deadline_monotonic=self.deadline)
            self.inflight[handle]=work;self.submitted_requests+=1;due.append(work)
        if self.client_wait:self.client_saturation_events+=1
        self.max_inflight=max(self.max_inflight,len(self.inflight));return due

    def complete_request(self,handle,*,end_monotonic,status,posted=True):
        work=self.inflight.pop(handle);state=self.active[work['instance_id']]
        if not math.isfinite(end_monotonic) or end_monotonic<work['submitted_monotonic']:raise ValueError('Non-monotonic terminal request')
        if not posted:
            state['not_posted'].add(work['node_id']);self.events.append(dict(kind='dispatch_aborted_before_post',instance_id=work['instance_id'],node_id=work['node_id'],monotonic=end_monotonic));return
        if status!='success':state['errors']+=1
        self._finish(work['instance_id'],work['node_id'],end_monotonic,status=status)

    def next_due(self):return self.heap[0][0]if self.heap else self.deadline
    def drain_events(self):events=self.events;self.events=[];return events
    def snapshot(self):
        active=[]
        for instance,state in self.active.items():
            total=state['template']['requests'];finished=sum(state['template']['nodes'][k]['kind']=='request'for k in state['done'])
            active.append(dict(instance_id=instance,trace_ordinal=state['template']['graph']['trace_ordinal'],requests=total,terminal_requests=finished,not_posted=len(state['not_posted']),pending_requests=total-finished,request_errors=state['errors']))
        return dict(launched_trees=self.cursor,completed_trees=len(self.completed),active_trees=active,submitted_requests=self.submitted_requests,inflight_requests=len(self.inflight),peak_http_inflight=self.max_inflight,client_saturation_events=self.client_saturation_events,window_start=self.start,window_end=self.deadline,window_closed=self.closed)
