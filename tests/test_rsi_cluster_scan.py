import unittest

from tools.rsi_cluster_scan import audit, propose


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

    def test_drain_lifetime_counts_only_towards_latency(self):
        stop = self.point["stop_ns"]
        self.rows[1].update(first_ns=stop - 100, end_ns=stop + 3000)
        result = audit(self.profile, [self.point])["points"][0]
        self.assertEqual((result["succeeded"], result["window_completions"], result["drained"]), (2, 1, 1))
        self.assertEqual(result["errors"], {})
        self.assertEqual(result["output_tokens_per_second"], 768 / 1200)
        self.assertGreater(result["ttft_p90_ms"], 1_000_000)

    def test_scope_and_interval_refinement(self):
        policy = dict(initial_step=16, ttft_ms=10000, tpot_ms=50)

        def point(c, first):
            return dict(concurrency=c, window_completions=2, errors={}, ttft_p90_ms=first, tpot_p90_ms=46)

        points = [point(16, 9000), point(32, 12000)]
        self.assertEqual(propose(points, **policy)["next_load"], 24)
        points.append(point(24, 11000))
        self.assertEqual(propose(points, **policy)["next_load"], 20)
        points.append(point(20, 10100))
        self.assertEqual(propose(points, **policy)["bracket"], [16, 20])
        self.assertEqual(propose([point(4, 52000)], **policy)["state"], "no_passing_load")
        self.assertEqual(propose(points + [point(36, 1)], **policy)["state"], "non_monotone")
        self.assertEqual(propose([dict(points[0], errors={"OOM": 1})], **policy)["state"], "inspect_trace")
        with self.assertRaises(ValueError):
            propose([point(1, 1)], **policy)

    def test_distinguish_last_token_and_transport_drain(self):
        self.rows[1].update(last_ns=92, end_ns=120)
        self.rows[0].update(last_ns=92, end_ns=130)
        point = audit(self.profile, [self.point])["points"][0]
        self.assertAlmostEqual(point["tpot_p90_ms"], (92 - 50) / (1e6 * 767))
        self.rows[0]["last_ns"] = 200
        with self.assertRaises(ValueError):
            audit(self.profile, [self.point])

    def test_all_failed_keeps_evidence_and_stops(self):
        self.profile["scan_policy"] = dict(initial_step=4, ttft_ms=10000, tpot_ms=50)
        rows = [dict(row, id=str(i), status="timeout") for i, row in enumerate(self.rows * 2)]
        result = audit(self.profile, [dict(self.point, concurrency=4, requests=rows)])
        failed = result["points"][0]
        self.assertEqual(failed["errors"], {"timeout": 4})
        self.assertEqual(failed["success_rate"], 0)
        self.assertEqual(failed["output_tokens_per_second"], 0)
        for key in ("inverse_q90", "ttft_p90_ms", "tpot_p90_ms"):
            self.assertIsNone(failed[key])
        self.assertIsNone(result["observed_peak_concurrency"])
        self.assertFalse(result["higher_load_measured"])
        self.assertEqual(result["plan"], dict(state="inspect_trace", next_load=None))

    def test_bounded_scan_refines_below_resource_limit(self):
        policy = dict(initial_step=16, ttft_ms=10000, tpot_ms=50, max_load=28)
        passing = dict(concurrency=16, errors={}, window_completions=2,
                       ttft_p90_ms=100, tpot_p90_ms=45)
        last = dict(passing, concurrency=28)
        self.assertEqual(propose([passing], **policy)["next_load"], 28)
        self.assertEqual(propose([passing, last], **policy),
                         dict(state="resource_limit", next_load=None, passing_through=28))
        bad = dict(last, tpot_p90_ms=51)
        self.assertEqual(propose([passing, bad], **policy)["next_load"], 24)
        for cap in (True, 12, 26, 28.0):
            with self.assertRaises(ValueError):
                propose([], **dict(policy, max_load=cap))

    def test_profile_token_contract(self):
        for change in (dict(input=99999), dict(output=1), dict(output=768.0)):
            with self.assertRaises(ValueError):
                audit(dict(self.profile, **change), [self.point])
