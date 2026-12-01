"""独立CPU调度回归；本地HTTP服务是手写synthetic，不是模型测量。"""
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import urllib.request

from kseo import serving_replay_scheduler as scheduler


def plan(specs):return [dict(ordinal=n,request_id='r'+str(n),session=s,scheduled_seconds=t) for n,(s,t) in enumerate(specs)]


class SchedulerTests(unittest.TestCase):
    def test_ready_heap_avoids_blocked_session_head_of_line(self):
        rows=plan([('a',0),('a',.001),('b',.002)]);p=scheduler.SessionPlan(rows,1)
        self.assertEqual(p.take(0)['ordinal'],0);self.assertIsNone(p.take(.001))
        other=p.take(.002);self.assertEqual(other['ordinal'],2)
        p.release(rows[0]);self.assertEqual(p.take(.003)['ordinal'],1)

    def test_rejects_duplicate_or_unordered_or_out_of_window_plan(self):
        for rows in [plan([('a',.2),('b',.1)]),plan([('a',1)]),[dict(ordinal=1,request_id='r',session='a',scheduled_seconds=0)]]:
            with self.assertRaises(ValueError):scheduler.SessionPlan(rows,1)
        rows=plan([('a',0),('b',0)]);rows[1]['request_id']='r0'
        with self.assertRaises(ValueError):scheduler.SessionPlan(rows,1)

    def execute(self,rows,*,duration=.15,concurrency=2,post=None,emit_event=None,load=None,allow_early_completion=False):
        self.events=[];self.results=[]
        return scheduler.run(rows,concurrency=concurrency,duration_seconds=duration,load_payload=load or (lambda r:r.copy()),post=post or (lambda payload,transport,deadline:dict(ok=True)),emit_event=emit_event or self.events.append,emit_result=self.results.append,allow_early_completion=allow_early_completion)

    def test_day0_returns_when_all_planned_requests_have_a_terminal(self):
        rows=plan([('a',0),('a',.002),('b',.003)])
        result=self.execute(rows,duration=3,allow_early_completion=True)
        self.assertEqual(result['completion_reason'],'all_requests_completed')
        self.assertTrue(result['coverage_complete'])
        self.assertFalse(result['load_window_completed'])
        self.assertLess(result['observed_window_end_monotonic'],result['deadline_monotonic'])
        self.assertEqual(len(self.results),3)

    def test_deadline_stops_new_attempts_and_naturally_drains(self):
        rows=plan([('a',0),('b',.01),('a',.02),('c',.03)])
        def post(payload,transport,deadline):time.sleep(.08);return dict(transport=transport)
        result=self.execute(rows,duration=.035,post=post,allow_early_completion=True)
        self.assertEqual(result['completion_reason'],'deadline_reached')
        self.assertTrue(result['load_window_completed']);self.assertFalse(result['coverage_complete'])
        self.assertEqual(result['attempted'],2);self.assertEqual(result['planned'],result['attempted']+len(result['unsent']))
        self.assertGreaterEqual(result['drained_monotonic'],result['deadline_monotonic'])
        self.assertEqual(len(self.results),2);self.assertEqual(result['retries'],0)
        self.assertTrue(all(e['monotonic']<result['deadline_monotonic'] for e in self.events if e['kind']=='http_attempt'))

    def test_one_session_never_overlaps_and_does_not_delay_other_ready_sessions(self):
        entered=[];exited={};guard=threading.Lock();active=0;peak=0
        def post(payload,transport,deadline):
            nonlocal active,peak
            with guard:entered.append((payload['ordinal'],time.perf_counter(),transport));active+=1;peak=max(peak,active)
            time.sleep(.04 if payload['ordinal']==0 else .008)
            with guard:exited[payload['ordinal']]=time.perf_counter();active-=1
            return dict(ok=True)
        rows=plan([('a',0),('a',.001),('b',.002),('c',.004)])
        result=self.execute(rows,post=post)
        order=[e[0] for e in entered];self.assertLess(order.index(2),order.index(1));self.assertLessEqual(peak,2)
        self.assertGreaterEqual(next(e[1] for e in entered if e[0]==1),exited[0])
        self.assertEqual(len({e[2] for e in entered}),4);self.assertTrue(result['coverage_complete'])
        self.assertGreaterEqual(result['observed_window_end_monotonic']-result['origin_monotonic'],.15)

    def test_slow_ledger_cannot_cause_post_after_deadline(self):
        posted=[]
        def emit(record):
            if record['kind']=='http_attempt':time.sleep(.06)
        result=self.execute(plan([('a',0)]),duration=.02,post=lambda *args:posted.append(args),emit_event=emit)
        self.assertFalse(posted);self.assertEqual(result['attempted'],0);self.assertEqual(len(result['unsent']),1)
        self.assertTrue(result['unsent'][0]['dispatch_intent_exists'])

    def test_unknown_local_failure_stops_new_attempts_without_retry(self):
        called=[]
        def post(payload,transport,deadline):called.append(payload);raise RuntimeError('synthetic unexpected local failure')
        result=self.execute(plan([('a',0),('b',0)]),concurrency=1,post=post)
        self.assertEqual(len(called),1);self.assertEqual(result['attempted'],1);self.assertEqual(len(result['unsent']),1)
        self.assertFalse(result['complete_evidence']);self.assertFalse(result['load_window_completed'])

    def test_actual_local_http_preserves_transport_ids_and_payloads(self):
        requests=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_):pass
            def do_POST(self):
                payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])));requests.append((payload,self.headers['X-Request-Id'],time.perf_counter()))
                content=json.dumps(dict(ordinal=payload['ordinal'])).encode();self.send_response(200);self.send_header('Content-Length',str(len(content)));self.end_headers();self.wfile.write(content)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        def post(payload,transport,deadline):
            req=urllib.request.Request(f'http://127.0.0.1:{server.server_port}',data=json.dumps(payload).encode(),headers={'X-Request-Id':transport,'Content-Type':'application/json'})
            with urllib.request.urlopen(req,timeout=2) as response:return json.load(response)
        rows=plan([('a',0),('a',.005),('b',.005)])
        result=self.execute(rows,duration=3,post=post,allow_early_completion=True)
        self.assertTrue(result['coverage_complete']);self.assertEqual(len(requests),3)
        self.assertEqual({p['request_id'] for p,_,_ in requests},{r['request_id'] for r in rows})
        self.assertEqual(len({transport for _,transport,_ in requests}),3)
        self.assertTrue(all(stamp>=result['origin_monotonic']+payload['scheduled_seconds'] for payload,_,stamp in requests))

if __name__=='__main__':unittest.main()
