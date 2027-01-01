"""Workflow v1 仅用 AgentX 和 GSM8K 对候选排序并复验。"""
from __future__ import annotations

import hashlib
import re
from decimal import Decimal
from pathlib import Path

from . import public_eval
from .util import KSEOError, digest, file_digest, finite, positive_int, read_json, write_json
from .validation import artifact, jsonl, stats

PROFILE = "workflow-v1"
WINDOW_MS = 900_000
SAMPLES = 1319
INSTRUCTION = "\nSolve the problem. End with exactly one line of the form #### N where N is the numeric answer."
NUMBER = re.compile(r"^####[ \t]+(-?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?)[ \t]*\r?$", re.M)


def require(ok, message):
    if not ok:
        raise KSEOError(message)


def numeric_answer(content):
    if not isinstance(content, str):
        raise KSEOError("GSM8K 必须保存最终回答")
    answers = NUMBER.findall(content)
    if len(answers) != 1 or not content.rstrip().splitlines()[-1].startswith("####"):
        return None
    return Decimal(answers[0].replace(",", ""))


def questions():
    """CPU 协议测试专用。实测只收独立评测摘要。"""
    for i in range(SAMPLES):
        yield f"synthetic-{i}", str(i), i


def accuracy(payload, directory, spec):
    path = artifact(payload, "samples_file", directory)
    rows = jsonl(path)
    require(len(rows) == SAMPLES, "GSM8K 必须全量返回 1,319 条记录")
    correct = failed = unparseable = 0
    generation_hash = digest(spec["generation"])
    for row, (sid, prompt, expected) in zip(rows, questions(), strict=True):
        require(row.get("sample_id") == sid, "GSM8K 题目缺失、重复或顺序变化")
        require(row.get("prompt_sha256") == hashlib.sha256(prompt.encode()).hexdigest()
                and row.get("generation_sha256") == generation_hash, "GSM8K 提示或生成策略变化")
        status = row.get("status")
        require(status in ("completed", "failed"), "GSM8K 请求缺少终态")
        if status == "failed":
            failed += 1
            continue
        answer = numeric_answer(row.get("final_content"))
        unparseable += answer is None
        correct += answer == expected
    return dict(dataset="synthetic-v1", samples=SAMPLES, correct=correct, failed_requests=failed,
                unparseable=unparseable, accuracy=correct / SAMPLES, raw_sha256=file_digest(path))


def trace(path: Path):
    plan = read_json(path)
    require(isinstance(plan, dict) and plan.get("dataset") == "AgentX"
            and plan.get("window_ms") == WINDOW_MS, "AgentX 必须冻结 900 秒回放")
    rows = plan.get("requests")
    require(isinstance(rows, list) and rows, "AgentX 清单为空")
    known = {}
    for row in rows:
        require(isinstance(row, dict), "AgentX 清单行应为对象")
        rid = row.get("request_id")
        require(isinstance(rid, str) and rid and rid not in known, "AgentX 请求标识缺失或重复")
        offset = positive_int(row.get("offset_ms"), "offset_ms", zero=True)
        parents = row.get("parents")
        require(offset < WINDOW_MS and isinstance(parents, list)
                and all(isinstance(p, str) and p in known and known[p] <= offset for p in parents)
                and len(set(parents)) == len(parents), "AgentX 要求父请求在前，依赖和到达时间须有效")
        body = row.get("payload")
        require(isinstance(body, dict) and isinstance(body.get("messages"), list) and body["messages"]
                and all(isinstance(msg, dict) and msg.get("role") for msg in body["messages"])
                and body.get("n", 1) == 1 and not set(body) & {"model", "stream", "stream_options", "max_completion_tokens"},
                "AgentX 缺少原始消息或含多个返回序列")
        positive_int(row.get("input_tokens"), "AgentX 输入长度")
        positive_int(body.get("max_tokens"), "AgentX 原始输出预算")
        known[rid] = offset
    return rows


def throughput(payload, directory, spec, gpu_count):
    """按完整登记集合校验，使用集群窗口与固定卡数计算每卡吞吐。"""
    path = artifact(payload, "requests_file", directory)
    rows = jsonl(path)
    plan = spec["requests"]
    require(type(payload.get("runtime", {}).get("window_ms")) is int
            and payload["runtime"]["window_ms"] == WINDOW_MS, "AgentX 必须观测满 900 秒")
    require(len(rows) == len(plan), "AgentX 请求数偏离冻结全集")
    actual = {}
    for row in rows:
        key = row.get("request_id")
        require(isinstance(key, str) and key and key not in actual, "AgentX 缺失或重复请求")
        actual[key] = row
    issued = completed = good = inputs = outputs = 0
    times, totals, ends = [], [], {}
    for item in plan:
        rid = item["request_id"]
        require(rid in actual, "AgentX 出现清单外请求或漏项")
        row = actual[rid]
        require(row.get("payload_sha256") == item["payload_sha256"], "AgentX 负载身份改变")
        status = row.get("status")
        require(status in ("completed", "failed", "timeout", "not_sent"), "AgentX 请求终态无效")
        if status == "not_sent":
            require(not any(k in row for k in ("start_ms", "end_ms", "first_ms")), "未发请求却存在计时")
            continue
        issued += 1
        start = finite(row.get("start_ms"), "AgentX start_ms")
        end = finite(row.get("end_ms"), "AgentX end_ms")
        require(item["offset_ms"] <= start < WINDOW_MS and end >= start, "AgentX 请求时间越界")
        require(all(p in ends and ends[p] <= start for p in item["parents"]), "AgentX 调用违反会话依赖")
        if status != "completed":
            require(not row.get("done"), "失败请求不能伪造正常终止")
            continue
        first = finite(row.get("first_ms"), "AgentX first_ms")
        require(start <= first <= end and start < end and row.get("done") is True,
                "AgentX 响应缺少正常终止或时间倒置")
        count = positive_int(row.get("output_tokens"), "AgentX 输出词元")
        require(positive_int(row.get("input_tokens"), "AgentX 输入词元") == item["input_tokens"]
                and count <= item["max_tokens"], "AgentX 输入或输出长度异常")
        completed += 1
        ends[rid] = end
        if end <= WINDOW_MS:
            good += 1
            inputs += item["input_tokens"]
            outputs += count
            times.append(first - start)
            totals.append(end - start)
    seconds = WINDOW_MS / 1000
    return dict(dataset="AgentX", window_seconds=seconds, requests=len(plan), sent=issued,
                completed_in_window=good, drained=completed - good, not_sent=len(plan) - issued,
                failed_requests=len(plan) - completed, timeouts=sum(r["status"] == "timeout" for r in rows),
                input_tokens=inputs, output_tokens=outputs, raw_sha256=file_digest(path),
                ttft_ms=stats(times) if times else None, total_ms=stats(totals) if totals else None, output_tokens_per_s=outputs / seconds,
                last_completion_ms=max(ends.values(), default=None),
                tpgs=(inputs + outputs) / seconds / gpu_count,
                all_completed_in_window=good == len(plan))


def policy(workload, gpu_count, minimum, generation):
    from .generation import validate_generation
    validate_generation(generation)
    require(generation.get("thinking") in ("no_think", "think")
            and finite(generation.get("temperature"), "temperature") == 0, "GSM8K 需冻结思考模式和零温度")
    require(generation.get("retry_policy") == "none", "Workflow v1 每题仅允许一次生成")
    require(finite(generation.get("top_p", 1), "top_p") == 1, "GSM8K 需要 top_p=1")
    plan = read_json(workload)
    require(isinstance(plan, dict), "回放合同需要 JSON 对象")
    if "fixed_concurrency" in plan:
        require(type(generation.get("seed")) is int, "冻结种子缺失")
        return public_eval.contract(workload, minimum, generation)
    require(generation.get("output_limit") == "context_remaining", "合成演示保留原样例预算")
    require(finite(minimum, "演示最低准确率") == 0.93, "仅合成演示保留原样例门槛")
    positive_int(gpu_count, "AgentX 计量卡数")
    return {
        "agentx": {"window_ms": WINDOW_MS, "gpu_count": gpu_count,
                   "requests": [dict(request_id=r["request_id"], offset_ms=r["offset_ms"],
                                     parents=r["parents"], input_tokens=r["input_tokens"],
                                     max_tokens=r["payload"]["max_tokens"], payload_sha256=digest(r["payload"]))
                                for r in trace(workload)]},
        "gsm8k": {"generation": generation, "min_accuracy": minimum, "samples": SAMPLES,
                  "manifest_sha256": digest("synthetic-v1")},
        "gates": [
            {"name": "AgentX 完整回放", "stage": "benchmark", "field": "benchmark.all_completed_in_window",
             "op": "==", "value": True},
            {"name": "GSM8K 传输完整", "stage": "quality", "field": "quality.failed_requests",
             "op": "==", "value": 0},
            {"name": "GSM8K 准确率", "stage": "quality", "field": "quality.accuracy",
             "op": ">=", "value": minimum},
        ],
        "objective": {"field": "benchmark.tpgs", "direction": "max"},
    }


def check_contract(config):
    """完整合同保留 main 的要求。只有显式的 v1 合同允许使用这两个专项。"""
    spec = config["validation"]
    require(config["mode"] in ("measured", "synthetic"), "Workflow v1 只支持实测和显式 synthetic")
    require(config.get("workflow") == PROFILE and config.get("final_validation", True) is True,
            "精简流程必须显式选择 workflow-v1 并独立复验")
    require(set(spec) == {"agentx", "gsm8k", "objective", "gates"}, "Workflow v1 只能声明两个验收项目")
    names = [step["name"] for step in config["steps"]]
    require("quality" in names and not {"multi_turn", "final_accuracy", "api", "stability"}.intersection(names),
            "Workflow v1 需要 GSM8K quality 与 AgentX benchmark")
    q = spec["gsm8k"]
    require(isinstance(q, dict) and isinstance(spec["agentx"], dict), "缺少两项合同")
    require(config.get("context", {}).get("workload") == "AgentX", "工作负载标签与实际回放不一致")
    path = Path(config["inputs"]["workload"])
    require(path.is_absolute() and path.is_file()
            and file_digest(path) == config["inputs"].get("workload_sha256"), "AgentX 负载必须冻结为绝对路径和摘要")
    count = config["resources"].get("gpu_count")
    frozen = read_json(path)
    require(isinstance(frozen, dict), "需要 JSON 对象")
    if config["mode"] == "synthetic":
        require("fixed_concurrency" not in frozen, "CPU 示例仅接受合成清单")
        require(count == 0, "CPU 演示不占用显卡")
    else:
        require("fixed_concurrency" in frozen,
                "实测需要冻结并发合同")
        for step in config["steps"]:
            if step["name"] in ("benchmark", "quality"):
                require(step == public_eval.adapter_step(config, step["name"]), "评测命令或时限漂移")
    expected = policy(path, 4 if config["mode"] == "synthetic" else count,
                      q.get("min_accuracy"), q.get("generation"))
    require(digest(spec) == digest(expected), "Workflow v1 合同的清单、目标或门槛已变化")
    if config["mode"] == "measured":
        require(config["resources"]["gpu_count"] == 4, "Workflow v1 实测每组固定四卡")
        require(config["inputs"].get("model_revision") and "deploy" in names, "需要冻结权重并绑定部署实例")
        require(config["budget"]["max_wall_seconds"] == 43_200
                and config["budget"]["max_gpu_hours"] == 48, "每组统一使用 12 小时、48 卡时")


def make_task(base, workload, min_accuracy, generation, *, synthetic=False):
    """保留部署、优化器和预算。替换主分支的速度矩阵和多数据集终验。"""
    from copy import deepcopy
    task = deepcopy(base)
    require(task.get("mode") == ("synthetic" if synthetic else "measured"), "任务模式与评测器不符")
    require(workload.is_file(), "AgentX 文件缺失")
    workload = workload.resolve(strict=True)
    task.update(workflow=PROFILE, final_validation=True)
    task["context"]["workload"] = "AgentX"
    task["inputs"].update(workload=str(workload), workload_sha256=file_digest(workload))
    if not synthetic:
        task["budget"].update(max_wall_seconds=public_eval.WALL_SECONDS, max_gpu_hours=48)
        frozen = read_json(workload)
        require(isinstance(frozen, dict) and "fixed_concurrency" in frozen, "缺少 C*")
    task["validation"] = policy(workload, 4 if synthetic else task["resources"]["gpu_count"],
                                min_accuracy, generation)
    task["steps"] = [s for s in task["steps"] if s["name"] in ("preflight", "build", "deploy", "smoke", "profile")]
    for name in ("benchmark", "quality"):
        if not synthetic:
            task["steps"].append(public_eval.adapter_step(task, name))
            continue
        task["steps"].append({"name": name, "command": ["{python}", "{package_dir}/workflow_v1_client.py"],
                              "timeout_seconds": public_eval.WALL_SECONDS})
    return task


def report(trials, spec):
    q = spec["gsm8k"]
    band = (f"vLLM 基准 {q['vllm_correct']}/{SAMPLES}，允许 {q['min_correct']} 至 {q['max_correct']} 题"
            if "vllm_correct" in q else f"演示门槛 {q['min_accuracy']:.2%}")
    lines = ["## Workflow v1 · 两项独立验收", "",
             f"GSM8K {band}，AgentX 窗口 900 秒。TPGS 单位为词元/卡/秒。", "",
             "| 实验 | 阶段 | GSM8K 正确 / 全量 | 准确率 | AgentX 窗口完成 / 登记 | 失败 | TPGS | 本轮秒数 |",
             "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for t in trials:
        b = t["results"].get("benchmark", {})
        q = t["results"].get("quality", {})
        accuracy = f"{q['correct']} / {q['samples']} | {q['accuracy']:.2%}" if q else "— | —"
        speed = (f"{b['completed_in_window']} / {b['requests']} | {b['failed_requests']} | {b['tpgs']:.3f}"
                 if b else "— | — | —")
        lines.append(f"| {t['id']} | {t['phase']} | {accuracy} | {speed} | {t.get('round_seconds', 0):.2f} |")
    baseline = next((t for t in trials if t["phase"] == "baseline"), None)
    final = next((t for t in reversed(trials) if t["phase"] == "final"), None)
    if baseline and final and baseline["status"] in ("ACCEPTED", "VALID", "VALID_NO_GAIN") and final["status"] == "VALID":
        initial_score = baseline["results"]["benchmark"]["tpgs"]
        final_score = final["results"]["benchmark"]["tpgs"]
        lines += ["", f"独立复验相对初始服务的 TPGS 变化为 {final_score / initial_score - 1:+.2%}。"]
    return lines + ["", "单轮含清理。按首次开钟累计计费，超过总预算禁止晋级。", ""]


def audit_time(directory, record):
    clocks = [read_json(directory / "steps" / stage / "process.json") for stage in ("benchmark", "quality", "cleanup")]
    stage_seconds = sum(finite(t["elapsed_seconds"], "阶段耗时") for t in clocks)
    require(all(t["returncode"] == 0 and t["elapsed_seconds"] >= 0 for t in clocks), "双项阶段或清理执行失败")
    elapsed = record.get("round_seconds")
    total = finite(record.get("budget_elapsed_seconds"), "总耗时")
    passed = (isinstance(elapsed, (float, int)) and not isinstance(elapsed, bool)
              and stage_seconds <= elapsed <= total < public_eval.WALL_SECONDS
              and record.get("status") not in ("BUDGET_EXHAUSTED", "INTERRUPTED") and record.get("cleanup") == "PASS")
    return {"name": "单轮包含清理用时", "actual": elapsed, "pass": passed}


def prepare(args):
    from .config import validate
    from .demo import task
    require(not args.out.exists(), "任务已存在，请指定新的输出路径")
    if args.demo:
        require(args.base is args.agentx is args.min_accuracy is args.context_limit is args.thinking is None, "演示不接受真实任务输入")
        base = task()
        base["optimizer"]["space"]["chunk_tokens"] = [512, 1024]
        base["resources"]["gpu_count"] = 0
        base["name"] = "workflow_v1_cpu"
        path = args.out.resolve().with_suffix(".synthetic.json")
        require(not path.exists() and path != args.out.resolve(), "演示清单已存在")
        requests = [{"request_id": str(i), "parents": [] if i == 0 else [str(i - 1)], "offset_ms": 1000 * i,
                     "input_tokens": 512, "payload": {"messages": [{"role": "user", "content": f"synthetic-{i}"}],
                                                     "max_tokens": 32}} for i in range(3)]
        write_json(path, dict(dataset="AgentX", window_ms=WINDOW_MS, requests=requests))
        threshold = 0.93
        context = 4096
        thinking = "no_think"
    else:
        require(args.base and args.agentx,
                "实测需要 --base 和含 vLLM 精度证据的 --agentx")
        base = read_json(args.base)
        require(isinstance(base, dict) and not base.get("draft", False), "部署任务仍是草稿，先补齐实测部署和清理入口")
        require(args.base.resolve().parent == args.out.resolve().parent, "请将合同保存在原部署任务所在目录，保留相对路径")
        path, threshold = args.agentx, args.min_accuracy
        require(path.is_file(), "需要冻结并发合同")
        context = args.context_limit
        thinking = args.thinking
        require(context and thinking, "实测必须指定 --context-limit 与 --thinking")
    generation = dict(thinking=thinking, context_limit=context, output_limit="context_remaining",
                      retry_policy="none", temperature=0, top_p=1, seed=20261020)
    if not args.demo:
        generation.update(output_limit="fixed", first_max_output_tokens=32768)
    config = make_task(base, path, threshold, generation, synthetic=args.demo)
    write_json(args.out, validate(config))
