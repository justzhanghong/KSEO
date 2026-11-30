"""CPU-only checks of reference identities, preparation and future runner gates."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/kimi-k31-b300"
SPEC = importlib.util.spec_from_file_location("kimi_b300_reference", EXAMPLE / "reproduce.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


class KimiB300ReproductionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def runtime(self, case, profile="published-synthetic"):
        runtime = mod.runtime_template(case, profile)
        runtime.update(endpoint="http://localhost:19181", server_metrics="http://localhost:7500/metrics",
                       deployment_id="cpu-test-only", fresh_deployment=True,
                       model_revision="cpu-fixture-revision", model_files_manifest_sha256="a" * 64,
                       agentx_harness_version="cpu-fixture-version", network_fabric="cpu-fixture",
                       tokenizer=str(self.root))
        runtime["nodes"] = [f"cpu-node-{i}" for i in range(case["nodes"])]
        runtime["prefill_nodes"] = runtime["nodes"][:case["prefill_nodes"]]
        runtime["decode_nodes"] = runtime["nodes"][case["prefill_nodes"]:]
        binary = self.root / "mock-agentx"
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
        runtime["agentx_bin"] = str(binary)
        proof = self.root / "cpu-evidence.txt"
        proof.write_text("CPU fixture only; no real deployment or measured inference\n")
        for key in ["cold_start_evidence", "network_config_evidence"]:
            runtime[key] = {"path": str(proof), "sha256": mod.sha(proof)}
        return runtime

    def package(self, case_id=448204, profile="published-synthetic", budget=3):
        case, recipe = mod.load_case(case_id)
        run = mod.prepare(case, recipe, profile, self.root, budget)
        manifest = json.loads((run / "manifest.json").read_text())
        runtime = self.runtime(case, profile)
        runtime["effective_recipe"] = {"path": str(run / "selected.recipe.yaml"),
                                       "sha256": manifest["recipe_sha256"]}
        return case, run, manifest, runtime

    def test_six_published_points_and_raw_concurrencies(self):
        expected = [(448203, 1, 1, 1), (448204, 1, 2, 64), (448205, 1, 3, 20),
                    (448206, 1, 3, 48), (448207, 2, 3, 264), (448208, 4, 5, 660)]
        catalog = json.loads((EXAMPLE / "catalog.json").read_text())
        self.assertEqual([x["id"] for x in catalog["cases"]], [x[0] for x in expected])
        for case_id, p, d, concurrency in expected:
            with self.subTest(case_id=case_id):
                case, recipe = mod.load_case(case_id)
                self.assertEqual((case["prefill_nodes"], case["decode_nodes"], case["concurrency"]),
                                 (p, d, concurrency))
                self.assertEqual(case["gpus"], (p + d) * 8)
                self.assertIn("@sha256:", case["image"])
                self.assertEqual(recipe["dynamo"]["source"]["rev"], case["dynamo"])
                result = subprocess.run(["bash", "-n", str(EXAMPLE / case["script"])], capture_output=True)
                self.assertEqual(result.returncode, 0)

    def test_default_and_prepare_are_offline(self):
        # A subprocess invocation here would indicate accidental execution/download.
        with patch.object(mod.subprocess, "run", side_effect=AssertionError("must be offline")):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(mod.main(["--case", "448204"]), 0)
            self.assertEqual(json.loads(output.getvalue())["id"], 448204)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(mod.main(["--case", "448204", "prepare", "--task-root", str(self.root)]), 0)
        self.assertEqual(list(self.root.rglob("execution.json")), [])
        prepared = json.loads(next(self.root.rglob("manifest.json")).read_text())
        self.assertEqual(prepared["available_nodes"], 3)

    def test_prepare_all_six_has_unique_isolation_and_no_execution(self):
        for case_id in range(448203, 448209):
            case, recipe = mod.load_case(case_id)
            first = mod.prepare(case, recipe, "published-synthetic", self.root, 3)
            second = mod.prepare(case, recipe, "published-synthetic", self.root, 3)
            self.assertNotEqual(first, second)
            for run in (first, second):
                self.assertRegex(run.name, r"^\d{8}_\d{6}_[a-f0-9]{32}$")
                manifest = json.loads((run / "manifest.json").read_text())
                self.assertEqual(manifest["execution_status"], "prepared_not_executed")
                self.assertEqual(manifest["fits_available_nodes"], case["nodes"] <= 3)
                self.assertFalse((run / "execution.claim").exists())
                self.assertEqual(subprocess.run(["bash", "-n", str(run / "run-benchmark.sh")]).returncode, 0)

    def test_real_candidate_drops_synthetic_only_without_mutating_reference(self):
        for case_id in range(448203, 448209):
            case, recipe = mod.load_case(case_id)
            candidate = mod.make_recipe(recipe, "real-decoding-candidate")
            for key in recipe["roles"]:
                original = json.loads(recipe["roles"][key]["args"]["speculative-config"])
                changed = json.loads(candidate["roles"][key]["args"]["speculative-config"])
                self.assertEqual(original["synthetic_acceptance_length"], 4.16 if case_id == 448203 else 3.46)
                self.assertEqual(original["rejection_sample_method"], "synthetic")
                self.assertNotIn("synthetic_acceptance_length", changed)
                self.assertNotIn("rejection_sample_method", changed)
                self.assertEqual(changed["revision"], original["revision"])
                self.assertEqual(changed["num_speculative_tokens"], 7 if case_id == 448203 else 4)
            self.assertEqual(mod.make_recipe(recipe, "published-synthetic"), recipe)

    def test_empty_runtime_and_insufficient_resources_rejected(self):
        case, run, manifest, runtime = self.package()
        with self.assertRaises(ValueError):
            mod.validate_runtime(case, manifest, mod.runtime_template(case, manifest["profile"]), self.root)
        case, run, manifest, runtime = self.package(448208)
        with self.assertRaisesRegex(ValueError, "资源预算不足"):
            mod.validate_runtime(case, manifest, runtime, self.root)
        manifest["fits_available_nodes"] = True
        mod.validate_runtime(case, manifest, runtime, self.root)

    def test_gateway_wrong_versions_shared_nodes_and_warm_state_rejected(self):
        case, run, manifest, runtime = self.package()
        mod.validate_runtime(case, manifest, runtime, self.root)
        for field, value in [("endpoint", "http://localhost:19180"), ("image", "latest"),
                             ("fresh_deployment", False), ("model_revision", ""),
                             ("nodes", ["same"] * case["nodes"])]:
            with self.subTest(field=field):
                changed = dict(runtime, **{field: value})
                with self.assertRaises(ValueError):
                    mod.validate_runtime(case, manifest, changed, self.root)
        runtime["cold_start_evidence"]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            mod.validate_runtime(case, manifest, runtime, self.root)

    def test_future_runner_freezes_argv_env_and_does_not_declare_acceptance(self):
        case, run, manifest, runtime = self.package()
        path = self.root / "runtime.json"
        mod.dump(path, runtime)
        with patch.dict(os.environ, {"AIPERF_POISON_FROM_OTHER_TEST": "must-not-leak"}):
            with patch.object(mod.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as call:
                self.assertEqual(mod.benchmark(case, run, path), 0)
        argv = call.call_args.args[0]
        self.assertEqual(argv[argv.index("--concurrency") + 1], "64")
        self.assertEqual(argv[argv.index("--benchmark-duration") + 1], "3600")
        self.assertEqual(argv[argv.index("--public-dataset") + 1], case["dataset"])
        self.assertEqual(argv[argv.index("--random-seed") + 1], "42")
        env = call.call_args.kwargs["env"]
        self.assertNotIn("AIPERF_POISON_FROM_OTHER_TEST", env)
        self.assertEqual(env["AIPERF_HTTP_X_DYNAMO_SESSION_ID_FROM_CORRELATION_ID"], "true")
        for key in ["RESULT_DIR", "HF_HOME", "HF_HUB_CACHE", "TMPDIR", "XDG_CACHE_HOME"]:
            self.assertIn(run, Path(env[key]).parents)
        result = json.loads((run / "execution.json").read_text())
        self.assertEqual(result["status"], "process_completed")
        self.assertEqual(result["production_acceptance"], "not_tested")
        with self.assertRaises(FileExistsError):
            mod.benchmark(case, run, path)

    def test_failed_process_and_reused_deployment_preserve_records(self):
        case, run, manifest, runtime = self.package()
        path = self.root / "runtime.json"
        mod.dump(path, runtime)
        with patch.object(mod.subprocess, "run", return_value=subprocess.CompletedProcess([], 7)):
            self.assertEqual(mod.benchmark(case, run, path), 7)
        self.assertEqual(json.loads((run / "execution.json").read_text())["status"], "failed")
        case, another, manifest, same_deployment = self.package()
        mod.dump(path, same_deployment)
        with self.assertRaises(FileExistsError):
            mod.benchmark(case, another, path)
        self.assertTrue((run / "execution.json").exists())

    def test_source_mutation_rejected(self):
        with patch.object(mod, "sha", return_value="not-the-source-hash"):
            with self.assertRaisesRegex(ValueError, "来源快照摘要不符"):
                mod.load_case(448204)


if __name__ == "__main__":
    unittest.main()
