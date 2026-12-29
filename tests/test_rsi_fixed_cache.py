"""CPU fixtures for the fixed business matrix. No service traffic."""
import unittest

from tools.rsi_fixed_cache import audit, compare


def fixture(side="a", workers=2):
    instances = [f"server-{n}" for n in range(workers)]
    profile = dict(instances=instances, arm=side, cards=[2, 3, 4, 5], host="test",
                   gateway="entry", workload="text", topology=str(workers), artifact=side)
    points = []
    for c in (261, 351):
        for pct in (0, 80, 95):
            offset = ((0 if side == "a" else 6) + len(points)) * 3 * 10**9
            data = []
            for n in range(3*c):
                wave = n//c
                data.append(dict(id=f"{side}/{c}/{pct}/{n}", sample=str(n), input_digest=str(n),
                                 status="ok", sent_ns=offset+1+wave*10**9, end_ns=offset+1+(wave+1)*10**9,
                                 instance=instances[n % workers], gateway="entry", input=100000,
                                 output_budget=768, output=768, cached=pct*1000))
            points.append(dict(scope="cluster", concurrency=c, target_percent=pct, gateway="entry",
                               workload="text", topology=str(workers), artifact=side, all_caches_reset=True,
                               warmup_excluded=True, reset_instances=instances.copy(), requests=data))
    return dict(identity=profile, points=points)


class FixedCache(unittest.TestCase):
    def setUp(self):
        self.unit = fixture()
        self.points = self.unit["points"]
        self.point = self.points[0]
        self.rows = self.point["requests"]

    def review(self):
        return audit(self.unit["identity"], self.points)[0]

    def test_cluster_aggregate_and_topology_change(self):
        result = compare(self.unit, fixture("b", 1))
        self.assertIsNone(result["score"])
        for arm in result["arms"]:
            self.assertEqual(arm["submitted"], 5508)
            self.assertTrue(arm["all_requests_conform"])
            self.assertFalse(arm["saturation_verified"])
            self.assertFalse(arm["standard_900s_verified"])
            self.assertEqual([p["peak"] for p in arm["fixed_points"]], [261]*3 + [351]*3)
            self.assertEqual(arm["fixed_points"][0]["measured_tokens_per_second"], 261*768)

    def test_no_mixing_case_scope_or_backends(self):
        for changes in (dict(concurrency=21), dict(scope="instance"), dict(concurrency=True),
                        dict(target_percent=False), dict(topology="new"), dict(artifact="unknown"),
                        dict(warmup_excluded=1), dict(reset_instances=["server-0"]),
                        dict(all_caches_reset=False), dict(gateway="direct")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                audit(self.unit["identity"], [dict(self.point, **changes)]+self.points[1:])
        with self.assertRaises(ValueError):
            audit(self.unit["identity"], self.points[:-1])
        with self.assertRaises(ValueError):
            audit(self.unit["identity"], self.points[:-1]+[self.point])

    def test_target_is_per_request(self):
        first, second = self.points[1]["requests"][:2]
        first["cached"], second["cached"] = 81024, 78976
        self.assertTrue(self.review()["all_requests_conform"])
        first["cached"], second["cached"] = 81025, 78975
        self.assertEqual(self.review()["fixed_points"][1]["cache_outside_band"], 2)
        self.rows[0]["cached"] = 1
        self.assertEqual(self.review()["fixed_points"][0]["cache_outside_band"], 1)

    def test_errors_and_short_replies(self):
        self.rows[0].update(status="timeout")
        self.rows[1].update(output=767)
        result = self.review()
        self.assertFalse(result["all_requests_conform"])
        first = result["fixed_points"][0]
        self.assertEqual(first["failures"], {"timeout": 1})
        self.assertEqual(first["short_outputs"], 1)
        self.assertEqual(first["complete_outputs"], 781)
        for row in self.rows:
            row.update(status="oom")
        failed = self.review()["fixed_points"][0]
        self.assertEqual(failed["failures"], {"oom": 783})
        self.assertEqual(failed["measured_tokens_per_second"], 0)
        self.assertIsNone(failed["cache_min"])

    def test_per_request_and_peak(self):
        pristine = self.rows[0].copy()
        for changes in [dict(cached=True), dict(input=99999), dict(output_budget=767),
                        dict(sent_ns=0), dict(instance="missing"), dict(gateway="direct"),
                        dict(id=self.rows[1]["id"]), dict(sample=self.rows[1]["sample"]),
                        dict(end_ns=10**9+2)]:
            self.rows[0] = dict(pristine, **changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.review()
        self.rows[0] = pristine
        self.points[1]["requests"][0]["id"] = pristine["id"]
        with self.assertRaises(ValueError):
            self.review()

    def test_no_overlapping_windows(self):
        self.points[1]["requests"][0]["sent_ns"] -= 1
        with self.assertRaisesRegex(ValueError, "未排空"):
            self.review()
        self.points[1]["requests"][0]["sent_ns"] += 1
        other = fixture("b")
        other["points"][0]["requests"][0]["sent_ns"] -= 1
        with self.assertRaisesRegex(ValueError, "先后顺序"):
            compare(self.unit, other)
        with self.assertRaisesRegex(ValueError, "先后顺序"):
            compare(fixture("b"), self.unit)

    def test_missing_instance_or_lost_row(self):
        for item in self.rows:
            item["instance"] = "server-0"
        with self.assertRaisesRegex(ValueError, "入口未覆盖"):
            self.review()
        self.rows.pop()
        with self.assertRaisesRegex(ValueError, "请求规模"):
            self.review()

    def test_unpaired(self):
        for changes in [dict(cards=[2,3,4,7]),dict(host="another"),dict(arm="a"),dict(workload="other")]:
            other = fixture("b")
            other["identity"].update(changes)
            with self.assertRaises(ValueError):
                compare(self.unit, other)
        other = fixture("b")
        other["points"][0]["requests"][2]["input_digest"] = "different"
        with self.assertRaises(ValueError):
            compare(self.unit, other)
