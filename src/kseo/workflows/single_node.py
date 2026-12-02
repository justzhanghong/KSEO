"""单机延迟优化。有缺口时实测基线，再分析、调研、验证候选。"""

from __future__ import annotations

import json
import re
import shutil
import statistics
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from ..config import validate_command
from ..executor import execute, recover_processes
from ..locking import file_lock, resource_locks
from ..serving_measure import quantile
from ..util import KSEOError, confined, digest, file_digest, finite, now, positive_int, read_json, write_json

PROFILE = "single_node_latency_v1"
STAGES = ("baseline", "profile", "research", "optimize", "correctness", "compare")
SHA256 = re.compile(r"[0-9a-f]{64}")


def nonempty(value, label):
    if not isinstance(value, str) or not value.strip():
        raise KSEOError(f"{label} 必须是非空字符串")
    return value


def url(value, label):
    parsed = urlsplit(nonempty(value, label))
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise KSEOError(f"{label} 必须是可追溯的 HTTP(S) URL")


def checked(root, reference):
    name = nonempty(reference.get("path"), "证据路径")
    path = confined(root, name)
    if not path.is_file() or file_digest(path) != reference.get("sha256"):
        raise KSEOError(f"证据不存在或摘要不符: {path}")
    return path


def validate_contract(task):
    if (task.get("schema_version"), task.get("workflow"), task.get("acceptance_profile"), task.get("mode")) != (
        1, "best", PROFILE, "measured"
    ):
        raise KSEOError("单机优化需要 measured best / single_node_latency_v1 合同")
    scope = task.get("baseline_scope", {})
    for key in ("model", "model_revision", "draft_revision", "source_revision", "case_id"):
        nonempty(scope.get(key), key)
    url(scope.get("reference_url"), "公开基线")
    url(scope.get("recipe_url"), "基线 recipe")
    if not re.search(r"@sha256:[0-9a-f]{64}$", nonempty(scope.get("image"), "基线镜像")):
        raise KSEOError("基线镜像必须固定 digest")
    positive_int(scope.get("concurrency"), "并发")
    positive_int(scope.get("context_tokens"), "模型原生上下文")
    if scope.get("speculation") not in ("golden_acceptance", "real_rejection"):
        raise KSEOError("必须分别冻结 golden acceptance 或真实接受／拒绝口径")

    resources = task.get("resources", {})
    node = nonempty(resources.get("node"), "单机节点身份")
    keys = resources.get("keys")
    if (not isinstance(keys, list) or not keys
            or any(not isinstance(key, str) or not key.startswith(node + ":GPU-") or key.endswith(":GPU-") for key in keys)
            or len(set(keys)) != len(keys)):
        raise KSEOError("资源必须为同一节点的唯一 hostname:GPU-UUID 列表")
    if not Path(resources.get("lock_dir", "")).is_absolute():
        raise KSEOError("物理资源锁目录必须是绝对路径")
    b300_root = Path(task.get("b300_root", ""))
    if not b300_root.is_absolute() or b300_root == Path("/") or ".." in b300_root.parts:
        raise KSEOError("B300 产物根目录必须是专用绝对路径")
    if not Path(task.get("source_dir", "")).is_dir() or not Path(task["source_dir"]).is_absolute():
        raise KSEOError("source_dir 必须是已存在的绝对目录")

    assets = task.get("assets", {})
    for name in ("recipe", "workload", "validator"):
        if name not in assets:
            raise KSEOError(f"必须冻结 {name} 资产")
    for reference in [*assets.values(), *([task["baseline_bundle"]] if task.get("baseline_bundle") else [])]:
        if not Path(reference.get("path", "")).is_absolute() or not SHA256.fullmatch(reference.get("sha256", "")):
            raise KSEOError("冻结资产需要绝对路径及 SHA256")
    checks = task.get("correctness_checks")
    if (not isinstance(checks, list) or not checks
            or any(not isinstance(check, str) or not check.strip() for check in checks)
            or len(set(checks)) != len(checks)):
        raise KSEOError("必须冻结非空的独立正确性检查清单")
    for name in (*STAGES, "cleanup"):
        if name not in task.get("adapters", {}):
            raise KSEOError(f"缺少单机 adapter: {name}")
        validate_command(task["adapters"][name])
    return task


def read_samples(path, context_tokens):
    requests = {}
    times = []
    output_total = 0
    with path.open(encoding="utf-8") as raw:
        for line in raw:
            try:
                row = json.loads(line)
            except ValueError as exc:
                raise KSEOError(f"测速原件不是有效 JSONL: {path}") from exc
            if not isinstance(row, dict):
                raise KSEOError(f"测速原件行必须是对象: {path}")
            key = nonempty(row.get("request_id"), "request_id")
            request_hash = nonempty(row.get("request_sha256"), "请求原文 SHA256")
            prompt = positive_int(row.get("input_tokens"), "完整输入 token")
            budget = positive_int(row.get("max_tokens"), "原始输出预算")
            output = positive_int(row.get("output_tokens"), "实际输出 token")
            elapsed = finite(row.get("e2e_seconds"), "端到端耗时")
            if (key in requests or not SHA256.fullmatch(request_hash) or row.get("success") is not True or elapsed <= 0
                    or prompt + budget > context_tokens or output > budget):
                raise KSEOError(f"测速原件含失败、重复请求或无效上下文／耗时: {path}")
            requests[key] = (request_hash, prompt, budget)
            times.append(elapsed)
            output_total += output
    if not requests:
        raise KSEOError(f"测速原件没有请求: {path}")
    return requests, dict(requests=len(requests), output_tokens=output_total, p90_e2e_seconds=quantile(times, .9))


class SingleNodeRunner:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def save(self):
        write_json(self.root / "state.json", self.state)

    def load(self):
        self.task = validate_contract(read_json(self.root / "task.json"))
        self.state = read_json(self.root / "state.json")
        if digest(self.task) != self.state.get("contract_sha256"):
            raise KSEOError("运行合同已变化")

    def verify_assets(self):
        for reference in self.task["assets"].values():
            checked(Path("/"), reference)
        self.scope = {
            **self.task["baseline_scope"],
            "node": self.task["resources"]["node"],
            "gpu_keys": sorted(self.task["resources"]["keys"]),
            "recipe_sha256": self.task["assets"]["recipe"]["sha256"],
            "workload_sha256": self.task["assets"]["workload"]["sha256"],
        }

    def inputs(self):
        return {name: record["sha256"] for name, record in self.state["results"].items()}

    def inspect(self, stage, path, inputs, *, imported=False):
        result = read_json(path)
        expected = dict(stage=stage, scope=self.scope, inputs=inputs)
        if (not isinstance(result, dict) or result.get("kind") != "measured" or result.get("identity") != expected
                or (not imported and result.get("run_id") != self.state["run_id"])):
            raise KSEOError(f"{stage} 的来源、范围或上游证据不符")
        nonempty(result.get("run_id"), "证据来源运行 ID")
        proofs = {}
        evidence = result.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise KSEOError(f"{stage} 缺少可核对的原件")
        for proof in evidence:
            if not isinstance(proof, dict):
                raise KSEOError(f"{stage} 的证据引用必须是对象")
            name = proof.get("path")
            if (not isinstance(name, str) or Path(name).is_absolute() or ".." in Path(name).parts
                    or name in proofs or name in ("result.json", "identity.json", "upstream.json")):
                raise KSEOError(f"{stage} 的证据路径无效或重复")
            proofs[name] = checked(path.parent, proof)

        def samples(name):
            if not isinstance(name, str) or name not in proofs:
                raise KSEOError(f"{stage} 的测速原件未绑定 SHA256")
            return read_samples(proofs[name], self.scope["context_tokens"])

        if stage == "baseline":
            return samples(result.get("requests"))[1]
        if stage == "profile":
            timings = result.get("component_ms", {})
            if not isinstance(timings, dict) or not timings:
                raise KSEOError("耗时分析缺少实测分项")
            components = {nonempty(k, "耗时项"): finite(v, k) for k, v in timings.items()}
            hotspot = result.get("hotspot")
            if (min(components.values()) < 0 or hotspot not in components or components[hotspot] <= 0
                    or result.get("timing_evidence") not in proofs):
                raise KSEOError("耗时分析缺少有效的计时原件或热点")
            return dict(component_ms=components, hotspot=hotspot, analysis=nonempty(result.get("analysis"), "耗时分析"))
        if stage == "research":
            hotspot = self.state["results"]["profile"]["summary"]["hotspot"]
            if result.get("hotspot") != hotspot or not result.get("sources"):
                raise KSEOError("调研必须围绕已测瓶颈并提供来源")
            for source in result["sources"]:
                url(source.get("url"), "调研来源")
                nonempty(source.get("revision"), "调研版本或日期")
                nonempty(source.get("finding"), "调研发现")
                if source.get("evidence") not in proofs:
                    raise KSEOError("调研来源缺少快照或摘录证据")
            return dict(hotspot=hotspot, sources=result["sources"], hypothesis=nonempty(result.get("hypothesis"), "改动假设"))
        if stage == "optimize":
            config = result.get("configuration")
            if config not in proofs:
                raise KSEOError("候选缺少冻结配置")
            return dict(candidate_id=nonempty(result.get("candidate_id"), "候选ID"),
                        change=nonempty(result.get("change"), "实际改动"), configuration_sha256=file_digest(proofs[config]))
        if stage == "correctness":
            checks = result.get("checks", {})
            if (result.get("speculation") != "real_rejection" or set(checks) != set(self.task["correctness_checks"])
                    or any(type(value) is not bool for value in checks.values())):
                raise KSEOError("独立正确性结果与冻结检查清单不符")
            return dict(passed=all(checks.values()), checks=checks)
        if stage == "cleanup":
            if result.get("released_gpu_keys") != self.scope["gpu_keys"]:
                raise KSEOError("清理未证明全部任务 GPU 已释放")
            return dict(released_gpu_keys=result["released_gpu_keys"])

        pairs = result.get("pairs", [])
        if len(pairs) < 3:
            raise KSEOError("候选与基线需要至少三组成对实测")
        rounds = []
        used = set()
        for pair in pairs:
            names = [pair.get("baseline"), pair.get("candidate")]
            if len(set(names)) != 2 or used.intersection(names):
                raise KSEOError("成对测量必须使用互异原件")
            used.update(names)
            left, baseline = samples(names[0])
            right, candidate = samples(names[1])
            if left != right:
                raise KSEOError("成对测量的请求原文、完整输入或原始输出预算不一致")
            rounds.append(dict(baseline=baseline, candidate=candidate))
        baseline = statistics.fmean(row["baseline"]["p90_e2e_seconds"] for row in rounds)
        candidate = statistics.fmean(row["candidate"]["p90_e2e_seconds"] for row in rounds)
        return dict(rounds=rounds, baseline_p90_seconds=baseline, candidate_p90_seconds=candidate,
                    reduction_fraction=(baseline - candidate) / baseline)

    def step(self, stage):
        directory = self.root / "steps" / f"{stage}-{uuid.uuid4().hex}"
        directory.mkdir(parents=True)
        path = directory / "result.json"
        inputs = self.inputs()
        external = self.task.get("baseline_bundle") if stage == "baseline" else None
        imported = False
        if external:
            try:
                path, summary = self.import_baseline(external, directory, inputs)
                imported = True
            except (KSEOError, OSError) as exc:
                write_json(directory / "baseline-import.json", {"used": False, "reason": str(exc)})
        if not imported:
            identity = dict(stage=stage, scope=self.scope, inputs=inputs)
            write_json(directory / "identity.json", identity)
            write_json(directory / "upstream.json", {
                name: str(self.root / record["path"]) for name, record in self.state["results"].items()
            })
            remote_run = Path(self.task["b300_root"]) / self.state["run_id"]
            execute(self.task["adapters"][stage], directory,
                    dict(run_dir=str(self.root), stage_dir=str(directory), source_dir=self.task["source_dir"], python=sys.executable),
                    dict(KSEO_RUN_DIR=str(self.root), KSEO_STAGE_DIR=str(directory), KSEO_SERVING_STAGE=stage,
                         KSEO_RESULT_PATH=str(path), KSEO_IDENTITY_PATH=str(directory / "identity.json"),
                         KSEO_UPSTREAM_PATH=str(directory / "upstream.json"), KSEO_RUN_ID=self.state["run_id"],
                         KSEO_B300_RUN_DIR=str(remote_run), KSEO_B300_STAGE_DIR=str(remote_run / directory.name),
                         KSEO_SERVING_CONTRACT=str(self.root / "task.json")), remaining=float("inf"))
            summary = self.inspect(stage, path, inputs)
        return dict(path=str(path.relative_to(self.root)), sha256=file_digest(path), imported=imported, summary=summary)

    def import_baseline(self, external, directory, inputs):
        origin = checked(Path("/"), external)
        self.inspect("baseline", origin, inputs, imported=True)
        target_dir = directory / "imported"
        target_dir.mkdir()
        for proof in read_json(origin)["evidence"]:
            target = confined(target_dir, proof["path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(checked(origin.parent, proof), target)
        path = target_dir / "result.json"
        shutil.copyfile(origin, path)
        checked(Path("/"), {**external, "path": str(path)})
        return path, self.inspect("baseline", path, inputs, imported=True)

    def verify_results(self):
        prior = {}
        for name in STAGES[:len(self.state["results"])]:
            record = self.state["results"].get(name)
            if record is None:
                raise KSEOError("已完成阶段的顺序不完整")
            if name == "compare" and not self.state["results"]["correctness"]["summary"]["passed"]:
                raise KSEOError("正确性未通过时不得采纳性能数据")
            path = checked(self.root, record)
            summary = self.inspect(name, path, prior, imported=record["imported"])
            if summary != record["summary"]:
                raise KSEOError(f"{name} 的保存结果与原件不符")
            prior[name] = record["sha256"]
        if len(prior) != len(self.state["results"]):
            raise KSEOError("状态含未知阶段")

    def run(self, task_path=None):
        with file_lock(self.root / "controller.lock"):
            if task_path is None:
                self.load()
            else:
                if (self.root / "state.json").exists():
                    raise KSEOError("运行已存在；使用 serving-resume")
                self.task = validate_contract(read_json(task_path))
                self.verify_assets()
                write_json(self.root / "task.json", self.task)
                self.state = dict(run_id=uuid.uuid4().hex, contract_sha256=digest(self.task), status="PREPARING",
                                  results={}, needs_cleanup=False, created_at=now())
                self.save()
            self.verify_assets()
            self.verify_results()
            if self.state["status"] == "COMPLETED":
                return self.state
            if self.state["needs_cleanup"]:
                raise KSEOError("上次执行未确认清理；先使用 serving-cleanup")
            if (self.root / "pause.request").exists():
                self.state["status"] = "PAUSED"
                self.save()
                return self.state

            with self.resource_lease() as lease:
                lease["clean"] = False
                self.state.update(status="RUNNING", needs_cleanup=True)
                self.save()
                try:
                    self.run_stages()
                except KeyboardInterrupt:
                    self.state["status"] = "PAUSED"
                except Exception:
                    self.state["status"] = "FAILED"
                    raise
                finally:
                    self.save()
                    self.clean(lease)
            return self.state

    def run_stages(self):
        for stage in STAGES:
            if stage in self.state["results"]:
                continue
            if (self.root / "pause.request").exists():
                self.state["status"] = "PAUSED"
                return
            if stage == "compare" and not self.state["results"]["correctness"]["summary"]["passed"]:
                break
            self.state["stage"] = stage
            self.save()
            self.state["results"][stage] = self.step(stage)
            self.save()
        self.state["outcome"] = self.outcome()
        self.state["status"] = "COMPLETED"

    def outcome(self):
        results = self.state["results"]
        if not results["correctness"]["summary"]["passed"]:
            return "baseline_retained_correctness"
        if results["compare"]["summary"]["reduction_fraction"] <= 0:
            return "baseline_retained_latency"
        if self.scope["speculation"] == "golden_acceptance":
            return "candidate_faster_public_replay"
        return "candidate_improved"

    def resource_lease(self):
        resources = self.task["resources"]
        return resource_locks(Path(resources["lock_dir"]), resources["keys"], self.state["run_id"])

    def clean(self, lease):
        try:
            self.state["cleanup"] = self.step("cleanup")
        except BaseException:
            self.state["status"] = "FAILED"
            self.save()
            raise
        self.state["needs_cleanup"] = False
        self.save()
        lease["clean"] = True

    def cleanup_run(self):
        with file_lock(self.root / "controller.lock"):
            self.load()
            if not self.state["needs_cleanup"]:
                return self.state
            self.verify_assets()
            with self.resource_lease() as lease:
                lease["clean"] = False
                recover_processes(self.root)
                self.clean(lease)
            return self.state

    def audit(self):
        self.load()
        self.verify_assets()
        self.verify_results()
        complete = self.state["status"] == "COMPLETED"
        if complete:
            cleanup = self.state.get("cleanup", {})
            complete = (not self.state["needs_cleanup"] and self.state["outcome"] == self.outcome()
                        and self.inspect("cleanup", checked(self.root, cleanup), self.inputs()) == cleanup["summary"])
        return dict(passed=complete, scope=self.scope, status=self.state["status"],
                    outcome=self.state.get("outcome"), results=self.state["results"])

    def report(self):
        report = self.audit()
        write_json(self.root / "report.json", report)
        return report
