"""纯 CPU，回执均为虚构。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kseo import public_eval as adapter, validation, demo
from kseo.runner import Runner
from kseo.util import KSEOError, read_json, write_json


class PublicTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.frozen = dict(fixed_concurrency=16, contract_sha256="1"*64, endpoint_sha256="2"*64,
                           run_id="S0", baseline_tpgs=10, manifest_sha256="3"*64,
                           vllm_correct=1253, vllm_raw_sha256="a"*64)
        path = self.root / "frozen.json"
        write_json(path, self.frozen)
        self.spec = adapter.contract(path, None, dict(thinking="no_think", context_limit=131072,
                                                    output_limit="fixed", first_max_output_tokens=32768, retry_policy="none"))
        self.identity = {"phase": "candidate", "trial_id": "mock"}
        self.common = dict(run_id="local", raw_sha256="a"*64, service_sha256="b"*64,
                           contract_sha256="1"*64)
        self.speed = dict(self.common, fixed_concurrency=16, observed_concurrency=16, closed_loop=True,
                          window_ms=900000, gpu_count=4, endpoint_sha256="2"*64,
                          requests=31, completed_in_window=29, drained=2, failed_requests=0,
                          input_tokens=32000, output_tokens=4000, tpgs=10, parents_ok=True,
                          unique_ok=True, usage_ok=True, window_ok=True, drain_ok=True,
                          integrity_ok=True, registration_ok=True, frozen_schedule_ok=True)
        self.math = dict(self.common, samples=1319, vllm_correct=1253, vllm_raw_sha256="a"*64, manifest_sha256="3"*64, correct=1227, wrong=91,
                         unparseable=1, failed_requests=0, timeout_seconds=1800, peak_inflight=48,
                         review="not_required", enable_thinking=False, missing=0, duplicates=0,
                         timeouts=0, truncated=0, thinking_drift=0, first_attempt_only=True,
                         generation_ok=True, ids_ok=True, integrity_ok=True, semantic_ok=True)

    def ingest(self, stage, **changes):
        path = self.root / "result.json"
        summary = dict(self.speed if stage == "benchmark" else self.math, **changes)
        write_json(path, dict(schema_version=1, identity=self.identity, stage=stage,
                              kind="measured", summary=summary))
        return validation.ingest_stage(path, self.identity, "measured", stage, self.spec)

    def test_integer_cutoffs_and_review(self):
        for n, status, expected in [(1226, "not_required", False), (1227, "not_required", True),
                                    (1279, "not_required", True), (1280, "pending", False),
                                    (1280, "approved", False), (1280, "rejected", False)]:
            with self.subTest(n=n, status=status):
                result = self.ingest("quality", correct=n, wrong=1318-n, review=status,
                                     independent_review=True, reviewed_sha256="a"*64)
                self.assertEqual(result["accuracy"], n / 1319)
                self.assertEqual(result["review"], status)
                self.assertEqual(result["passed"], expected)
        for review in ("not_required", "approved", None):
            with self.assertRaises(KSEOError):
                self.ingest("quality", correct=1280, wrong=38, review=review)

    def test_quality_fail_closed(self):
        for key in ("missing", "duplicates", "timeouts", "truncated", "thinking_drift"):
            self.assertFalse(self.ingest("quality", **{key: 1})["passed"])
        for key in ("first_attempt_only", "generation_ok", "ids_ok", "semantic_ok", "integrity_ok"):
            self.assertFalse(self.ingest("quality", **{key: False})["passed"])
        self.assertFalse(self.ingest("quality", enable_thinking=True)["passed"])
        self.assertFalse(self.ingest("quality", failed_requests=1, wrong=90)["passed"])
        for changes in (dict(correct=True), dict(samples=1318), dict(wrong=0),
                        dict(peak_inflight=49), dict(timeout_seconds=1799), dict(manifest_sha256="4"*64)):
            with self.assertRaises(KSEOError):
                self.ingest("quality", **changes)

    def test_fixed_window(self):
        result = self.ingest("benchmark")
        self.assertTrue(result["valid"])
        self.assertEqual(result["tpgs"], (32000 + 4000) / 900 / 4)
        self.assertEqual(result["drained"], 2)
        for key in ("parents_ok", "unique_ok", "usage_ok", "window_ok", "drain_ok",
                    "registration_ok", "integrity_ok", "frozen_schedule_ok"):
            self.assertFalse(self.ingest("benchmark", **{key: False})["valid"])
        self.assertFalse(self.ingest("benchmark", requests=32, failed_requests=1)["valid"])
        for changes in (dict(window_ms=900001), dict(observed_concurrency=15),
                        dict(fixed_concurrency=32), dict(gpu_count=2), dict(closed_loop=False),
                        dict(requests=29), dict(tpgs=40), dict(endpoint_sha256="0"*64)):
            with self.assertRaises(KSEOError):
                self.ingest("benchmark", **changes)

    def test_reuse_and_identity(self):
        for phase in ("baseline", "final"):
            self.identity["phase"] = phase
            with self.assertRaises(KSEOError):
                self.ingest("benchmark", run_id="S0")
            self.assertTrue(self.ingest("benchmark", run_id="S0", recomputed=True)["valid"])
        self.identity["phase"] = "baseline"
        with self.assertRaises(KSEOError):
            self.ingest("benchmark", recomputed=True)
        self.identity["phase"] = "candidate"
        results = dict(benchmark=self.ingest("benchmark"), quality=self.ingest("quality"))
        self.assertTrue(all(g["pass"] for g in validation.gates(results, self.spec)))
        self.assertEqual(validation.score(results, self.spec), 10)
        results["quality"]["run_id"] = "other"
        with self.assertRaises(KSEOError):
            validation.gates(results, self.spec)

    def test_clock_resume_and_late_promotion(self):
        runner = Runner(self.root)
        runner.config = dict(workflow="workflow-v1", resources=dict(gpu_count=4),
                             budget=dict(max_wall_seconds=43200, max_gpu_hours=48))
        runner.state = dict(elapsed_seconds=0, workflow_start=dict(wall=100, monotonic=10), best=None)
        with patch("kseo.runner.time.monotonic", return_value=3611), patch("kseo.runner.time.time", return_value=3701):
            self.assertEqual(runner.remaining(), 43200 - 3601)
            runner.state["charged_at"] = None
            runner.save()
        resumed = Runner(self.root)
        resumed.config = runner.config
        resumed.state = read_json(self.root / "state.json")
        with patch("kseo.runner.time.monotonic", return_value=43211), patch("kseo.runner.time.time", return_value=43301):
            self.assertEqual(resumed.remaining(), -1)
            trial = dict(status="VALID", score=10, directory="trial")
            resumed.consider(trial)
            self.assertNotIn("score", trial)
            self.assertIsNone(resumed.state["best"])

    def test_clock_regression(self):
        runner = Runner(self.root)
        runner.state = dict(workflow_start=dict(wall=50, monotonic=100), elapsed_seconds=100)
        with patch("kseo.runner.time.monotonic", return_value=5), patch("kseo.runner.time.time", return_value=200):
            runner.save()
        self.assertGreaterEqual(runner.state["elapsed_seconds"], 43200)

    def test_cleanup_charged_without_round_cap(self):
        for duration, expected in [(3601, "VALID"), (43201, "BUDGET_EXHAUSTED")]:
            with self.subTest(duration=duration):
                directory = self.root / str(duration)
                runner = Runner(directory)
                runner.lease = {"clean": True}
                runner.config = demo.task()
                runner.config.update(workflow="workflow-v1", validation=self.spec)
                runner.config["budget"].update(max_wall_seconds=43200, max_gpu_hours=48)
                runner.config["steps"] = [adapter.adapter_step({"public_evaluator": ["/mock"]}, stage)
                                          for stage in ("benchmark", "quality")]
                runner.state = dict(workflow_start=dict(wall=100, monotonic=10), elapsed_seconds=0,
                                    trials=[], run_id="fixture", best=None, config_dir=str(directory),
                                    contract_sha256="0"*64)
                outputs = dict(benchmark=self.ingest("benchmark"), quality=self.ingest("quality"))
                clock = [0]
                seen = []

                def fake_step(step, folder, variables, env, *, remaining):
                    stage = env["KSEO_STAGE"]
                    seen.append((stage, remaining))
                    if stage == "cleanup":
                        clock[0] = duration
                    else:
                        write_json(folder / "result.json", {})
                        clock[0] += 1800

                with patch("kseo.runner.time.monotonic", side_effect=lambda: clock[0] + 10), \
                     patch("kseo.runner.time.time", side_effect=lambda: clock[0] + 100), \
                     patch("kseo.runner.source.fork", return_value="synthetic"), \
                     patch("kseo.runner.source.assert_unchanged"), patch.object(runner, "check_tools"), \
                     patch("kseo.runner.execute", side_effect=fake_step), \
                     patch.object(validation, "ingest_stage", side_effect=lambda *args: outputs[args[3]]):
                    trial = runner.trial({}, "candidate", self.root, None, "CPU")
                    self.assertEqual(trial["status"], expected)
                    self.assertEqual(trial["cleanup"], "PASS")
                    self.assertEqual(trial["round_seconds"], duration)
                    self.assertEqual(seen[:2], [("benchmark", 43200), ("quality", 41400)])
                    if duration > 43200:
                        self.assertNotIn("score", trial)
                        runner.consider(trial)
                        self.assertIsNone(runner.state["best"])

    def test_recovery_and_unique_registration(self):
        current = self.ingest("benchmark")
        adapter.check_reuse(current, current)
        for key in ("service_sha256", "run_id", "raw_sha256", "tpgs"):
            with self.assertRaises(KSEOError):
                adapter.check_reuse(current, dict(current, **{key: "other"}))
        self.assertFalse(self.ingest("benchmark", registration_ok=False)["valid"])

    def test_thinking_and_search_locked(self):
        path = self.root / "frozen.json"
        for cfg in (dict(thinking="think", context_limit=131072),
                    dict(thinking="no_think", context_limit=4096)):
            with self.assertRaises(KSEOError):
                adapter.contract(path, None, cfg)
        for changes in (dict(fixed_concurrency=True), dict(search=True), dict(max_inflight=49)):
            write_json(path, dict(self.frozen, **changes))
            with self.assertRaises(KSEOError):
                adapter.contract(path, None, dict(thinking="no_think", context_limit=131072,
                                                    output_limit="fixed", first_max_output_tokens=32768, retry_policy="none"))

    def test_clock_recovery_cleanup(self):
        runner = Runner(self.root)
        runner.config = dict(mode="synthetic", workflow="workflow-v1", cleanup=dict(command=["/mock"]))
        trial = dict(id="t0001", directory="trials/t0001", status="VALID", score=9,
                     identity=self.identity)
        runner.state = dict(config_dir=str(self.root), active_trial=trial["id"], trials=[trial], elapsed_seconds=3601,
                            workflow_start=dict(wall=10, monotonic=10))
        runner.lease = {"clean": False}
        with patch("kseo.runner.recover_processes"), patch("kseo.runner.execute") as cleanup, \
             patch("kseo.runner.time.time", return_value=43211), \
             patch("kseo.runner.time.monotonic", return_value=43211):
            self.assertTrue(runner.recover())
            self.assertTrue(runner.recover())
            cleanup.assert_called_once()
        self.assertNotIn("score", trial)
        self.assertEqual(trial["cleanup"], "PASS")
        self.assertEqual(trial["status"], "INTERRUPTED")
        self.assertEqual(trial["budget_elapsed_seconds"], 43201)

    def test_unparseable_is_in_denominator(self):
        result = self.ingest("quality", unparseable=92, wrong=0)
        self.assertTrue(result["passed"])
        self.assertEqual(result["accuracy"], 1227 / 1319)

    def test_review_must_match_first_evidence(self):
        with self.assertRaises(KSEOError):
            self.ingest("quality", correct=1280, wrong=38, review="approved",
                        independent_review=True, reviewed_sha256="f"*64)

    def test_frozen_baseline_quality(self):
        self.identity["phase"] = "baseline"
        with self.assertRaises(KSEOError):
            self.ingest("quality", run_id="S0")
        with self.assertRaises(KSEOError):
            self.ingest("quality", run_id="S0", recomputed=True)
        self.assertTrue(self.ingest("quality", run_id="S0", recomputed=True, correct=1253, wrong=65)["passed"])

    def test_vllm_integer_reference(self):
        path = self.root / "frozen.json"
        gen = dict(thinking="no_think", context_limit=131072,
                                                    output_limit="fixed", first_max_output_tokens=32768, retry_policy="none")
        for bad in [1189, True, None, 1255.0, 1320]:
            write_json(path, dict(self.frozen, vllm_correct=bad))
            with self.assertRaises(KSEOError):
                adapter.contract(path, None, gen)
        for center in [1190, 1201, 1255, 1293, 1319]:
            write_json(path, dict(self.frozen, vllm_correct=center))
            self.spec = adapter.contract(path, None, gen)
            for offset in [-27, -26, 0, 26, 27]:
                n = center + offset
                if n > 1319:
                    continue
                result = self.ingest("quality", correct=n, wrong=1319-n, unparseable=0, vllm_correct=center,
                                     review="pending" if offset > 26 else "not_required")
                self.assertEqual(result["passed"], abs(offset) <= 26)
                self.assertAlmostEqual(result["delta_pp"], 100 * offset / 1319)
        with self.assertRaises(KSEOError):
            self.ingest("quality", vllm_raw_sha256="0"*64)

    def test_invalid_results_cannot_rank(self):
        for speed, quality in ((self.ingest("benchmark", drain_ok=False), self.ingest("quality")),
                               (self.ingest("benchmark"), self.ingest("quality", correct=1280,
                                                                     wrong=38, review="pending"))):
            decisions = validation.gates(dict(benchmark=speed, quality=quality), self.spec, phase="candidate")
            self.assertFalse(all(gate["pass"] for gate in decisions))
