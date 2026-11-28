"""CPU localhost clock/metadata tests; no real model, GPU, or AIHub operations."""
from contextlib import contextmanager
from pathlib import Path
import base64
import email.utils
import hashlib
import http.server
import json
import tempfile
import threading
import time
import unittest

from kseo import serving_host_clock as clock
from kseo.serving_agentx_auditor import physical_clock_evidence


def save(path, value):
    path.write_text(json.dumps(value))
    return clock.asset(path)


def policy(url):
    return dict(profile=clock.PROFILE, health_url=url, max_abs_offset_seconds=15,
                max_offset_change_seconds=2,max_uncertainty_seconds=3)


class HostClockTests(unittest.TestCase):
    @contextmanager
    def server(self, mode='normal'):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def date_time_string(self, timestamp=None):
                return email.utils.formatdate(time.time()-8,usegmt=True)
            def do_GET(self):
                assert self.path == '/health'
                if mode == 'missing': self.send_response_only(200)
                else: self.send_response(200)
                if mode == 'duplicate': self.send_header('Date',self.date_time_string())
                self.send_header('Content-Length','0');self.end_headers()
            def do_POST(self): raise AssertionError('Clock observation must never POST')
        server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try: yield 'http://127.0.0.1:'+str(server.server_port)+'/health'
        finally: server.shutdown();server.server_close();thread.join()

    def test_actual_http_date_observes_stable_eight_second_offset(self):
        with tempfile.TemporaryDirectory() as temp,self.server() as url:
            root=Path(temp);left=clock.capture(url,root/'before.json');right=clock.capture(url,root/'after.json')
            result=clock.paired(left,right,policy(url),max_local_clock_change_seconds=1)
            self.assertLess(result['upper'],-5)
            self.assertGreater(result['lower'],-10)
            self.assertLess(result['upper']-result['lower'],3)

    def test_missing_and_duplicate_date_headers_are_rejected(self):
        for mode in ('missing','duplicate'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as temp,self.server(mode) as url:
                item=clock.capture(url,Path(temp)/'clock.json')
                with self.assertRaises(AssertionError): clock.bounds(item,policy(url),max_local_clock_change_seconds=1)

    def test_unowned_route_and_modified_capture_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp,self.server() as url:
            path=Path(temp)/'clock.json';item=clock.capture(url,path)
            with self.assertRaises(AssertionError): clock.bounds(item,policy(url+'/foreign'),max_local_clock_change_seconds=1)
            path.write_text(path.read_text()+'\n')
            with self.assertRaises(AssertionError): clock.bounds(item,policy(url),max_local_clock_change_seconds=1)

    def test_network_uncertainty_and_host_drift_do_not_get_implicit_relaxation(self):
        with tempfile.TemporaryDirectory() as temp,self.server() as url:
            root=Path(temp);left=clock.capture(url,root/'before.json');right=clock.capture(url,root/'after.json')
            value=clock.read_checked(right);value['controller_end_wall']+=30;value['controller_end_monotonic']+=30
            delayed=save(root/'delayed.json',value)
            with self.assertRaisesRegex(AssertionError,'uncertainty|offset'): clock.bounds(delayed,policy(url),max_local_clock_change_seconds=1)
            value=clock.read_checked(right)
            value['headers']=[[k,email.utils.formatdate(time.time()+2,usegmt=True) if k.lower()=='date' else v] for k,v in value['headers']]
            moved=save(root/'moved.json',value)
            with self.assertRaisesRegex(AssertionError,'drift'): clock.paired(left,moved,policy(url),max_local_clock_change_seconds=1)


class PhysicalClockTests(unittest.TestCase):
    def fixture(self,root,delay=0):
        url='http://CPU-clock-fixture/health';host=policy(url)
        profile=save(root/'profile.json',dict(backend=dict(health_url=url)))
        ready=save(root/'ready.json',dict(wall_time=88))
        parent=dict(pid=123,start_ticks='CPU_ONLY')
        config=dict(case_id='CPU_ONLY',parent_process=parent,observer_ready=ready,assets=dict(service_platform_config=profile))
        point=save(root/'point.json',config)
        contract=dict(point_config=point,service_platform_config=profile,host_clock_policy=host,
                      max_wall_clock_offset_change_seconds=1,host_clock_observations={},
                      backend_process_probe={},backend_probe_capture={})
        probes={}
        for side,when,observed,start,end in [('before',97,90,97.1,98.5+delay),
                                            ('after',121+delay,113.5+delay,121.1+delay,122+delay)]:
            value=dict(schema='owned_backend_clock_capture_v1',url=url,http_status=200,
                headers=[['Date',email.utils.formatdate(when-8,usegmt=True)]],body_base64='',
                body_sha256=hashlib.sha256(b'').hexdigest(),controller_start_wall=when,
                controller_end_wall=when+.01,controller_start_monotonic=when,controller_end_monotonic=when+.01)
            contract['host_clock_observations'][side]=save(root/('host-clock-'+side+'.json'),value)
            probes[side]=dict(observed_wall_time=observed)
            item=save(root/('probe-'+side+'.json'),probes[side]);contract['backend_process_probe'][side]=item
            receipt=dict(schema='agentx_backend_probe_capture_v1',side=side,case_id='CPU_ONLY',parent_process=parent,
                model_command='CPU-command',probe=item,worker_terminal=dict(exit_code=0,root_exit_code=0,owned_group_released=True),
                started_wall=start,finished_wall=end,started_monotonic=start,finished_monotonic=end)
            contract['backend_probe_capture'][side]=save(root/('backend-probe-'+side+'.json'),receipt)
        samples=[dict(wall_time=t,monotonic=t-50) for t in range(88,116+delay)]
        return dict(config=config,contract=contract,samples=samples,
                    metas=[dict(wall_start=100+delay,start_monotonic=100+delay,wall_end=120+delay,end_monotonic=120+delay)],
                    window=dict(origin_monotonic=100+delay),result=dict(drained_monotonic=120+delay),
                    probes=probes,cold=dict(model_command='CPU-command',ready_wall_time=95))

    def test_remote_clock_correction_accepts_original_causal_process_brackets(self):
        with tempfile.TemporaryDirectory() as temp:
            args=self.fixture(Path(temp))
            self.assertLess(args['probes']['before']['observed_wall_time'],args['cold']['ready_wall_time'])
            result=physical_clock_evidence(**args)
            self.assertLess(result['upper'],-5)

    def test_thirty_second_status_visibility_delay_keeps_clock_bounds_narrow(self):
        with tempfile.TemporaryDirectory() as temp:
            result=physical_clock_evidence(**self.fixture(Path(temp),delay=30))
            self.assertLess(result['upper']-result['lower'],3)

    def test_late_probe_or_missing_gpu_tail_is_rejected(self):
        for mode in ('probe','tail','clockjump','command'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as temp:
                root=Path(temp);args=self.fixture(root)
                if mode == 'probe':
                    path=root/'backend-probe-before.json';value=json.loads(path.read_text());value['finished_monotonic']=101
                    args['contract']['backend_probe_capture']['before']=save(path,value)
                elif mode == 'tail': args['samples']=args['samples'][:-10]
                elif mode == 'clockjump': args['samples'][-1]['monotonic']-=10
                else:
                    path=root/'backend-probe-after.json';value=json.loads(path.read_text());value['model_command']='other'
                    args['contract']['backend_probe_capture']['after']=save(path,value)
                with self.assertRaises(AssertionError): physical_clock_evidence(**args)


if __name__ == '__main__': unittest.main()
