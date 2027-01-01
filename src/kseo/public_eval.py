"""公共评测回执。原始记录及独立复算均由隔离的评测端持有。"""
import re
from pathlib import Path

from .util import KSEOError, finite, positive_int, read_json

WALL_SECONDS = 43_200
WINDOW_MS = 900_000
SAMPLES = 1319
TIMEOUT_SECONDS = 1800


def require(ok, message):
    if not ok:
        raise KSEOError(message)


def sha(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "需要 SHA256")
    return value


def contract(path, minimum, generation):
    frozen = read_json(path)
    require(isinstance(frozen, dict), "缺少冻结合同")
    fields = {"fixed_concurrency", "baseline_tpgs", "contract_sha256", "endpoint_sha256",
              "manifest_sha256", "run_id", "max_inflight", "vllm_correct", "vllm_raw_sha256"}
    require(set(frozen) <= fields, "仅允许固定点摘要")
    concurrency = positive_int(frozen.get("fixed_concurrency"), "C*")
    peak = positive_int(frozen.get("max_inflight", 48), "质量并发")
    require(peak <= 48, "质量并发超限")
    center = positive_int(frozen.get("vllm_correct"), "vLLM 基准正确数")
    require(center <= SAMPLES and abs(center - 1255) * 100 <= 5 * SAMPLES, "初始 vLLM 与历史结果差异过大")
    radius = 2 * SAMPLES // 100
    lower, upper = center - radius, min(SAMPLES, center + radius)
    require(minimum is None or (type(minimum) in (int, float) and minimum == lower / SAMPLES),
            "不能覆盖冻结的 vLLM 精度区间")
    require(generation.get("thinking") == "no_think"
            and generation.get("context_limit") == 131072, "必须冻结非 Thinking 128K")
    require(isinstance(frozen.get("run_id"), str) and frozen["run_id"].strip()
            and finite(frozen.get("baseline_tpgs"), "T0") > 0, "冻结起点缺失")
    require(generation.get("output_limit") == "fixed"
            and positive_int(generation.get("first_max_output_tokens"), "GSM8K 输出上限") == 32768
            and generation.get("retry_policy") == "none", "GSM8K 每题只取首答，最多生成 32,768 个词元")
    return {
        "agentx": dict(window_ms=WINDOW_MS, gpu_count=4, fixed_concurrency=concurrency,
                       contract_sha256=sha(frozen.get("contract_sha256")),
                       endpoint_sha256=sha(frozen.get("endpoint_sha256")),
                       baseline_run_id=frozen.get("run_id"),
                       baseline_tpgs=finite(frozen.get("baseline_tpgs"), "T0")),
        "gsm8k": dict(generation=generation, min_accuracy=lower / SAMPLES, samples=SAMPLES,
                      vllm_correct=center, vllm_raw_sha256=sha(frozen.get("vllm_raw_sha256")),
                      min_correct=lower, max_correct=upper,
                      manifest_sha256=sha(frozen.get("manifest_sha256")),
                      timeout_seconds=TIMEOUT_SECONDS, max_inflight=peak),
        "gates": [
            {"name": "AgentX 完整性", "stage": "benchmark", "field": "benchmark.valid",
             "op": "==", "value": True},
            {"name": "GSM8K 与数学语义", "stage": "quality", "field": "quality.passed",
             "op": "==", "value": True},
        ],
        "objective": {"field": "benchmark.tpgs", "direction": "max"},
    }


def adapter_step(base, stage):
    command = base.get("public_evaluator")
    require(isinstance(command, list) and command and all(isinstance(arg, str) and arg for arg in command)
            and Path(command[0]).is_absolute(), "需要独立评测命令 public_evaluator")
    # 进程最多占用剩余总预算。单题和 HTTP 请求的时限由外部评测端单独执行。
    return dict(name=stage, command=list(command), timeout_seconds=WALL_SECONDS)


def count(row, key):
    return positive_int(row.get(key), key, zero=True)


def benchmark(row, plan):
    for key in ("fixed_concurrency", "window_ms", "gpu_count"):
        require(positive_int(row.get(key), key) == plan[key], f"{key} 与冻结值不符")
    for key in ("contract_sha256", "endpoint_sha256"):
        require(row.get(key) == plan[key], f"{key} 不符")
    require(positive_int(row.get("observed_concurrency"), "实测并发") == plan["fixed_concurrency"]
            and row.get("closed_loop") is True, "外部并发偏移")
    completed = positive_int(row.get("completed_in_window"), "窗口完成数")
    drained = count(row, "drained")
    failures = count(row, "failed_requests")
    requests = positive_int(row.get("requests"), "登记数")
    require(requests == completed + drained + failures, "登记数不符")
    inputs = positive_int(row.get("input_tokens"), "逻辑输入")
    outputs = positive_int(row.get("output_tokens"), "实际输出")
    score = (inputs + outputs) / (WINDOW_MS // 1000 * plan["gpu_count"])
    require(finite(row.get("tpgs"), "TPGS") == score, "吞吐复算不符")
    checks = ("parents_ok", "unique_ok", "usage_ok", "window_ok", "drain_ok",
              "integrity_ok", "registration_ok", "frozen_schedule_ok")
    valid = failures == 0 and all(row.get(key) is True for key in checks)
    return dict(window_seconds=WINDOW_MS // 1000, fixed_concurrency=plan["fixed_concurrency"], requests=requests,
                completed_in_window=completed, drained=drained, failed_requests=failures,
                input_tokens=inputs, output_tokens=outputs, tpgs=score, valid=valid)


def quality(row, spec):
    require(row.get("manifest_sha256") == spec["manifest_sha256"], "题目清单漂移")
    require(positive_int(row.get("samples"), "题数") == SAMPLES, "分母必须为 1319")
    correct = count(row, "correct")
    failed = count(row, "failed_requests")
    unparseable = count(row, "unparseable")
    wrong = count(row, "wrong")
    require(correct + failed + unparseable + wrong == SAMPLES, "计数不闭合")
    require(positive_int(row.get("timeout_seconds"), "单题时限") == spec["timeout_seconds"]
            and positive_int(row.get("peak_inflight"), "在途题数") <= spec["max_inflight"],
            "单题时限或并发异常")
    review = row.get("review")
    require(row.get("vllm_correct") == spec["vllm_correct"]
            and row.get("vllm_raw_sha256") == spec["vllm_raw_sha256"], "起点精度证据漂移")
    high = correct > spec["max_correct"]
    require(review in (("pending", "approved", "rejected") if high else ("not_required",)),
            "独立复核状态无效")
    if high and review == "approved":
        require(row.get("independent_review") is True
                and row.get("reviewed_sha256") == sha(row.get("raw_sha256")), "复核未绑定原始证据")
    integrity = (failed == 0 and row.get("enable_thinking") is False
                 and all(count(row, key) == 0 for key in
                         ("missing", "duplicates", "timeouts", "truncated", "thinking_drift"))
                 and all(row.get(key) is True for key in
                         ("first_attempt_only", "generation_ok", "ids_ok", "integrity_ok", "semantic_ok")))
    passed = integrity and 100 * abs(correct - spec["vllm_correct"]) <= 2 * SAMPLES and review == "not_required"
    return dict(samples=SAMPLES, correct=correct, accuracy=correct / SAMPLES, wrong=wrong,
                delta_pp=100 * (correct - spec["vllm_correct"]) / SAMPLES,
                failed_requests=failed, unparseable=unparseable, review=review,
                integrity=integrity, passed=passed)


def normalize(payload, stage, spec, identity):
    row = payload.get("summary")
    require(isinstance(row, dict) and payload.get("stage") == stage, "公共评测阶段不符")
    sha(row.get("raw_sha256"))
    run = row.get("run_id")
    require(isinstance(run, str) and run.strip(), "缺少计分运行身份")
    require(isinstance(identity, dict) and identity.get("phase") in ("baseline", "candidate", "final"), "实验阶段缺失")
    require(row.get("contract_sha256") == spec["agentx"]["contract_sha256"], "公共合同不符")
    sha(row.get("service_sha256"))
    require(stage in ("benchmark", "quality"), "未知公共评测阶段")
    if stage == "benchmark":
        plan = spec["agentx"]
        result = benchmark(row, plan)
        if identity["phase"] == "baseline":
            require(run == plan["baseline_run_id"] and result["tpgs"] == plan["baseline_tpgs"]
                    and result["valid"], "S0 成绩不符")
        if identity["phase"] in ("baseline", "final"):
            require(row.get("recomputed") is True, "必须复算已登记窗口")
    else:
        if identity["phase"] == "baseline":
            require(run == spec["agentx"]["baseline_run_id"] and row.get("recomputed") is True,
                    "基线须复用初态精度证据")
            require(row.get("correct") == spec["gsm8k"]["vllm_correct"]
                    and row.get("raw_sha256") == spec["gsm8k"]["vllm_raw_sha256"], "初态精度不一致")
        result = quality(row, spec["gsm8k"])
    return dict(result, run_id=run, raw_sha256=row["raw_sha256"], service_sha256=row["service_sha256"])


def check_reuse(current, previous):
    for key in ("run_id", "service_sha256", "raw_sha256", "tpgs"):
        require(current.get(key) == previous.get(key), f"复验测速证据漂移 {key}")


def check_pair(results):
    speed, quality_result = results.get("benchmark"), results.get("quality")
    if speed and quality_result:
        require(speed.get("service_sha256") == quality_result.get("service_sha256")
                and speed.get("run_id") == quality_result.get("run_id"), "速度、精度部署或登记不一致")
