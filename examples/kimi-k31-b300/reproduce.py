#!/usr/bin/env python3
"""六个公开 B300 点的离线准备和未来 AgentX 测试入口；不会部署模型。"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from urllib.parse import urlsplit
import uuid

HERE = Path(__file__).resolve().parent


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def load_case(case_id: int) -> tuple[dict, dict]:
    catalog = json.loads((HERE / "catalog.json").read_text())
    case = next((x for x in catalog["cases"] if x["id"] == case_id), None)
    if case is None:
        raise ValueError(f"未知测试点：{case_id}")
    folder = HERE / "reference" / str(case_id)
    for name, key in [("source.recipe.yaml", "source_recipe_sha256"),
                      ("recipe.json", "recipe_json_sha256")]:
        if sha(folder / name) != case[key]:
            raise ValueError(f"来源快照摘要不符：{name}")
    recipe = json.loads((folder / "recipe.json").read_text())
    if (recipe["roles"]["prefill"]["nodes"] != case["prefill_nodes"] or
            recipe["roles"]["decode"]["nodes"] != case["decode_nodes"] or
            recipe["benchmark"]["concurrencies"] != [case["concurrency"]]):
        raise ValueError("配比或并发与来源不符")
    return case, recipe


def make_recipe(recipe: dict, profile: str) -> dict:
    result = copy.deepcopy(recipe)
    if profile == "real-decoding-candidate":
        result["name"] += "-real-decoding-candidate"
        for role in result["roles"].values():
            config = json.loads(role["args"]["speculative-config"])
            config.pop("rejection_sample_method", None)
            config.pop("synthetic_acceptance_length", None)
            role["args"]["speculative-config"] = json.dumps(config)
    return result


def runtime_template(case: dict, profile: str) -> dict:
    return {
        "case_id": case["id"], "profile": profile,
        "endpoint": "http://INSTANCE_HOST:19181",
        "server_metrics": "http://INSTANCE_HOST:7500/metrics",
        "agentx_bin": "/ABSOLUTE/PATH/TO/venv/bin/agentx",
        "agentx_harness_version": "",
        "tokenizer": "/ABSOLUTE/PATH/TO/FROZEN/MODEL",
        "deployment_id": "", "fresh_deployment": False,
        "cold_start_evidence": {"path": "", "sha256": ""},
        "model_revision": "", "model_files_manifest_sha256": "",
        "image": case["image"], "vllm": case["vllm"], "dynamo": case["dynamo"],
        "hardware": "B300", "gpus_per_node": 8,
        "nodes": [], "prefill_nodes": [], "decode_nodes": [],
        "effective_recipe": {"path": "", "sha256": ""},
        "network_fabric": "", "network_config_evidence": {"path": "", "sha256": ""},
        "notes": "机器到位后按真实部署填写；此模板不是运行证明。",
    }


def prepare(case: dict, recipe: dict, profile: str, root: Path, budget: int) -> Path:
    root = root.resolve()
    if root == HERE or HERE in root.parents:
        raise ValueError("task-root 必须位于示例源码目录之外")
    name = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex
    run = root / "inferencex-b300" / str(case["id"]) / name
    run.mkdir(parents=True, exist_ok=False)
    selected = make_recipe(recipe, profile)
    dump(run / "selected.recipe.yaml", selected)  # JSON 是 YAML 1.2 的子集。
    dump(run / "runtime.example.json", runtime_template(case, profile))
    dump(run / "manifest.json", {
        "case": case, "profile": profile, "task_root": str(root),
        "run_dir": str(run), "available_nodes": budget,
        "fits_available_nodes": case["nodes"] <= budget,
        "recipe_sha256": sha(run / "selected.recipe.yaml"),
        "execution_status": "prepared_not_executed",
        "production_acceptance": "not_tested",
        "changes": ([] if profile == "published-synthetic" else [
            "移除 synthetic rejection_sample_method 和 synthetic_acceptance_length；新候选身份，非公开原点"]),
    })
    command = [sys.executable, str(HERE / "reproduce.py"), "--case", str(case["id"]),
               "benchmark", "--run-dir", str(run)]
    script = ("#!/usr/bin/env bash\nset -euo pipefail\n"
              "# 未来已部署、已冻结运行身份后才执行；本脚本不会部署服务。\n"
              "exec " + shlex.join(command) + ' "$@"\n')
    (run / "run-benchmark.sh").write_text(script)
    (run / "run-benchmark.sh").chmod(0o755)
    return run


def evidence(value: dict, root: Path) -> None:
    path = Path(value.get("path", ""))
    if (not path.is_absolute() or not path.is_file() or
            root not in path.resolve().parents or sha(path) != value.get("sha256")):
        raise ValueError("运行证明必须在 task-root 内且 SHA256 相符")


def validate_runtime(case: dict, manifest: dict, runtime: dict, root: Path) -> None:
    if runtime.get("case_id") != case["id"] or runtime.get("profile") != manifest["profile"]:
        raise ValueError("运行身份与准备包不符")
    for field in ["image", "vllm", "dynamo"]:
        if runtime.get(field) != case[field]:
            raise ValueError(f"{field} 与选定公开版本不符，另建候选身份")
    nodes, prefill, decode = (runtime.get(k, []) for k in ["nodes", "prefill_nodes", "decode_nodes"])
    if (len(nodes) != case["nodes"] or len(set(nodes)) != len(nodes) or
            len(prefill) != case["prefill_nodes"] or len(decode) != case["decode_nodes"] or
            set(prefill) & set(decode) or set(prefill) | set(decode) != set(nodes) or
            runtime.get("hardware") != "B300" or runtime.get("gpus_per_node") != 8):
        raise ValueError("实际八卡 B300 节点/P/D 归属不符")
    if not manifest["fits_available_nodes"]:
        raise ValueError("准备时的资源预算不足；不得缩减配比冒充原测试点")
    url = urlsplit(runtime.get("endpoint", ""))
    if (url.scheme not in ("http", "https") or not url.hostname or
            url.port != 19181 or url.username or url.password or url.query or url.fragment or
            url.path not in ("", "/")):
        raise ValueError("本参考测试要求逻辑 Instance 的 19181 根地址")
    metrics = urlsplit(runtime.get("server_metrics", ""))
    if metrics.scheme not in ("http", "https") or not metrics.hostname or metrics.username or metrics.password:
        raise ValueError("必须提供独立模型服务 metrics 地址")
    for key in ["model_revision", "model_files_manifest_sha256", "agentx_harness_version", "network_fabric", "deployment_id"]:
        if not runtime.get(key) or "PLACEHOLDER" in str(runtime[key]):
            raise ValueError(f"实际身份未冻结：{key}")
    if runtime.get("fresh_deployment") is not True:
        raise ValueError("每点需要新部署与全层冷启动证明，不能沿用上一点缓存")
    for key in ["cold_start_evidence", "effective_recipe", "network_config_evidence"]:
        evidence(runtime.get(key, {}), root)
    if runtime["effective_recipe"]["sha256"] != manifest["recipe_sha256"]:
        raise ValueError("有效 recipe 与准备包不符；机器相关修改需另行冻结候选身份")
    binary = Path(runtime.get("agentx_bin", ""))
    if not binary.is_absolute() or not binary.is_file():
        raise ValueError("agentx_bin 必须是实际可执行文件的绝对路径")
    tokenizer = Path(runtime.get("tokenizer", ""))
    if not tokenizer.is_absolute() or not tokenizer.is_dir():
        raise ValueError("tokenizer 必须绑定实际冻结的本地模型目录")


def benchmark_argv(case: dict, runtime: dict, run: Path) -> list[str]:
    return [runtime["agentx_bin"], "profile", "--url", runtime["endpoint"],
            "--endpoint", "/v1/chat/completions", "--random-seed", "42",
            "--model", "moonshotai/Kimi-K3.1-Pro", "--tokenizer", runtime["tokenizer"],
            "--concurrency", str(case["concurrency"]), "--benchmark-duration", "3600",
            "--tokenizer-trust-remote-code", "--server-metrics", runtime["server_metrics"],
            "--output-artifact-dir", str(run / "agentx"), "--public-dataset", case["dataset"]]


def benchmark(case: dict, run: Path, runtime_path: Path) -> int:
    run = run.resolve()
    manifest = json.loads((run / "manifest.json").read_text())
    root = Path(manifest["task_root"]).resolve()
    if root not in run.parents or manifest["run_dir"] != str(run) or manifest["case"] != case:
        raise ValueError("运行目录或源点身份不符")
    if sha(run / "selected.recipe.yaml") != manifest["recipe_sha256"]:
        raise ValueError("准备后 recipe 已改变")
    runtime = json.loads(runtime_path.read_text())
    validate_runtime(case, manifest, runtime, root)
    # 先独占登记；失败也保留，不覆盖、不自动重试同一准备包/部署。
    claim_root = root / "inferencex-b300" / "deployment-claims"
    claim_root.mkdir(parents=True, exist_ok=True)
    claim = claim_root / (hashlib.sha256(runtime["deployment_id"].encode()).hexdigest() + ".json")
    with (run / "execution.claim").open("x") as handle:
        handle.write(runtime["deployment_id"] + "\n")
    with claim.open("x") as handle:
        json.dump({"run_dir": str(run), "deployment_id": runtime["deployment_id"]}, handle)
    argv = benchmark_argv(case, runtime, run)
    selected = json.loads((run / "selected.recipe.yaml").read_text())
    environment = dict(selected["benchmark"]["env"])
    for key, name in [("RESULT_DIR", "agentx"), ("HF_HOME", "hf-home"),
                      ("HF_HUB_CACHE", "hf-hub"), ("HF_DATASETS_CACHE", "hf-datasets"),
                      ("AIPERF_DATASET_MMAP_CACHE_DIR", "mmap-cache"),
                      ("XDG_CACHE_HOME", "xdg-cache"), ("TMPDIR", "tmp")]:
        path = run / name
        path.mkdir(exist_ok=True)
        environment[key] = str(path)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    dump(run / "runtime.frozen.json", runtime)
    record = {"argv": argv, "benchmark_environment": environment,
              "agentx_executable_sha256": sha(Path(runtime["agentx_bin"])),
              "status": "running", "production_acceptance": "not_tested",
              "started_at": datetime.now().astimezone().isoformat()}
    dump(run / "execution.json", record)
    try:
        with (run / "benchmark.log").open("x") as log:
            inherited = {k: v for k, v in os.environ.items()
                         if not k.startswith(("AIPERF_", "AGENTX_"))}
            result = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT, cwd=run,
                                    env={**inherited, **environment}, check=False)
        record.update(status="process_completed" if result.returncode == 0 else "failed",
                      returncode=result.returncode)
        return result.returncode
    except BaseException as error:
        record.update(status="interrupted_or_failed", error=type(error).__name__)
        raise
    finally:
        record["finished_at"] = datetime.now().astimezone().isoformat()
        dump(run / "execution.json", record)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=int, required=True)
    sub = parser.add_subparsers(dest="action")
    sub.add_parser("inspect", help="默认：离线显示来源与资源，不执行模型请求")
    prep = sub.add_parser("prepare", help="仅写准备包，不安装、不下载、不部署、不压测")
    prep.add_argument("--task-root", type=Path, required=True)
    prep.add_argument("--available-nodes", type=int, default=5)
    prep.add_argument("--profile", choices=["published-synthetic", "real-decoding-candidate"], default="published-synthetic")
    bench = sub.add_parser("benchmark", help="未来对已部署 Instance 执行原始 AgentX 测试")
    bench.add_argument("--run-dir", type=Path, required=True)
    bench.add_argument("--runtime", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        case, recipe = load_case(args.case)
        if args.action == "prepare":
            if args.available_nodes < 1:
                raise ValueError("可用节点数必须为正整数")
            print(prepare(case, recipe, args.profile, args.task_root, args.available_nodes))
        elif args.action == "benchmark":
            return benchmark(case, args.run_dir, args.runtime)
        else:
            print(json.dumps(case, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, KeyError, OSError) as error:
        parser.error(str(error))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
