"""Synthetic rendering fixtures only: no real measurement credit."""
import copy
import unittest
import xml.etree.ElementTree as ET

from kseo.serving_curve_plot import render_svg
from kseo.util import KSEOError


class CurvePlotTests(unittest.TestCase):
    def point(self, c, x=20., y=100., ttft=2., failures=None):
        return dict(identity=dict(workflow='best', active_gpu_count=2, gpu_uuids=['a', 'b'],
                                  deployment_id='synthetic-rendering-fixture'),
                    cache_epoch=f'fixture-epoch-{c}', point_audit=dict(sha256='a'*64),
                    report_independent_audit=dict(sha256='b'*64),
                    statistics=dict(concurrency=c, gpu_count=2, window_seconds=1200,
                                    measurement_verified=True, total_tpgs=y,
                                    p90_full_request_seconds_per_output_token=1/x if x else None,
                                    p90_interactivity_tokens_s_user=x,
                                    p90_ttft_seconds=ttft, p90_tpot_ms=20.,
                                    latency_slo_pass=ttft is not None and ttft <= 10,
                                    failures=failures or {}))

    def evidence(self, *points):
        return dict(kind='measured_partial', measurement_verified=True, points=list(points))

    def parse(self, evidence):
        return ET.fromstring(render_svg(evidence))

    def test_concurrency_order_survives_nonmonotonic_x_and_failing_points(self):
        svg = self.parse(self.evidence(self.point(64, 30., 120., 12.), self.point(4, 40.), self.point(32, 10.)))
        groups = [e for e in svg.iter() if 'data-concurrency' in e.attrib]
        self.assertEqual([e.attrib['data-concurrency'] for e in groups], ['4', '32', '64'])
        self.assertEqual(groups[-1].attrib['data-status'], 'SLO/admission fail')
        line = next(e for e in svg.iter() if e.tag.endswith('polyline'))
        xs = [float(p.split(',')[0]) for p in line.attrib['points'].split()]
        self.assertGreater(xs[0], xs[1]); self.assertLess(xs[1], xs[2])
        self.assertIn('including TTFT', render_svg(self.evidence(self.point(4))))

    def test_missing_latency_and_technical_error_break_line_without_fake_coordinate(self):
        points = [self.point(4), self.point(8, None, 0, None), self.point(12),
                  self.point(16, failures={'http_500': 1}), self.point(20)]
        svg = self.parse(self.evidence(*points))
        self.assertFalse(any(e.tag.endswith('polyline') for e in svg.iter()))
        groups = [e for e in svg.iter() if 'data-concurrency' in e.attrib]
        self.assertEqual(len(groups), 4)
        self.assertIn('Not plotted (no successful latency coordinate): C8', ''.join(svg.itertext()))
        self.assertEqual(groups[2].attrib['data-status'], 'technical review')

    def test_predeclared_admission_failure_is_retained_as_failed_capacity(self):
        p = self.point(4, failures={'http_429': 3})
        p['statistics'].update(failure_policy='kseo_admission_429_v1',
                               normal_overload_rejections={'http_429': 3}, technical_failures={})
        svg = self.parse(self.evidence(p))
        group = next(e for e in svg.iter() if 'data-concurrency' in e.attrib)
        self.assertEqual(group.attrib['data-status'], 'SLO/admission fail')

    def test_rejects_mixed_identity_repeated_concurrency_and_reused_epoch(self):
        a, b = self.point(4), self.point(8)
        variants = []
        q = copy.deepcopy(b); q['identity']['deployment_id'] = 'other'; variants.append([a, q])
        variants.append([a, copy.deepcopy(a)])
        q = copy.deepcopy(b); q['cache_epoch'] = a['cache_epoch']; variants.append([a, q])
        for points in variants:
            with self.subTest(points=points), self.assertRaises(KSEOError):
                render_svg(self.evidence(*points))

    def test_rejects_wrong_axis_slo_window_and_unverified_numeric_input(self):
        for key, value in [('p90_interactivity_tokens_s_user', 50.), ('latency_slo_pass', False),
                           ('window_seconds', 1201), ('measurement_verified', False),
                           ('total_tpgs', float('nan')), ('concurrency', 2)]:
            p = self.point(4); p['statistics'][key] = value
            with self.subTest(key=key), self.assertRaises(KSEOError):render_svg(self.evidence(p))
        for evidence in [self.evidence(), dict(self.evidence(self.point(4)), kind='synthetic'),
                         dict(self.evidence(self.point(4)), measurement_verified=False)]:
            with self.assertRaises(KSEOError):render_svg(evidence)

    def test_zero_throughput_with_valid_latency_is_not_missing_or_zero_capacity_claim(self):
        svg = self.parse(self.evidence(self.point(4, y=0)))
        self.assertTrue(any(e.attrib.get('data-concurrency') == '4' for e in svg.iter()))
        self.assertNotIn('saturation established', ''.join(svg.itertext()))


if __name__ == '__main__':
    unittest.main()
