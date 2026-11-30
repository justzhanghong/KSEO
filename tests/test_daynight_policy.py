"""CPU checks of schedule boundaries and paired resource intentions; no live actuation."""
import contextlib
import copy
from datetime import datetime
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

E = Path(__file__).resolve().parents[1] / "examples/single-node-kv/elastic"
spec = importlib.util.spec_from_file_location("daynight_plan", E / "plan.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class DaynightPolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads((E / "three-node-daynight.json").read_text())

    def at(self, instant):
        return mod.decide(self.policy, datetime.fromisoformat(instant))

    def test_exact_daily_boundaries_and_overnight(self):
        for instant, count in [("2026-12-01T06:59:59+08:00", 1), ("2026-12-01T07:00:00+08:00", 3),
                               ("2026-12-01T21:59:59+08:00", 3), ("2026-12-01T22:00:00+08:00", 1),
                               ("2026-12-02T00:00:00+08:00", 1)]:
            self.assertEqual(self.at(instant)["desired_replicas"], count)

    def test_utc_conversion_and_weekend_use_shanghai_clock(self):
        self.assertEqual(self.at("2026-11-30T23:00:00+00:00")["desired_replicas"], 3)
        self.assertEqual(self.at("2026-12-01T14:00:00+00:00")["desired_replicas"], 1)
        self.assertEqual(self.at("2026-12-06T10:00:00+08:00")["desired_replicas"], 3)
        with self.assertRaisesRegex(ValueError, "UTC"):
            self.at("2026-12-01T07:00:00")

    def test_every_provider_follows_its_worker_and_only_anchor_keeps_control(self):
        for instant, capacity in [("2026-12-01T10:00:00+08:00", 6144), ("2026-12-01T23:00:00+08:00", 2048)]:
            plan = self.at(instant)
            self.assertEqual(plan["nominal_pool_gib"], capacity)
            self.assertFalse(plan["nominal_capacity_is_measured"])
            for unit in plan["desired_node_units"]:
                self.assertEqual(unit["vllm"], unit["provider"])
                self.assertEqual(unit["global_control"], "running" if unit["node"] == self.policy["anchor"] else "absent")
        night = self.at("2026-12-01T23:00:00+08:00")
        self.assertEqual(night["desired_active_nodes"], [self.policy["anchor"]])
        self.assertEqual(len(night["nodes_to_release"]), 2)
        steps = night["stop_order"]
        self.assertLess(steps.index("drain_inflight_model_requests_and_stop_vllm"), steps.index("close_local_provider_and_release_memory"))
        self.assertTrue(steps[-1].startswith("handoff_node_only_after"))
        self.assertEqual(night["handoff_status"], "not_verified")

    def test_budget_references_pin_three_or_one_without_claiming_actuation(self):
        for instant, count in [("2026-12-01T10:00:00+08:00", 3), ("2026-12-01T23:00:00+08:00", 1)]:
            plan = self.at(instant)
            self.assertEqual(plan["total_budget_nodes"], 5)
            self.assertEqual(plan["available_node_count"], 3)
            self.assertEqual(len(plan["desired_node_units"]), 3)
            bounds = plan["native_planner_budget_reference_only"]
            self.assertEqual(bounds["min_endpoint"], count)
            self.assertEqual(bounds["min_gpu_budget"], count * 8)
            self.assertEqual(bounds["max_gpu_budget"], count * 8)
            self.assertFalse(bounds["applied"])
            self.assertIsNone(plan["drain_lead_seconds"])
            self.assertEqual(plan["execution_status"], "plan_only_not_executed")

    def test_conflicting_or_falsely_bound_policy_is_rejected(self):
        for key, value in [("nodes", ["same", "same"]), ("anchor", "absent"), ("day_replicas", 5), ("total_budget_nodes", 2),
                           ("night_replicas", 0), ("pool_gib_per_node", True), ("actuator", "already_verified"),
                           ("provider_lifecycle", "keep_alive_on_retired_nodes"), ("drain_lead_seconds", -1)]:
            policy = copy.deepcopy(self.policy)
            policy[key] = value
            with self.assertRaises(ValueError):
                mod.validate(policy)

    def test_cli_preparation_is_isolated_frozen_and_never_executes_or_connects(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = []
            with patch("subprocess.run", side_effect=AssertionError("no process execution")), patch("socket.create_connection", side_effect=AssertionError("no network")):
                for _ in range(2):
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(mod.main(["--at", "2026-12-01T22:00:00+08:00", "--task-root", str(root)]), 0)
                    paths.append(Path(out.getvalue().strip()))
            self.assertNotEqual(paths[0], paths[1])
            for run in paths:
                manifest = json.loads((run / "manifest.json").read_text())
                self.assertEqual(manifest["policy_sha256"], hashlib.sha256((run / "policy.json").read_bytes()).hexdigest())
                self.assertEqual(manifest["plan_sha256"], hashlib.sha256((run / "plan.json").read_bytes()).hexdigest())
                self.assertEqual(manifest["deployments_started"], 0)
