import unittest

from tools.rsi_cluster_scan import audit


class ClusterScope(unittest.TestCase):
    def setUp(self):
        self.profile = dict(input=100000, output=768, topology="pair", instances=["a", "b"],
                            gateway="edge", workload="cold")
        self.rows = [dict(id=name, instance=name, input=100000, cached=0, output=768, gateway="edge",
                          sent_ns=20, first_ns=50, end_ns=100, status="ok") for name in ["a", "b"]]
        self.point = dict(concurrency=2, scope="cluster", topology="pair", gateway="edge", workload="cold",
                          start_ns=1, stop_ns=1200 * 10**9 + 1, requests=self.rows,
                          cold_members=["a", "b"], shared_cache_reset=True)

    def test_entry_sum(self):
        result = audit(self.profile, [self.point])
        self.assertEqual(result["points"][0]["output_tokens_per_second"], 2 * 768 / 1200)
        self.assertFalse(result["higher_load_measured"])
        self.assertTrue(result["saturation_review_required"])

    def test_no_single_instance_or_inflated_concurrency(self):
        for changes in [dict(scope="instance"), dict(concurrency=4), dict(cold_members=["a"]),
                        dict(gateway="other"), dict(requests=self.rows[:1], concurrency=1),
                        dict(shared_cache_reset=False), dict(stop_ns=10)]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                audit(self.profile, [dict(self.point, **changes)])

    def test_no_shortening_or_replay(self):
        for changes in [dict(output=256), dict(input=32768), dict(id="b"), dict(instance="unregistered")]:
            rows = [dict(self.rows[0], **changes), self.rows[1]]
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                audit(self.profile, [dict(self.point, requests=rows)])
        with self.assertRaises(ValueError):
            audit(self.profile, [self.point, self.point])

    def test_failure_is_retained(self):
        self.rows[1]["status"] = "timeout"
        result = audit(self.profile, [self.point])["points"][0]
        self.assertEqual(result["errors"], {"timeout": 1})
        self.assertEqual(result["succeeded"], 1)
        self.assertEqual(result["requests"], 2)
        self.assertEqual(result["output_tokens_per_second"], 768 / 1200)

    def test_fresh_trial_ids_and_concurrency(self):
        offset = self.point["stop_ns"]
        rows = [dict(row, **{name: row[name] + offset for name in ["sent_ns", "first_ns", "end_ns"]})
                for row in self.rows]
        another = dict(self.point, start_ns=1 + offset, stop_ns=2 * offset, requests=rows)
        with self.assertRaisesRegex(ValueError, "request replay"):
            audit(self.profile, [self.point, another])
        for row in rows:
            row["id"] += "-next"
        with self.assertRaisesRegex(ValueError, "repeated valid point"):
            audit(self.profile, [self.point, another])
        rows[1].update(sent_ns=offset + 105, first_ns=offset + 125, end_ns=offset + 150)
        another["concurrency"] = 1
        self.assertEqual(len(audit(self.profile, [self.point, another])["points"]), 2)
