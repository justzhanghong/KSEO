"""Synthetic virtual-clock observables; no GPU, model or wall-clock sleeps."""
from pathlib import Path
import importlib.util,unittest
from kseo.serving_agentx_engine import GraphReplay

def graph(nodes,edges):
    values=[dict(id='root:start',kind='root_start')]+[dict(id=k,kind=kind,input_tokens=10,original_output_budget=20,source_path=[i]) for i,(k,kind) in enumerate(nodes)]+[dict(id='root:done',kind='root_done')]
    return dict(trace_ordinal=7,nodes=values,edges=[dict(parent=a,child=b,lag_seconds=lag)for a,b,lag in edges],topological_order=[n['id']for n in values])
class ReplayTests(unittest.TestCase):
    def test_fork_concurrency_tiered_join_and_uncapped_recorded_idle(self):
        g=graph([('a','request'),('fork','implicit_fork'),('b','request'),('join','explicit_join'),('c','request')],[('root:start','a',0),('root:start','fork',2),('fork','b',0),('a','join',0),('b','join',1),('join','c',17),('c','root:done',0)])
        e=GraphReplay([g],concurrency=1,start=100,window_seconds=40)
        a=e.ready_requests(100);self.assertEqual([x['node_id']for x in a],['a']);b=e.ready_requests(102);self.assertEqual([x['node_id']for x in b],['b'])
        e.complete_request(b[0]['handle'],end_monotonic=105,status='success');self.assertEqual(e.ready_requests(106),[])
        e.complete_request(a[0]['handle'],end_monotonic=110,status='success');self.assertEqual(e.ready_requests(110),[]);self.assertEqual(e.ready_requests(126.9),[])
        c=e.ready_requests(127);self.assertEqual([x['node_id']for x in c],['c']);self.assertEqual(e.max_inflight,2)
    def test_deadline_stops_post_and_new_roots_but_accepts_late_terminal(self):
        g=graph([('a','request'),('b','request')],[('root:start','a',0),('a','b',0),('b','root:done',0)])
        e=GraphReplay([g],concurrency=1,start=0,window_seconds=10);a=e.ready_requests(0)[0];e.complete_request(a['handle'],end_monotonic=11,status='success');self.assertEqual(e.ready_requests(11),[]);s=e.snapshot();self.assertEqual(s['launched_trees'],1);self.assertEqual(s['active_trees'][0]['pending_requests'],1);self.assertTrue(s['window_closed'])
    def test_work_conserving_root_replacement_uses_unique_instance_ids(self):
        g=graph([('a','request')],[('root:start','a',0),('a','root:done',0)])
        e=GraphReplay([g],concurrency=2,start=0,window_seconds=10);first=e.ready_requests(0);self.assertEqual(len(first),2)
        e.complete_request(first[0]['handle'],end_monotonic=1,status='success');second=e.ready_requests(1);self.assertEqual(len(second),1);self.assertNotIn(second[0]['instance_id'],[x['instance_id']for x in first]);self.assertEqual(len(e.active),2)
    def test_no_dispatch_after_deadline_and_no_false_tree_completion(self):
        g=graph([('a','request')],[('root:start','a',0),('a','root:done',0)])
        e=GraphReplay([g],concurrency=1,start=0,window_seconds=1);a=e.ready_requests(0)[0];e.complete_request(a['handle'],end_monotonic=1.2,status='not_sent',posted=False);self.assertEqual(e.ready_requests(1.2),[]);self.assertEqual(len(e.completed),0);self.assertEqual(e.snapshot()['active_trees'][0]['not_posted'],1)
    def test_client_limit_is_visible_and_errors_do_not_hide_static_work(self):
        g=graph([('a','request'),('b','request')],[('root:start','a',0),('root:start','b',0),('a','root:done',0),('b','root:done',0)])
        e=GraphReplay([g],concurrency=1,start=0,window_seconds=10,max_http_inflight=1);a=e.ready_requests(0);self.assertEqual(len(a),1);self.assertEqual(e.client_saturation_events,1);e.complete_request(a[0]['handle'],end_monotonic=1,status='http_429');b=e.ready_requests(1);self.assertEqual(len(b),1);self.assertEqual(b[0]['ready_monotonic'],0);e.complete_request(b[0]['handle'],end_monotonic=2,status='success');e.ready_requests(2);self.assertEqual(e.completed[0]['request_errors'],1)
    def test_original_budget_never_clipped_or_zero_floored(self):
        g=graph([('a','request')],[('root:start','a',0),('a','root:done',0)]);g['nodes'][1]['original_output_budget']=262135
        with self.assertRaises(AssertionError):GraphReplay([g],concurrency=1,start=0)
        g['nodes'][1]['original_output_budget']=0
        with self.assertRaises(AssertionError):GraphReplay([g],concurrency=1,start=0)
    def test_actual_completion_replaces_original_server_time(self):
        g=graph([('a','request'),('b','request')],[('root:start','a',0),('a','b',2),('b','root:done',0)])
        e=GraphReplay([g],concurrency=1,start=0);a=e.ready_requests(0)[0];e.complete_request(a['handle'],end_monotonic=1,status='success');self.assertEqual([x['node_id']for x in e.ready_requests(3)],['b'])
if __name__=='__main__':unittest.main(verbosity=2)
