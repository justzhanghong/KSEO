import contextlib
import io
import tempfile
import textwrap
import unittest
from pathlib import Path

from kseo.cli import main
from kseo.util import KSEOError, file_digest, read_json, write_json
from kseo.workflows.single_node import SingleNodeRunner


ADAPTER = """
import hashlib
import json
import os
from pathlib import Path

run = Path(os.environ["KSEO_RUN_DIR"])
stage = os.environ["KSEO_SERVING_STAGE"]
out = Path(os.environ["KSEO_STAGE_DIR"])
task = json.loads(Path(os.environ["KSEO_SERVING_CONTRACT"]).read_text())
identity = json.loads(Path(os.environ["KSEO_IDENTITY_PATH"]).read_text())
upstream = json.loads(Path(os.environ["KSEO_UPSTREAM_PATH"]).read_text())

with (run / "calls").open("a") as log:
    print(stage, file=log)
assert Path(os.environ["KSEO_B300_RUN_DIR"]).parent == Path(task["b300_root"])
assert Path(os.environ["KSEO_B300_STAGE_DIR"]).parent == Path(os.environ["KSEO_B300_RUN_DIR"])
assert set(identity["inputs"]) == set(upstream)

result = dict(kind="measured", run_id=os.environ["KSEO_RUN_ID"], identity=identity, evidence=[])


def evidence(name, text):
    path = out / name
    path.write_text(text)
    result["evidence"].append(dict(path=name, sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    return name


def requests(name, elapsed, mismatch=False):
    return evidence(name, json.dumps(dict(
        request_id="one", request_sha256=("b" if mismatch else "a") * 64, input_tokens=367443,
        max_tokens=128, output_tokens=128, success=True, e2e_seconds=elapsed
    )) + "\\n")


if stage == "baseline":
    result["requests"] = requests("baseline.jsonl", 10)
elif stage == "profile":
    assert list(upstream) == ["baseline"]
    result.update(component_ms={"decode": 3000, "prefill": 2000}, hotspot="decode",
                  analysis="The decode segment occupies three seconds in the fixture.",
                  timing_evidence=evidence("profile.json", "{}"))
    if task.get("fixture", {}).get("pause"):
        (run / "pause.request").touch()
elif stage == "research":
    result.update(hotspot="decode", sources=[
        dict(url="https://example.com/upstream", revision="pinned", finding="Graph evidence",
             evidence=evidence("upstream.txt", "Graph fixture"))
    ], hypothesis="Avoid eager fallback")
elif stage == "optimize":
    assert list(upstream) == ["baseline", "profile", "research"]
    result.update(candidate_id="graph", change="Change graph range", configuration=evidence("candidate.json", "{}"))
elif stage == "correctness":
    evidence("correctness.json", "{}")
    result.update(speculation="real_rejection", checks={
        "generation": not task.get("fixture", {}).get("fail_correctness"), "numerical": True
    })
elif stage == "compare":
    result["pairs"] = [dict(baseline=requests(f"before-{i}.jsonl", 10),
                            candidate=requests(f"after-{i}.jsonl", 8, task.get("fixture", {}).get("mismatch", False)))
                       for i in range(3)]
elif stage == "cleanup":
    result["released_gpu_keys"] = identity["scope"]["gpu_keys"]
    evidence("gpu-release.json", "{}")

(out / "result.json").write_text(json.dumps(result))
"""


class SingleNodeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        adapter = self.root / "adapter.py"
        adapter.write_text(textwrap.dedent(ADAPTER))
        source = self.root / "asset.txt"
        source.write_text("frozen fixture")
        reference = dict(path=str(source), sha256=file_digest(source))
        command = dict(command=["{python}", str(adapter)], timeout_seconds=5)
        self.task = dict(
            schema_version=1, workflow="best", mode="measured", acceptance_profile="single_node_latency_v1",
            baseline_scope=dict(model="Kimi", model_revision="model", draft_revision="draft", source_revision="source",
                                case_id="c6", reference_url="https://example.com/point",
                                recipe_url="https://example.com/recipe", image="example@sha256:" + "a" * 64,
                                concurrency=6, context_tokens=1048576, speculation="real_rejection"),
            resources=dict(node="one", keys=["one:GPU-1"], lock_dir=str(self.root / "locks")),
            b300_root="/data/b300/zhanghong/deploy_agent/best_kimi_k31_b300_v1", source_dir=str(self.root),
            assets={name: reference for name in ("recipe", "workload", "validator")},
            correctness_checks=["generation", "numerical"],
            adapters={name: command for name in
                      ("baseline", "profile", "research", "optimize", "correctness", "compare", "cleanup")},
        )
        self.task_path = self.root / "contract.json"
        self.run_dir = self.root / "run"

    def calls(self, run=None):
        return ((run or self.run_dir) / "calls").read_text().splitlines()

    def run_new(self):
        write_json(self.task_path, self.task)
        return SingleNodeRunner(self.run_dir).run(self.task_path)

    def test_build_missing_baseline_and_run_cli(self):
        self.task["baseline_bundle"] = dict(path=str(self.root / "missing.json"), sha256="a" * 64)
        write_json(self.task_path, self.task)
        output = self.root / "audit.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["best", str(self.task_path), "--run-dir", str(self.run_dir)]), 0)
            self.assertEqual(main(["serving-audit", str(self.run_dir), "--out", str(output)]), 0)
        self.assertEqual(self.calls(), ["baseline", "profile", "research", "optimize", "correctness", "compare", "cleanup"])
        audit = read_json(output)
        self.assertEqual(audit["outcome"], "candidate_improved")
        self.assertAlmostEqual(audit["results"]["compare"]["summary"]["reduction_fraction"], 0.2)
        raw = (self.run_dir / audit["results"]["compare"]["path"]).with_name("before-0.jsonl")
        raw.write_text("changed")
        with self.assertRaisesRegex(KSEOError, "摘要不符"):
            SingleNodeRunner(self.run_dir).audit()

    def test_import_verified_baseline(self):
        first = self.run_new()
        archived = first["results"]["baseline"]
        self.task["baseline_bundle"] = dict(path=str(self.run_dir / archived["path"]), sha256=archived["sha256"])
        self.run_dir = self.root / "reuse"
        second = self.run_new()
        self.assertNotIn("baseline", self.calls())
        self.assertTrue(second["results"]["baseline"]["imported"])
        self.assertTrue(SingleNodeRunner(self.run_dir).audit()["passed"])

    def test_resume_preserves_valid_prior_stages(self):
        self.task["fixture"] = dict(pause=True)
        first = self.run_new()
        self.assertEqual(first["status"], "PAUSED")
        (self.run_dir / "pause.request").unlink()
        resumed = SingleNodeRunner(self.run_dir).run()
        self.assertEqual(resumed["results"]["profile"], first["results"]["profile"])
        self.assertEqual(self.calls(), ["baseline", "profile", "cleanup", "research", "optimize", "correctness", "compare", "cleanup"])

    def test_invalid_candidate_does_not_start_performance(self):
        self.task["fixture"] = dict(fail_correctness=True)
        final = self.run_new()
        self.assertEqual(final["outcome"], "baseline_retained_correctness")
        self.assertNotIn("compare", self.calls())
        self.assertTrue(SingleNodeRunner(self.run_dir).audit()["passed"])

    def test_compare_rejects_different_request(self):
        self.task["fixture"] = dict(mismatch=True)
        with self.assertRaisesRegex(KSEOError, "请求原文"):
            self.run_new()
        self.assertEqual(self.calls()[-1], "cleanup")
        self.assertFalse(SingleNodeRunner(self.run_dir).audit()["passed"])

    def test_invalid_import_is_replaced_with_measured_baseline(self):
        invalid = self.root / "invalid.json"
        write_json(invalid, ["invalid receipt"])
        self.task["baseline_bundle"] = dict(path=str(invalid), sha256=file_digest(invalid))
        state = self.run_new()
        self.assertEqual(self.calls()[0], "baseline")
        self.assertFalse(state["results"]["baseline"]["imported"])
        issue = next(self.run_dir.glob("steps/baseline-*/baseline-import.json"))
        self.assertIn("来源", read_json(issue)["reason"])

    def test_public_replay_receives_distinct_verdict(self):
        self.task["baseline_scope"]["speculation"] = "golden_acceptance"
        self.assertEqual(self.run_new()["outcome"], "candidate_faster_public_replay")
