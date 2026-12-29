import unittest
from kseo.serving_measure import quantile,summarize

class MeasurementTests(unittest.TestCase):
    def test_mean_interpolation_full_drain_and_actual_token_tpot(self):
        rows=[dict(request_id='a',status='completed',start_monotonic=1,first_output_monotonic=2,last_output_monotonic=3,end_monotonic=4,expected_input_tokens=100,input_tokens=100,output_tokens=256,cache_read_tokens=80),dict(request_id='b',status='completed',start_monotonic=1.5,first_output_monotonic=3.5,last_output_monotonic=5,end_monotonic=6,expected_input_tokens=100,input_tokens=100,output_tokens=256,cache_read_tokens=0)]
        summary=summarize(rows,dict(id='case',requests=2))
        self.assertTrue(summary['passed']);self.assertEqual(summary['ttft_ms']['mean'],1500);self.assertEqual(summary['window_seconds'],5);self.assertEqual(summary['output_tokens_per_second'],102.4);self.assertAlmostEqual(summary['tpot_ms']['mean'],1250/255);self.assertEqual(summary['reference_status'],'not_configured')
        with_refs=summarize(rows,dict(id='case',requests=2),references={'ttft_ms':1})
        self.assertTrue(with_refs['passed']);self.assertEqual(with_refs['reference_status']['ttft_ms']['mean'],'not_met')
        rows[0]['output_tokens']=255
        self.assertFalse(summarize(rows,dict(id='case',requests=2))['passed'])
    def test_failures_missing_duplicates_not_dropped(self):
        rows=[dict(request_id='a',status='failed',start_monotonic=1,end_monotonic=7),dict(request_id='a',status='failed',start_monotonic=2,end_monotonic=3)]
        s=summarize(rows,dict(id='case',requests=3));self.assertFalse(s['passed']);self.assertEqual(s['failed'],2);self.assertEqual(s['window_seconds'],6);self.assertIn('missing_or_duplicate_requests',s['errors'])

if __name__=='__main__':unittest.main()
