#!/usr/bin/env python3
"""单机 CPU KV 池部署；默认只显示帮助，不运行 Docker 或模型。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent
GIB = 1024 ** 3
LABEL = "io.kseo.single-node-kv"


def digest(path: Path) -> str:
    hashed = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            hashed.update(block)
    return hashed.hexdigest()


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)


def fresh() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex


def validate(config: dict) -> None:
    if config.get("schema") != "single_node_cpu_kv_v1" or config.get("backend") not in ("vllm", "dynamo-vllm"):
        raise ValueError("不支持的单机配置")
    if config["execution_strategy"] not in ("sequential", "concurrent"):
        raise ValueError("execution_strategy必须为sequential或concurrent")
    if config["backend"] == "dynamo-vllm":
        routing = config.get("routing", {})
        if (not isinstance(routing, dict) or set(routing) != {"mode"} or
                routing["mode"] not in ("kv", "least-loaded", "round-robin")):
            raise ValueError("routing必须显式选择kv、least-loaded或round-robin")
    elif "routing" in config:
        raise ValueError("原生vLLM对照没有Dynamo路由，不能配置routing")
    reference = config.get("service_reference")
    if reference is not None:
        path = Path(reference["path"])
        target = HERE / path
        if (path.is_absolute() or ".." in path.parts or not target.is_file() or
                digest(target) != reference["sha256"] or
                reference.get("status") != "candidate_not_gpu_validated"):
            raise ValueError("单实例复现参考摘要不符，禁止混用参考身份")
    if config["pool"]["protocol"] != "tcp":
        raise ValueError("本单机隔离网络示例使用TCP；RDMA须另行冻结原生部署，不自动替换")
    if any(type(config["pool"][k]) is not int or config["pool"][k] <= 0 for k in
           ["size_gib", "client_buffer_gib_per_gpu", "host_reserve_gib"]):
        raise ValueError("池、每卡缓冲和host预留必须为正整数GiB")
    engine = config["engine"]
    if type(engine.get("enforce_eager", True)) is not bool:
        raise ValueError("enforce_eager必须为布尔值")
    allowed_env = {"VLLM_ENGINE_READY_TIMEOUT_S", "VLLM_HTTP_TIMEOUT_KEEP_ALIVE", "VLLM_USE_V2_MODEL_RUNNER",
                   "VLLM_USE_DIRECT_DCP_A2A", "VLLM_USE_DIRECT_DCP_Q_GATHER", "VLLM_USE_DIRECT_DCP_KV_GATHER",
                   "VLLM_ALLREDUCE_USE_FLASHINFER", "VLLM_KIMI_K3_SHARD_SP_SHARED_EXPERT", "VLLM_USE_NCCL_SYMM_MEM",
                   "VLLM_ENABLE_GEMM_RS", "TOKENSPEED_MLA_FP16_PARTIALS"}
    environment = engine.get("environment", {})
    if (not isinstance(environment, dict) or set(environment) - allowed_env or
            any(not isinstance(v, str) or not re.fullmatch(r"[0-9]+", v) for v in environment.values())):
        raise ValueError("engine.environment仅接受冻结的原生性能开关，不能覆盖路由、GPU或模型身份")
    if (type(engine["tp"]) is not int or engine["tp"] < 1 or type(engine["dcp"]) is not int or
            engine["dcp"] < 1 or engine["tp"] % engine["dcp"] or
            not 0 < engine["gpu_memory_utilization"] < 1 or engine["max_num_seqs"] < 1):
        raise ValueError("TP/DCP或显存参数无效")
    if config["model"]["native_context_length"] < 1:
        raise ValueError("必须冻结完整原生上下文，不能默认为4096")
    speculative = engine.get("speculative")
    if speculative is not None:
        if (not isinstance(speculative, dict) or set(speculative) -
                {"method", "num_speculative_tokens", "draft_sample_method", "draft_model", "attention_backend"} or
                not {"method", "num_speculative_tokens", "draft_sample_method", "draft_model"} <= set(speculative) or
                speculative["method"] != "dspark" or
                type(speculative["num_speculative_tokens"]) is not int or speculative["num_speculative_tokens"] < 1 or
                speculative["draft_sample_method"] not in ("probabilistic", "greedy")):
            raise ValueError("speculative仅接受原生DSpark及真实采样参数，禁止合成接受率")
        if "attention_backend" in speculative and speculative["attention_backend"] != "TOKENSPEED_MLA":
            raise ValueError("草稿attention_backend仅支持冻结参考中的TOKENSPEED_MLA")
        draft = speculative["draft_model"]
        if (not isinstance(draft, dict) or set(draft) != {"path", "revision", "manifest", "repo_id"} or
                any(not isinstance(draft[key], str) or not draft[key] for key in draft) or
                not re.fullmatch(r"[0-9a-f]{40}", draft["revision"])):
            raise ValueError("DSpark草稿模型必须冻结repo_id、完整revision、本地路径和文件清单")
    protected = ("--model", "--port", "--host", "--kv-transfer", "--max-model-len",
                 "--tensor-parallel", "--decode-context", "--gpu-memory", "--kv-cache",
                 "--served-model", "--api-key", "--speculative", "--cpu-offload", "--mamba-cache-mode", "--enforce-eager", "--max-num-seqs",
                 "--no-enable-prefix-caching", "--prefix-caching-hash-algo", "--disable-log-stats", "--router-", "--kv-events")
    args = engine["extra_args"]
    if not isinstance(args, list) or any(not isinstance(x, str) for x in args):
        raise ValueError("extra_args必须是argv字符串数组")
    if any(x == "--language-model-only" or x.startswith("--language-model-only=") for x in args):
        raise ValueError("Day0上线验收优先于复现参数；禁止language-model-only禁用图文")
    if any(x.startswith(protected) or "synthetic_acceptance" in x for x in args):
        raise ValueError("extra_args不能覆盖身份、端口、预算、缓存或启用合成接受率")
    instances = config["instances"]
    if not instances or len({i["name"] for i in instances}) != len(instances):
        raise ValueError("实例名称必须唯一")
    for item in instances:
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,20}", item["name"]):
            raise ValueError("实例名称无效")
        if item["name"] in {"master", "provider", "frontend", "etcd", "nats"}:
            raise ValueError("实例名称不能覆盖基础服务")
        if (len(item["gpus"]) != engine["tp"] or len(set(item["gpus"])) != len(item["gpus"]) or
                any(type(g) is not int or g < 0 for g in item["gpus"])):
            raise ValueError("每个实例的独占GPU数量必须等于TP")
        ipaddress.IPv4Address(item["bind_ip"])
    if config["execution_strategy"] == "concurrent":
        seen = set()
        for item in instances:
            if seen & set(item["gpus"]):
                raise ValueError("并行实例不可重复占用GPU；Kimi TP8请用串行切换")
            seen.update(item["gpus"])
        ips = [x["bind_ip"] for x in instances]
        if len(set(ips)) != len(ips) or "0.0.0.0" in ips:
            raise ValueError("同机并行实例19181需要不同bind_ip和容器网络命名空间")


def freeze_model(model_dir: Path, out: Path) -> None:
    model_dir = model_dir.resolve()
    if out.exists() or model_dir in out.resolve().parents:
        raise ValueError("清单必须写到模型目录外的新路径，不覆盖既有证明")
    if not model_dir.is_dir() or not (model_dir / "config.json").is_file() or not list(model_dir.glob("*.safetensors")):
        raise ValueError("需要已下载的完整模型目录；本工具不下载模型")
    files = []
    out.parent.mkdir(parents=True, exist_ok=True)
    progress = out.with_name(out.name + ".progress.log")
    if progress.exists():
        raise ValueError("清单进度日志已存在，请使用新输出路径")
    for path in sorted(model_dir.rglob("*")):
        if path.is_file():
            if model_dir not in path.resolve().parents:
                raise ValueError("请先物化模型snapshot；不能遗漏目录外的symlink目标")
            files.append({"path": str(path.relative_to(model_dir)), "bytes": path.stat().st_size,
                          "sha256": digest(path)})
            with progress.open("a") as log:
                log.write(json.dumps(files[-1], ensure_ascii=False) + "\n")
            print(f"已冻结 {path.name}", flush=True)
    write_json(out, {"schema": "model_files_sha256_v1", "files": files})


def check_model(config: dict, draft: bool = False) -> dict:
    model = config["engine"]["speculative"]["draft_model"] if draft else config["model"]
    root, path = Path(model["path"]), Path(model["manifest"])
    if (not root.is_absolute() or not path.is_absolute() or not path.is_file() or not root.is_dir() or
            not model["revision"] or model["revision"].startswith("SET_")):
        raise ValueError("先填写真实模型绝对路径、revision及freeze-model生成的清单")
    manifest = json.loads(path.read_text())
    if manifest.get("schema") != "model_files_sha256_v1" or not manifest.get("files"):
        raise ValueError("模型文件清单为空或格式无效")
    expected = set()
    for entry in manifest["files"]:
        relative = Path(entry["path"])
        target = root / relative
        if (relative.is_absolute() or ".." in relative.parts or entry["path"] in expected or
                root.resolve() not in target.resolve().parents or not target.is_file() or
                target.stat().st_size != entry["bytes"] or digest(target) != entry["sha256"]):
            raise ValueError(f"模型文件校验失败：{entry['path']}")
        expected.add(entry["path"])
    actual = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}
    if actual != expected or "config.json" not in expected or not any(x.endswith(".safetensors") for x in expected):
        raise ValueError("模型清单必须覆盖所有文件和权重")
    hf = json.loads((root / "config.json").read_text())
    native = hf.get("text_config", hf).get("max_position_embeddings")
    if not draft and native != model["native_context_length"]:
        raise ValueError("配置的完整上下文与实际模型config不符；不自动裁剪上下文")
    if draft and "DSparkDraftModel" not in hf.get("architectures", []):
        raise ValueError("草稿模型config未声明原生DSparkDraftModel架构")
    return {"manifest_sha256": digest(path), "revision": model["revision"], "files": len(expected),
            "native_context_length": native}


def speculative_config(config: dict) -> dict | None:
    spec = config["engine"].get("speculative")
    if spec is None:
        return None
    result = {"method": spec["method"], "model": "/draft-model", "revision": spec["draft_model"]["revision"],
            "num_speculative_tokens": spec["num_speculative_tokens"],
            "draft_sample_method": spec["draft_sample_method"], "rejection_sample_method": "standard"}
    if "attention_backend" in spec:
        result["attention_backend"] = spec["attention_backend"]
    return result


def worker_args(config: dict) -> list[str]:
    engine = config["engine"]
    args = ["--trust-remote-code", "--served-model-name", config["model"]["served_name"],
            "--tensor-parallel-size", str(engine["tp"]), "--decode-context-parallel-size", str(engine["dcp"]),
            "--gpu-memory-utilization", str(engine["gpu_memory_utilization"]),
            "--kv-cache-dtype", engine["kv_cache_dtype"], "--enable-prefix-caching"]
    if engine["hybrid"]:
        args += ["--mamba-cache-mode", "all"]
    if engine.get("enforce_eager", True):
        args += ["--enforce-eager"]
    spec = speculative_config(config)
    if spec is not None:
        args += ["--speculative-config", json.dumps(spec, separators=(",", ":"))]
    return args + engine["extra_args"]


def directories(path: Path) -> None:
    for name in ["logs", "state", "cache", "tmp"]:
        (path / name).mkdir(parents=True, exist_ok=True)


def routing_contract(config: dict) -> dict | None:
    if config["backend"] != "dynamo-vllm":
        return None
    mode = config["routing"]["mode"]
    return {"frontend": "dynamo.frontend", "api_port": 19180, "mode": mode,
            "load_signal": {"kv": "projected_prefill_decode_load", "least-loaded": "active_connections"}.get(mode),
            "kv_aware": mode == "kv", "kv_event_scope": "worker_gpu" if mode == "kv" else None,
            "shared_pool_aware": False,
            "kv_event_ingestion_acceptance": "not_tested" if mode == "kv" else "not_enabled",
            "execution_strategy": config["execution_strategy"],
            "configured_workers": [item["name"] for item in config["instances"]],
            "load_distribution_acceptance": "not_tested",
            "cross_instance_kv_acceptance": "not_tested"}


def service(run: Path, manifest: dict, role: str, directory: Path, command: list[str], health: list[str]) -> dict:
    directories(directory)
    return {"image": manifest["config"]["image"], "pull_policy": "never", "runtime": "nvidia",
            "user": f"{os.getuid()}:{os.getgid()}",
            "labels": {LABEL: manifest["id"]}, "logging": {"driver": "none"}, "init": True,
            "entrypoint": ["bash", "/assets/entrypoint.sh"], "command": command,
            "environment": {"NVIDIA_VISIBLE_DEVICES": "none", "NVIDIA_DRIVER_CAPABILITIES": "compute,utility",
                            "PYTHONHASHSEED": "0", "MOONCAKE_STORE_BACKEND": "cpp",
                            "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"},
            "volumes": [f"{run / 'assets'}:/assets:ro", f"{directory}:/run"],
            "ulimits": {"memlock": {"soft": -1, "hard": -1}}, "cap_add": ["IPC_LOCK"],
            "healthcheck": {"test": ["CMD", "python3", "/assets/container_app.py", *health],
                            "interval": "5s", "timeout": "10s", "retries": 1440},
            "stop_grace_period": "120s"}


def instance_service(run: Path, manifest: dict, item: dict, instance_dir: Path, index: int) -> dict:
    config = manifest["config"]
    rpc_port = 51001 + index
    kv = {"kv_connector": "MooncakeStoreConnector", "kv_role": "kv_both",
          "kv_load_failure_policy": "recompute", "kv_connector_extra_config": {
              "cache_prefix": manifest["cache_prefix"], "lookup_rpc_port": rpc_port,
              "save_decode_cache": True}}
    mooncake = {"mode": "standalone-store", "metadata_server": "P2PHANDSHAKE",
                "master_server_address": "master:50051", "global_segment_size": 0,
                "local_buffer_size": config["pool"]["client_buffer_gib_per_gpu"] * GIB,
                "protocol": "tcp", "device_name": "", "enable_offload": False}
    directories(instance_dir)
    write_json(instance_dir / "mooncake.json", mooncake)
    args = worker_args(config) + ["--kv-transfer-config", json.dumps(kv, separators=(",", ":"))]
    if config["backend"] == "dynamo-vllm":
        if config["routing"]["mode"] == "kv":
            events = {"publisher": "zmq", "topic": "kv-events", "endpoint": f"tcp://*:{20080 + index}",
                      "enable_kv_cache_events": True}
            args += ["--kv-events-config", json.dumps(events, separators=(",", ":"))]
        command = ["bash", "/assets/vendor/dynamo/examples/backends/vllm/launch/agg_worker.sh",
                   "--model", "/model", *args]
        health = ["http-health", "http://127.0.0.1:19181/health"]
    else:
        command = ["vllm", "serve", "/model", "--host", "0.0.0.0", "--port", "19181", "--enable-prompt-tokens-details",
                   "--max-model-len", str(config["model"]["native_context_length"]),
                   "--max-num-seqs", str(config["engine"]["max_num_seqs"]), *args]
        health = ["http-health", "http://127.0.0.1:19181/health"]
    result = service(run, manifest, item["name"], instance_dir, command, health)
    result["volumes"].append(f"{Path(config['model']['path'])}:/model:ro")
    if config["engine"].get("speculative") is not None:
        result["volumes"].append(f"{Path(config['engine']['speculative']['draft_model']['path'])}:/draft-model:ro")
    result["ipc"] = "host"
    result["ports"] = [f"{item['bind_ip']}:19181:19181"]
    result["deploy"] = {"resources": {"reservations": {"devices": [
        {"driver": "nvidia", "device_ids": [str(g) for g in item["gpus"]], "capabilities": ["gpu"]}]}}}
    result["environment"].update({"NVIDIA_VISIBLE_DEVICES": ",".join(str(g) for g in item["gpus"]),
        "MOONCAKE_CONFIG_PATH": "/run/mooncake.json", "VLLM_ENGINE_READY_TIMEOUT_S": "7200",
        "ETCD_ENDPOINTS": "http://etcd:2379", "NATS_SERVER": "nats://nats:4222",
        "DYN_NAMESPACE": manifest["project"], "DYN_REQUEST_PLANE": "tcp",
        "DYN_EVENT_PLANE": "nats",
        "DYN_SYSTEM_PORT": "19181", "DYN_HTTP_PORT": "19180",
        "MAX_MODEL_LEN": str(config["model"]["native_context_length"]),
        "MAX_CONCURRENT_SEQS": str(config["engine"]["max_num_seqs"])})
    result["environment"].update(config["engine"].get("environment", {}))
    return result


def prepare(config: dict, task_root: Path) -> Path:
    validate(config)
    task_root = task_root.resolve()
    if HERE == task_root or HERE in task_root.parents:
        raise ValueError("task-root必须在示例源码目录之外")
    run = task_root / "single-node-kv" / fresh()
    if HERE == run or HERE in run.parents:
        raise ValueError("生成目录不可位于源码内部")
    run.mkdir(parents=True, exist_ok=False)
    shutil.copytree(HERE, run / "assets", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    identifier = uuid.uuid4().hex
    identity = {"image": config["image"], "model_revision": config["model"]["revision"],
                "model_manifest_sha256": digest(Path(config["model"]["manifest"])) if Path(config["model"]["manifest"]).is_file() else None,
                "served_name": config["model"]["served_name"], "engine": config["engine"]}
    if "service_reference" in config:
        identity["service_reference"] = config["service_reference"]
    spec = config["engine"].get("speculative")
    if spec is not None:
        draft = spec["draft_model"]
        draft_identity = {"repo_id": draft["repo_id"], "revision": draft["revision"],
                          "manifest_sha256": digest(Path(draft["manifest"])) if Path(draft["manifest"]).is_file() else None}
        identity["engine"] = {**config["engine"], "speculative": {**spec, "draft_model": draft_identity}}
        identity["draft_model"] = draft_identity
    prefix = "kseo-" + hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    manifest = {"schema": "single_node_kv_run_v1", "id": identifier, "project": "kseokv-" + identifier,
                "task_root": str(task_root), "run_dir": str(run), "config": config, "cache_prefix": prefix,
                "identity": identity, "routing": routing_contract(config),
                "speculative": {"enabled": spec is not None, "native_config": speculative_config(config),
                                "runtime_acceptance": "not_tested"},
                "execution_status": "prepared_not_executed", "production_acceptance": "not_tested"}
    launch = run / "assets/vendor/dynamo/examples/backends/vllm/launch/agg.sh"
    text = launch.read_text()
    demo_cap = ': "${_PROFILE_OVERRIDE_VLLM_KV_CACHE_BYTES:=1119388000}"'
    eager_launch = 'python -m "$WORKER_MODULE" --model "$MODEL" --enforce-eager'
    if (text.count(demo_cap) != 1 or text.count("python -m dynamo.frontend &") != 1 or
            text.count(eager_launch) != 1):
        raise ValueError("官方agg.sh已变化，禁止静默套用launch改动")
    adapted = text.replace(demo_cap, "unset _PROFILE_OVERRIDE_VLLM_KV_CACHE_BYTES # KSEO: use native GPU memory profiling")
    adapted = adapted.replace("python -m dynamo.frontend &", ": # KSEO: one shared native frontend is managed separately")
    adapted = adapted.replace(eager_launch, eager_launch.removesuffix(" --enforce-eager"))
    adapted = adapted.replace("# Aggregated serving on a single GPU.", "# KSEO derivative: worker-only; shared native frontend; remove demo KV byte cap.")
    (launch.parent / "agg_worker.sh").write_text(adapted)
    manifest["source_sha256"] = {str(p.relative_to(run / "assets")): digest(p)
        for p in (run / "assets").rglob("*") if p.is_file()}
    write_json(run / "manifest.json", manifest)
    compose = {"name": manifest["project"], "services": {}}
    services = compose["services"]
    services["master"] = service(run, manifest, "master", run / "pool/master",
        ["mooncake_master", "--rpc_port=50051", "--default_kv_lease_ttl=30000",
         "--eviction_high_watermark_ratio=0.95", "--eviction_ratio=0.1", "--logtostderr"], ["tcp-health", "50051"])
    provider_dir = run / "pool/provider"
    write_json(provider_dir / "provider.json", {"master": "master:50051", "bytes": config["pool"]["size_gib"] * GIB})
    services["provider"] = service(run, manifest, "provider", provider_dir,
        ["python3", "/assets/container_app.py", "provider", "--config", "/run/provider.json"], ["provider-health"])
    services["provider"]["depends_on"] = {"master": {"condition": "service_healthy"}}
    if config["backend"] == "dynamo-vllm":
        etcd_dir = run / "infra/etcd"
        etcd_dir.mkdir(parents=True)
        etcd_dir.chmod(0o777)  # Official image UID 1001 needs its own writable bind mount.
        services["etcd"] = {"image": "bitnamilegacy/etcd:3.6.1", "pull_policy": "never", "labels": {LABEL: identifier},
            "logging": {"driver": "none"}, "environment": {"ALLOW_NONE_AUTHENTICATION": "yes"},
            "volumes": [f"{etcd_dir}:/bitnami/etcd"], "entrypoint": ["bash", "-c"],
            "command": ["exec /opt/bitnami/scripts/etcd/entrypoint.sh /opt/bitnami/scripts/etcd/run.sh > /bitnami/etcd/process.log 2>&1"]}
        nats_dir = run / "infra/nats"
        nats_dir.mkdir(parents=True)
        services["nats"] = {"image": "nats:2.11.4", "pull_policy": "never", "labels": {LABEL: identifier},
            "logging": {"driver": "none"}, "entrypoint": ["/nats-server"],
            "user": f"{os.getuid()}:{os.getgid()}",
            "volumes": [f"{run / 'assets/vendor/dynamo/dev/nats-server.conf'}:/etc/nats/nats-server.conf:ro", f"{nats_dir}:/run"],
            "command": ["-c", "/etc/nats/nats-server.conf", "-sd", "/run/data", "-l", "/run/process.log"]}
        frontend = service(run, manifest, "frontend", run / "infra/frontend",
            ["python3", "-m", "dynamo.frontend", "--http-port", "19180", "--router-mode", config["routing"]["mode"]],
            ["http-health", "http://127.0.0.1:19180/live"])
        frontend["environment"].update({"ETCD_ENDPOINTS": "http://etcd:2379", "NATS_SERVER": "nats://nats:4222",
            "DYN_NAMESPACE": manifest["project"], "DYN_REQUEST_PLANE": "tcp", "DYN_EVENT_PLANE": "nats"})
        frontend["ports"] = ["19180:19180"]
        frontend["volumes"].append(f"{Path(config['model']['path'])}:/model:ro")
        frontend["depends_on"] = {"etcd": {"condition": "service_started"}, "nats": {"condition": "service_started"}}
        services["frontend"] = frontend
    manifest["instances"] = {}
    for index, item in enumerate(config["instances"]):
        directory = run / "instances" / item["name"] / fresh()
        services[item["name"]] = instance_service(run, manifest, item, directory, index)
        manifest["instances"][item["name"]] = {"directory": str(directory), "status": "prepared_not_executed"}
    write_json(run / "compose.json", compose)
    manifest["compose_sha256"] = digest(run / "compose.json")
    write_json(run / "manifest.json", manifest)
    return run


def load_run(run: Path) -> dict:
    run = run.resolve()
    manifest = json.loads((run / "manifest.json").read_text())
    if (manifest["schema"] != "single_node_kv_run_v1" or manifest["run_dir"] != str(run) or
            Path(manifest["task_root"]).resolve() not in run.parents or
            manifest["project"] != "kseokv-" + manifest["id"] or
            digest(run / "compose.json") != manifest["compose_sha256"]):
        raise ValueError("准备包路径、归属或Compose摘要不符")
    validate(manifest["config"])
    if manifest.get("routing") != routing_contract(manifest["config"]):
        raise ValueError("路由合同与冻结配置不一致，请重新prepare")
    expected_spec = {"enabled": manifest["config"]["engine"].get("speculative") is not None,
                     "native_config": speculative_config(manifest["config"]), "runtime_acceptance": "not_tested"}
    if manifest.get("speculative") != expected_spec:
        raise ValueError("投机解码合同与冻结配置不一致，请重新prepare")
    if digest(Path(__file__)) != manifest["source_sha256"]["manage.py"]:
        raise ValueError("控制器已更新；请使用该准备包assets/deploy.sh，或重新prepare")
    for name, expected in manifest["source_sha256"].items():
        if digest(run / "assets" / name) != expected:
            raise ValueError(f"已冻结源码改变：{name}")
    return manifest


@contextmanager
def locked(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".single-node-kv.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def command(run: Path, argv: list[str], check: bool = True) -> subprocess.CompletedProcess:
    event = run / "events" / fresh()
    event.mkdir(parents=True)
    write_json(event / "command.json", {"argv": argv, "cwd": str(run)})
    try:
        with (event / "stdout.log").open("w") as out, (event / "stderr.log").open("w") as err:
            process = subprocess.run(argv, cwd=run, stdout=out, stderr=err, text=True, check=False)
        result = subprocess.CompletedProcess(argv, process.returncode,
            (event / "stdout.log").read_text(), (event / "stderr.log").read_text())
    except BaseException as error:
        write_json(event / "result.json", {"status": "interrupted_or_failed", "error": type(error).__name__})
        raise
    write_json(event / "result.json", {"returncode": result.returncode})
    if check and result.returncode:
        raise RuntimeError(f"命令退出{result.returncode}，完整日志：{event}")
    return result


def compose_command(run: Path, manifest: dict, args: list[str], check: bool = True):
    return command(run, ["docker", "compose", "--project-name", manifest["project"],
                        "--file", str(run / "compose.json"), *args], check)


def containers(run: Path, manifest: dict) -> list[dict]:
    ids = command(run, ["docker", "ps", "-aq", "--filter", f"label={LABEL}={manifest['id']}"]).stdout.split()
    if not ids:
        return []
    result = json.loads(command(run, ["docker", "inspect", *ids]).stdout)
    allowed = set(json.loads((run / "compose.json").read_text())["services"])
    for item in result:
        labels = item["Config"]["Labels"]
        if (labels.get(LABEL) != manifest["id"] or labels.get("com.docker.compose.project") != manifest["project"] or
                labels.get("com.docker.compose.service") not in allowed):
            raise ValueError("发现归属不符的容器，禁止清理或继续部署")
    write_json(run / "containers.latest.json", result)
    return result


def active_instances(items: list[dict], config: dict) -> dict:
    names = {x["name"] for x in config["instances"]}
    return {x["Config"]["Labels"]["com.docker.compose.service"]: x for x in items
            if x["State"]["Running"] and x["Config"]["Labels"]["com.docker.compose.service"] in names}


def local_docker(run: Path) -> str:
    endpoint = os.environ.get("DOCKER_HOST", "")
    if endpoint and not endpoint.startswith("unix://"):
        raise ValueError("单机脚本只允许本机Unix Docker endpoint")
    context = json.loads(command(run, ["docker", "context", "inspect"]).stdout)
    if not context[0]["Endpoints"]["docker"]["Host"].startswith("unix://"):
        raise ValueError("当前Docker context不是本机Unix socket")
    daemon = command(run, ["docker", "info", "--format", "{{.ID}}"]).stdout.strip()
    if not daemon:
        raise ValueError("Docker daemon身份未知")
    return daemon


def available_memory() -> int:
    return int(next(x.split()[1] for x in Path("/proc/meminfo").read_text().splitlines()
                    if x.startswith("MemAvailable:"))) * 1024


def preflight(run: Path, manifest: dict) -> None:
    daemon = local_docker(run)
    command(run, ["docker", "compose", "version"])
    compose_command(run, manifest, ["config", "--quiet"])
    model_identity = check_model(manifest["config"])
    if model_identity["manifest_sha256"] != manifest["identity"]["model_manifest_sha256"]:
        raise ValueError("prepare后模型清单改变，请重新prepare")
    draft_identity = check_model(manifest["config"], draft=True) if manifest["config"]["engine"].get("speculative") else None
    if draft_identity and draft_identity["manifest_sha256"] != manifest["identity"]["draft_model"]["manifest_sha256"]:
        raise ValueError("prepare后草稿模型清单改变，请重新prepare")
    available = available_memory()
    config = manifest["config"]
    gpu_count = (sum(len(x["gpus"]) for x in config["instances"]) if config["execution_strategy"] == "concurrent"
                 else max(len(x["gpus"]) for x in config["instances"]))
    required = (config["pool"]["size_gib"] + gpu_count * config["pool"]["client_buffer_gib_per_gpu"] + config["pool"]["host_reserve_gib"]) * GIB
    if available < required:
        raise ValueError("当前可用CPU内存不足，禁止自动下调池/上下文后冒充原配置")
    compose = json.loads((run / "compose.json").read_text())
    images = {}
    for ref in {value["image"] for value in compose["services"].values()}:
        data = json.loads(command(run, ["docker", "image", "inspect", ref]).stdout)[0]
        images[ref] = data
    args = ["docker", "run", "--rm", "--runtime=nvidia", "--env", "NVIDIA_VISIBLE_DEVICES=none",
            "--env", "NVIDIA_DRIVER_CAPABILITIES=compute,utility", "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--volume", f"{run / 'assets'}:/assets:ro", "--entrypoint", "python3",
            images[config["image"]]["Id"], "/assets/container_app.py", "capabilities"]
    if config["backend"] == "dynamo-vllm":
        args += ["--dynamo", "--router-mode", config["routing"]["mode"]]
    if config["engine"]["hybrid"]:
        args += ["--hybrid"]
    if config["engine"].get("speculative"):
        args += ["--speculative-method", config["engine"]["speculative"]["method"]]
    capability = json.loads(command(run, args).stdout.strip().splitlines()[-1])
    if capability["packages"]["mooncake-transfer-engine"] != config["mooncake_version"]:
        raise ValueError("实际Mooncake版本与配置不符")
    if config["engine"].get("speculative"):
        support = capability.get("speculative") or {}
        if support.get("method") != config["engine"]["speculative"]["method"] or support.get("native_supported") is not True:
            raise ValueError("镜像未提供原生DSpark能力；禁止静默关闭投机解码")
    if config["backend"] == "dynamo-vllm":
        routing = capability.get("routing") or {}
        if routing.get("mode") != config["routing"]["mode"] or routing.get("cli_supported") is not True:
            raise ValueError("镜像未提供所选原生Dynamo路由能力；禁止静默回退到轮询")
        if config["routing"]["mode"] == "kv" and routing.get("kv_event_bridge_supported") is not True:
            raise ValueError("镜像未提供原生KV事件桥接能力；禁止静默回退到纯负载路由")
    for value in compose["services"].values():
        value["image"] = images[value["image"]]["Id"]
    manifest["identity"]["resolved_image_id"] = images[config["image"]]["Id"]
    manifest["cache_prefix"] = "kseo-" + hashlib.sha256(json.dumps(manifest["identity"], sort_keys=True).encode()).hexdigest()
    for index, item in enumerate(config["instances"]):
        value = instance_service(run, manifest, item, Path(manifest["instances"][item["name"]]["directory"]), index)
        value["image"] = images[config["image"]]["Id"]
        compose["services"][item["name"]] = value
    write_json(run / "compose.json", compose)
    manifest.update(compose_sha256=digest(run / "compose.json"),
                    preflight={"passed": True, "scope": "identity_and_CPU_capability_only",
                               "docker_daemon_id": daemon,
                               "model": model_identity, "draft_model": draft_identity, "images": images, "capability": capability,
                               "memory_required_bytes": required, "memory_available_bytes": available},
                    execution_status="preflight_passed_model_not_started")
    write_json(run / "manifest.json", manifest)


def action(run: Path, operation: str, instance: str | None = None) -> dict:
    run = run.resolve()
    manifest = load_run(run)
    with locked(Path(manifest["task_root"])):
        config = manifest["config"]
        if operation == "preflight":
            if manifest.get("preflight", {}).get("passed"):
                raise ValueError("本准备包已经冻结身份；更改配置请重新prepare")
            if containers(run, manifest):
                raise ValueError("请在首次启动前执行preflight；运行中不重绑镜像/身份")
            preflight(run, manifest)
            return manifest["preflight"]
        daemon = local_docker(run)
        if manifest.get("preflight", {}).get("docker_daemon_id", daemon) != daemon:
            raise ValueError("本机Docker daemon身份已改变，不能操作原部署")
        if operation == "status":
            return {"containers": containers(run, manifest), "routing": manifest["routing"],
                    "speculative": manifest["speculative"],
                    "production_acceptance": "not_tested"}
        if operation.startswith("start") and not manifest.get("preflight", {}).get("passed"):
            raise ValueError("先执行preflight并冻结真实模型/镜像身份")
        current = containers(run, manifest)
        active = active_instances(current, config)
        if operation == "start-pool":
            if current:
                raise ValueError("池或实例已存在；请status核对，禁止覆盖已有池")
            names = ["master", "provider"] + (["etcd", "nats", "frontend"] if config["backend"] == "dynamo-vllm" else [])
            compose_command(run, manifest, ["up", "-d", "--wait", "--wait-timeout", str(config["startup_timeout_seconds"]), *names])
        elif operation == "start-instance":
            item = next((x for x in config["instances"] if x["name"] == instance), None)
            if item is None or instance in active:
                raise ValueError("实例名称无效或已在运行")
            running_roles = {x["Config"]["Labels"]["com.docker.compose.service"] for x in current
                             if x["State"]["Running"] and x["State"].get("Health", {}).get("Status", "healthy") == "healthy"}
            required_roles = {"master", "provider"} | ({"frontend", "etcd", "nats"} if config["backend"] == "dynamo-vllm" else set())
            if not required_roles <= running_roles:
                raise ValueError("必须先启动并确认独立CPU KV池健康")
            if config["execution_strategy"] == "sequential" and active:
                raise ValueError("串行策略：先停止原实例，保留共享池，再启动新实例")
            for old in config["instances"]:
                if old["name"] in active and set(old["gpus"]) & set(item["gpus"]):
                    raise ValueError("GPU被本任务其他实例占用")
            # Check every owned deployment, including a different run directory on this host.
            others = command(run, ["docker", "ps", "-q", "--filter", f"label={LABEL}"]).stdout.split()
            if others:
                for old in json.loads(command(run, ["docker", "inspect", *others]).stdout):
                    for request in old.get("HostConfig", {}).get("DeviceRequests") or []:
                        if set(map(str, item["gpus"])) & set(request.get("DeviceIDs") or []):
                            raise ValueError("GPU已被另一个已登记部署占用")
            identity = check_model(config)
            if identity != manifest["preflight"]["model"]:
                raise ValueError("实际权重身份已改变")
            if config["engine"].get("speculative") and check_model(config, draft=True) != manifest["preflight"]["draft_model"]:
                raise ValueError("实际草稿模型身份已改变")
            gpu_lines = command(run, ["nvidia-smi", "--query-gpu=index,uuid", "--format=csv,noheader,nounits"]).stdout.splitlines()
            mapping = {int(x.split(",")[0].strip()): x.split(",")[1].strip() for x in gpu_lines if x.strip()}
            if not set(item["gpus"]) <= set(mapping):
                raise ValueError("指定GPU在本机不存在")
            busy = command(run, ["nvidia-smi", "--query-compute-apps=gpu_uuid,pid", "--format=csv,noheader,nounits"]).stdout
            if any(line.split(",")[0].strip() in {mapping[g] for g in item["gpus"]} for line in busy.splitlines()):
                raise ValueError("指定GPU仍有计算进程；不自动终止其他任务")
            directory = run / "instances" / instance / fresh()
            spec = instance_service(run, manifest, item, directory, config["instances"].index(item))
            spec["image"] = manifest["preflight"]["images"][config["image"]]["Id"]
            compose = json.loads((run / "compose.json").read_text())
            compose["services"][instance] = spec
            write_json(run / "compose.json", compose)
            manifest["compose_sha256"] = digest(run / "compose.json")
            manifest["instances"][instance] = {"directory": str(directory), "status": "starting"}
            write_json(run / "manifest.json", manifest)
            compose_command(run, manifest, ["up", "-d", "--no-deps", "--force-recreate", "--wait",
                                           "--wait-timeout", str(config["startup_timeout_seconds"]), instance])
            manifest["instances"][instance]["status"] = "process_healthy_not_accepted"
        elif operation == "stop-instance":
            if instance not in {x["name"] for x in config["instances"]}:
                raise ValueError("实例名称无效")
            compose_command(run, manifest, ["stop", "--timeout", "120", instance])
            compose_command(run, manifest, ["rm", "--force", instance])
            manifest["instances"][instance]["status"] = "stopped_pool_preserved"
        elif operation == "stop-pool":
            if active:
                raise ValueError("仍有实例运行，不能停止共享池；先stop-instance")
            compose_command(run, manifest, ["down", "--timeout", "120"])
            manifest["execution_status"] = "owned_services_stopped"
        else:
            raise ValueError("未知操作")
        write_json(run / "manifest.json", manifest)
        return {"operation": operation, "containers": containers(run, manifest), "routing": manifest["routing"],
                "speculative": manifest["speculative"],
                "production_acceptance": "not_tested"}


def build_image(task_root: Path, base: str, tag: str, version: str) -> Path:
    run = task_root.resolve() / "single-node-kv-build" / fresh()
    run.mkdir(parents=True)
    local_docker(run)
    command(run, ["docker", "pull", base])
    image = json.loads(command(run, ["docker", "image", "inspect", base]).stdout)[0]
    digests = image.get("RepoDigests") or []
    if not digests:
        raise ValueError("官方base必须有不可变RepoDigest")
    command(run, ["docker", "build", "--file", str(HERE / "Dockerfile"), "--tag", tag,
                  "--build-arg", "BASE_IMAGE=" + digests[0], "--build-arg", "MOONCAKE_VERSION=" + version, str(HERE)])
    final = json.loads(command(run, ["docker", "image", "inspect", tag]).stdout)[0]
    write_json(run / "image.json", {"base": image, "result": final, "mooncake_version": version,
                                   "Dockerfile_sha256": digest(HERE / "Dockerfile")})
    return run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action")
    prep = sub.add_parser("prepare", help="离线生成；不联网、不运行Docker")
    prep.add_argument("--config", type=Path, required=True)
    prep.add_argument("--task-root", type=Path, required=True)
    freeze = sub.add_parser("freeze-model", help="读取本地模型并生成完整SHA256清单，不使用GPU")
    freeze.add_argument("--model-dir", type=Path, required=True)
    freeze.add_argument("--out", type=Path, required=True)
    build = sub.add_parser("build-image", help="未来执行：拉取官方base并只安装固定Mooncake SDK")
    build.add_argument("--task-root", type=Path, required=True)
    build.add_argument("--base-image", default="nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.7.0-kimi-k3.1-pro-dev.1")
    build.add_argument("--tag", default="kseo-kimi-mooncake:1.7.0-dev1-mc0314")
    build.add_argument("--mooncake-version", default="0.3.14")
    for name in ["preflight", "start-pool", "start-instance", "status", "stop-instance", "stop-pool"]:
        command_parser = sub.add_parser(name)
        command_parser.add_argument("--run-dir", type=Path, required=True)
        if name.endswith("instance"):
            command_parser.add_argument("--instance", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action is None:
            parser.print_help()
        elif args.action == "prepare":
            print(prepare(json.loads(args.config.read_text()), args.task_root))
        elif args.action == "freeze-model":
            freeze_model(args.model_dir, args.out)
        elif args.action == "build-image":
            print(build_image(args.task_root, args.base_image, args.tag, args.mooncake_version))
        else:
            print(json.dumps(action(args.run_dir, args.action, getattr(args, "instance", None)), ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        parser.error(str(error))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
