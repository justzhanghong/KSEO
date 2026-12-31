import copy,unittest
from kseo.serving_curve import point_statistics,capacity_observation,next_concurrency
from kseo.util import KSEOError

class CurveTests(unittest.TestCase):
    def rows(self):
        return [dict(id='a',status='success',start_monotonic=100,end_monotonic=110,
                     first_output_monotonic=102,input_tokens=1000,output_tokens=201,cache_read_tokens=0),
                dict(id='b',status='success',start_monotonic=1299,end_monotonic=1320,
                     first_output_monotonic=1301,input_tokens=2000,output_tokens=401,cache_read_tokens=1500)]
    def point(self,rows=None,**kwargs):
        return point_statistics(self.rows() if rows is None else rows,
            **dict(window_start=100,window_end=1300,gpu_count=4,concurrency=2,**kwargs))
    def test_e2e_mean_ratio_inverse_and_fixed_window_excludes_drain_tokens(self):
        p=self.point();ratio=(10/201+21/401)/2
        self.assertAlmostEqual(p['interactivity_tokens_s_user'],1/ratio)
        self.assertNotAlmostEqual(p['interactivity_tokens_s_user'],1000/p['mean_tpot_ms'])
        self.assertEqual(p['total_tpgs'],1201/4800)
        self.assertEqual(p['late_completed_requests'],1)
        self.assertAlmostEqual(p['mean_ttft_seconds'],2)
        self.assertAlmostEqual(p['cache_hit_ratio'],.5)
        self.assertFalse(p['measurement_verified'])
    def test_late_latency_is_in_slo_and_errors_not_hidden(self):
        rows=self.rows();rows[1]['first_output_monotonic']=1319
        rows.append(dict(id='error',status='http_500',start_monotonic=200,end_monotonic=201))
        p=self.point(rows);self.assertFalse(p['latency_slo_pass']);self.assertEqual(p['failures'],{'http_500':1})
        self.assertAlmostEqual(p['success_rate'],2/3)
    def test_exact_boundaries_and_duplicate_requests(self):
        rows=self.rows();rows[0]['end_monotonic']=1300
        self.assertEqual(self.point(rows)['window_completed_requests'],1)
        for broken in [self.rows()+[self.rows()[0]], [dict(self.rows()[0],start_monotonic=1300)]]:
            with self.assertRaises(KSEOError):self.point(broken)
        with self.assertRaises(KSEOError):point_statistics(self.rows(),window_start=100,window_end=1299,gpu_count=4,concurrency=2)
    def test_no_saturation_claim_when_all_measured_points_pass(self):
        p=self.point();self.assertTrue(p['latency_slo_pass'])
        self.assertEqual(capacity_observation([p])['status'],'SATURATION_NOT_ESTABLISHED')
        failed=copy.deepcopy(p);failed.update(concurrency=4,latency_slo_pass=False)
        self.assertEqual(capacity_observation([p,failed])['slo_bracket'],[2,4])
    def test_single_output_has_no_zero_tpot(self):
        row=self.rows()[0];row['output_tokens']=1;p=self.point([row])
        self.assertIsNone(p['mean_tpot_ms']);self.assertFalse(p['latency_slo_pass']);self.assertEqual(p['output_lt2_excluded'],1)
    def test_coarse_to_fine_never_repeats_and_stops_at_adjacent_integer(self):
        points=[];seen=[]
        while True:
            plan=next_concurrency(points,initial_step=64)
            if plan['next_concurrency'] is None:break
            c=plan['next_concurrency'];self.assertNotIn(c,seen);seen.append(c)
            points.append(dict(concurrency=c,latency_slo_pass=c<=104,failures={},measurement_verified=True))
        self.assertEqual(seen,[64,128,96,112,104,108,106,105]);self.assertEqual(plan['slo_bracket'],[104,105])
        self.assertEqual(plan['step'],1)
    def test_reuse_odd_bracket_and_exact_agentx_cutoff(self):
        def plan(cases):
            return next_concurrency([dict(concurrency=c,latency_slo_pass=ok,failures={},measurement_verified=True)
                                     for c,ok in cases.items()],initial_step=64)
        self.assertEqual(plan({72:True,75:False})['next_concurrency'],73)
        self.assertEqual(plan({72:True,76:False,74:False})['next_concurrency'],73)
        self.assertEqual(plan({72:True,76:False,74:False,73:True})['slo_bracket'],[73,74])
        self.assertEqual(plan({73:False,74:True})['status'],'NON_MONOTONIC_REVIEW')
        with self.assertRaises(KSEOError):
            plan({0:False})
    def test_first_coarse_failure_searches_down_to_minimum(self):
        points=[];seen=[]
        while True:
            plan=next_concurrency(points,initial_step=64)
            if plan['next_concurrency'] is None:break
            c=plan['next_concurrency'];seen.append(c)
            points.append(dict(concurrency=c,latency_slo_pass=False,failures={},measurement_verified=True))
        self.assertEqual(seen,[64,32,16,8,4,2,1]);self.assertEqual(plan['status'],'NO_PASSING_POINT_AT_MINIMUM')
    def test_unverified_or_error_point_cannot_drive_scan(self):
        point=self.point();point['concurrency']=4
        self.assertEqual(next_concurrency([point],initial_step=64)['status'],'EVIDENCE_OR_TECHNICAL_FAILURE')
        for step in [0,2,6,12,63]:
            with self.assertRaises(KSEOError):next_concurrency([],initial_step=step)
