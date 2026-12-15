#!/usr/bin/env python3
"""Freeze a single-node KSEO native deployment for DeepSeek-V4.1-Flash-1214."""

import argparse
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import shutil
from uuid import uuid4

from strict_context import MODULE as VLLM_CAPACITY_MODULE, write_strict_context

SERVED_NAME = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
BASE_IMAGE = "nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.7.1"
KSEO_REVISION = "5166e503dc924d8cdb69261d6684030a0c238d4e"
GIB = 2**30
STORE_MASTER = "127.0.0.1:50051"

SPECULATIVE_CONFIG = {
    "method": "dspark",
    "num_speculative_tokens": 5,
    "draft_sample_method": "probabilistic",
    "rejection_sample_method": "standard",
    "enable_adaptive_verification": False,
}


def freeze_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def native_worker_args(cache_prefix, lookup_port, event_port):
    kv = {
        "kv_connector": "MooncakeStoreConnector",
        "kv_role": "kv_both",
        "kv_load_failure_policy": "recompute",
        "kv_connector_extra_config": {
            "cache_prefix": cache_prefix,
            "lookup_rpc_port": lookup_port,
            "save_decode_cache": True,
        },
    }
    events = {
        "publisher": "zmq",
        "topic": "kv-events",
        "endpoint": f"tcp://127.0.0.1:{event_port}",
        "enable_kv_cache_events": True,
    }
    return [
        "--model", "/model",
        "--served-model-name", SERVED_NAME,
        "--tensor-parallel-size", "4",
        "--tokenizer-mode", "deepseek_v41",
        "--max-model-len", "1048576",
        "--max-num-seqs", "192",
        "--max-num-batched-tokens", "16384",
        "--gpu-memory-utilization", "0.90",
        "--kv-cache-dtype", "fp8",
        "--enable-prefix-caching",
        "--attention-config", json.dumps({
            "backend": "FLASHINFER_MLA_SPARSE_DSV41",
            "indexer_kv_dtype": "mxfp4",
            "indexer_sparse_logits": True,
        }),
        "--engram-config", json.dumps({"cpu_offload": False}),
        "--mm-encoder-tp-mode", "data",
        "--enable-multimodal",
        "--dyn-reasoning-parser", "deepseek_v41",
        "--dyn-tool-call-parser", "deepseek_v41",
        "--speculative-config", json.dumps(SPECULATIVE_CONFIG),
        "--kv-events-config", json.dumps(events),
        "--kv-transfer-config", json.dumps(kv),
    ]


def rdma_devices(hcas):
    devices = {item.joinpath("ibdev").read_text().strip(): item.name
               for item in Path("/sys/class/infiniband_verbs").glob("uverbs*")}
    bindings = ["/dev/infiniband/rdma_cm"]
    for hca in hcas:
        port = Path(f"/sys/class/infiniband/{hca}/ports/1")
        if "ACTIVE" not in (port / "state").read_text():
            raise RuntimeError(f"RDMA 端口未激活: {hca}")
        bindings.append(f"/dev/infiniband/{devices[hca]}")
    for path in bindings:
        if not Path(path).is_char_device():
            raise RuntimeError(f"RDMA 字符设备不存在: {path}")
    return bindings


def prepare(root, manifest_path, engine_image, engine_id, frontend_image, frontend_id, pool_gib,
            cache_source, model_dir, node_address, worker_hcas):
    model_config_path = model_dir / "config.json"
    model_config = json.loads(model_config_path.read_text())
    text_config = model_config["text_config"]
    if text_config["max_position_embeddings"] != 1048576:
        raise RuntimeError("模型原生上下文与任务合同不一致")
    if (text_config["dspark_block_size"] != SPECULATIVE_CONFIG["num_speculative_tokens"]
            or text_config["num_nextn_predict_layers"] < 1):
        raise RuntimeError("模型内置 DSpark 配置与部署合同不一致")

    manifest_content = manifest_path.read_bytes()
    manifest_digest = sha256(manifest_content).hexdigest()
    files = {entry["path"]: entry for entry in json.loads(manifest_content)["files"]}
    if len(files) != 55:
        raise RuntimeError("模型清单必须列出准备阶段校验的 55 个文件")
    if files["config.json"]["sha256"] != sha256(model_config_path.read_bytes()).hexdigest():
        raise RuntimeError("模型配置与下载清单 SHA-256 不一致")

    run_id = datetime.now().astimezone().strftime("%Y%m%d%H%M%S") + "-" + uuid4().hex[:12]
    project = f"dsv41-1214-{run_id}"
    directory = root / "runs" / run_id
    directory.mkdir(parents=True, exist_ok=False)

    config_key = json.dumps(native_worker_args("shared-prefix", 51001, 20080), separators=(",", ":"))
    cache_identity = f"{manifest_digest}|{engine_id}|rdma|{config_key}"
    cache_prefix = "dsv41-1214-" + sha256(cache_identity.encode()).hexdigest()
    shutil.copyfile(Path(__file__).with_name("container_app.py"), directory / "container_app.py")
    strict_context = directory / "vllm-capacity.py"
    strict_context_sha256 = write_strict_context(strict_context, engine_image)

    log = {"driver": "local", "options": {"max-size": "100m", "max-file": "5"}}
    labels = {"kseo.deployment": run_id, "kseo.task": "dsv41_1214_b300_v1"}
    network_env = {
        "ETCD_ENDPOINTS": "http://127.0.0.1:22379",
        "NATS_SERVER": "nats://127.0.0.1:24222",
        "DYN_NAMESPACE": project,
        "DYN_REQUEST_PLANE": "tcp",
        "DYN_TCP_MAX_MESSAGE_SIZE": "167772160",
        "DYN_MM_MAX_DATA_URL_MB": "48",
        "DYN_EVENT_PLANE": "nats",
        "DYN_TCP_HOST": "127.0.0.1",
    }
    engine_env = {
        "NVIDIA_VISIBLE_DEVICES": "none",
        "NVIDIA_DRIVER_CAPABILITIES": "compute,utility",
        "PYTHONHASHSEED": "0",
        "PYTHONUNBUFFERED": "1",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "MOONCAKE_STORE_BACKEND": "cpp",
    }

    def native(image, command):
        return {
            "image": image,
            "pull_policy": "never",
            "runtime": "nvidia",
            "network_mode": "host",
            "user": f"{os.getuid()}:{os.getgid()}",
            "init": True,
            "entrypoint": command,
            "environment": engine_env.copy(),
            "labels": labels,
            "logging": log,
            "stop_grace_period": "120s",
        }

    def helper(image, args, config_dir, health):
        service = native(image, args)
        service.update({
            "volumes": [
                f"{directory / 'container_app.py'}:/assets/container_app.py:ro",
                f"{config_dir}:/run",
            ],
            "ulimits": {"memlock": {"soft": -1, "hard": -1}},
            "cap_add": ["IPC_LOCK"],
            "healthcheck": {
                "test": ["CMD", "python3", "/assets/container_app.py", *health],
                "interval": "5s", "timeout": "6s", "retries": 240,
            },
        })
        return service

    etcd = {
        "image": "bitnamilegacy/etcd:3.6.1",
        "pull_policy": "never", "labels": labels, "logging": log,
        "environment": {
            "ALLOW_NONE_AUTHENTICATION": "yes",
            "ETCD_NAME": "etcd",
            "ETCD_ADVERTISE_CLIENT_URLS": "http://127.0.0.1:22379",
            "ETCD_LISTEN_CLIENT_URLS": "http://0.0.0.0:2379",
        },
        "ports": ["127.0.0.1:22379:2379"],
        "healthcheck": {
            "test": ["CMD", "etcdctl", "--endpoints=http://127.0.0.1:2379", "endpoint", "health"],
            "interval": "3s", "timeout": "3s", "retries": 30,
        },
    }
    nats_config = directory / "nats.conf"
    nats_config.write_text("max_payload: 15728640\njetstream: {}\nhttp_port: 8222\n")
    nats = {
        "image": "nats:2.11.4", "pull_policy": "never", "labels": labels, "logging": log,
        "entrypoint": ["/nats-server", "-c", "/etc/nats/nats.conf"],
        "volumes": [f"{nats_config}:/etc/nats/nats.conf:ro"],
        "ports": ["127.0.0.1:24222:4222"],
    }

    pool_config = directory / "pool"
    pool_config.mkdir()
    (pool_config / "state").mkdir()
    freeze_json(pool_config / "provider.json", {
        "master": STORE_MASTER, "address": node_address, "bytes": pool_gib * GIB,
        "protocol": "rdma", "device_name": ",".join(worker_hcas),
    })
    master = helper(engine_image, [
        "mooncake_master", "--rpc_port=50051", "--rpc_address=127.0.0.1",
        "--metrics_host=127.0.0.1", "--metrics_port=19184", "--default_kv_lease_ttl=30000",
        "--eviction_high_watermark_ratio=0.95", "--eviction_ratio=0.1", "--logtostderr",
    ], pool_config, ["tcp-health", "50051"])
    provider = helper(engine_image, [
        "python3", "/assets/container_app.py", "provider", "--config", "/run/provider.json",
    ], pool_config, ["provider-health"])
    provider["depends_on"] = {"master": {"condition": "service_healthy"}}
    provider["devices"] = rdma_devices(worker_hcas)
    provider["cap_add"].append("SYS_NICE")
    provider["environment"].update({
        "MC_STORE_MEMCPY": "0", "MC_TE_METRIC": "1", "MOONCAKE_HOST_ID": node_address,
    })

    frontend = native(frontend_image, [
        "python3", "-m", "dynamo.frontend", "--http-host", "127.0.0.1",
        "--http-port", "19182", "--router-mode", "kv",
        "--enable-anthropic-api", "--dyn-chat-processor", "dynamo",
    ])
    frontend["environment"].update(network_env)
    frontend["environment"]["DYN_HTTP_BODY_LIMIT_MB"] = "144"
    frontend["cpuset"] = "0-15,128-143"
    frontend["volumes"] = [f"{model_dir}:/model:ro"]
    frontend_release = root / "deployment" / "active-frontend-release.json"
    frontend_core_sha256 = None
    if frontend_release.is_file():
        release = json.loads(frontend_release.read_text())
        core = (root / release["core"]).resolve()
        if not core.is_relative_to((root / "deployment" / "frontend-releases").resolve()):
            raise RuntimeError("Frontend 扩展路径超出当前任务的发布目录")
        if release["image_id"] != frontend_id:
            raise RuntimeError("Frontend 镜像 ID 与已发布的 Thinking 映射不匹配")
        frontend_core_sha256 = sha256(core.read_bytes()).hexdigest()
        if frontend_core_sha256 != release["sha256"]:
            raise RuntimeError("Thinking 映射扩展 SHA-256 校验失败")
        frontend["volumes"].append(f"{core}:{release['container_path']}:ro")
    frontend["depends_on"] = {"etcd": {"condition": "service_healthy"}, "nats": {"condition": "service_started"}}

    services = {"etcd": etcd, "nats": nats, "master": master, "provider": provider, "frontend": frontend}
    instances = {}
    for name, gpu_ids, numa_node, system_port, lookup_port, event_port in (
        ("worker-a", [0, 1, 2, 3], 0, 19181, 51001, 20080),
        ("worker-b", [4, 5, 6, 7], 1, 19183, 51002, 20081),
    ):
        worker_dir = directory / name
        worker_dir.mkdir()
        if cache_source is not None and (cache_source / name / "cache").is_dir():
            shutil.copytree(cache_source / name / "cache", worker_dir / "cache", symlinks=True)
        hca = worker_hcas[numa_node]
        mooncake_config = worker_dir / "mooncake.json"
        freeze_json(mooncake_config, {
            "mode": "standalone-store",
            "metadata_server": "P2PHANDSHAKE",
            "master_server_address": STORE_MASTER,
            "global_segment_size": 0,
            "local_buffer_size": 2 * GIB,
            "protocol": "rdma",
            "device_name": hca,
            "enable_offload": False,
        })
        arguments = native_worker_args(cache_prefix, lookup_port, event_port)
        service = native(engine_image, ["python3", "-m", "dynamo.vllm", *arguments])
        gpu_names = [str(gpu) for gpu in gpu_ids]
        service["deploy"] = {"resources": {"reservations": {"devices": [
            {"driver": "nvidia", "device_ids": gpu_names, "capabilities": ["gpu"]},
        ]}}}
        cpu_list = Path(f"/sys/devices/system/node/node{numa_node}/cpulist").read_text().strip()
        service.update({
            "cpuset": cpu_list,
            "shm_size": "64g",
            "cap_add": ["IPC_LOCK", "SYS_NICE"],
            "ulimits": {"memlock": {"soft": -1, "hard": -1}},
            "devices": rdma_devices((hca,)),
            "volumes": [f"{model_dir}:/model:ro", f"{worker_dir}:/run/kseo",
                        f"{strict_context}:{VLLM_CAPACITY_MODULE}:ro"],
            "depends_on": {"provider": {"condition": "service_healthy"}, **deepcopy(frontend["depends_on"])},
        })
        service["environment"].update(network_env, **{
            "NVIDIA_VISIBLE_DEVICES": ",".join(gpu_names),
            "DYN_SYSTEM_PORT": str(system_port),
            "DYN_SYSTEM_HOST": "127.0.0.1",
            "MOONCAKE_CONFIG_PATH": "/run/kseo/mooncake.json",
            "MOONCAKE_HOST_ID": node_address,
            "MC_STORE_MEMCPY": "0",
            "MC_TE_METRIC": "1",
            "VLLM_HOST_IP": node_address,
            "VLLM_ENGINE_READY_TIMEOUT_S": "7200",
            "XDG_CACHE_HOME": "/run/kseo/cache",
        })
        services[name] = service
        instances[name] = {
            "gpu_ids": gpu_ids, "numa_node": numa_node, "cpuset": cpu_list,
            "system_port": system_port, "worker_args": arguments, "mooncake_rdma_device": hca,
        }

    for service in services.values():
        service["restart"] = "no"

    compose = directory / "compose.json"
    freeze_json(compose, {"name": project, "services": services})
    freeze_json(directory / "manifest.json", {
        "id": run_id, "kseo_revision": KSEO_REVISION, "project": project,
        "prepared_at": datetime.now().astimezone().isoformat(),
        "model": SERVED_NAME, "model_directory": str(model_dir),
        "model_manifest_sha256": manifest_digest,
        "engine_image": engine_image, "engine_image_id": engine_id,
        "frontend_image": frontend_image, "frontend_image_id": frontend_id,
        "frontend_core_sha256": frontend_core_sha256,
        "shared_pool_gib": pool_gib, "cache_prefix": cache_prefix,
        "frontend_candidate_port": 19182, "frontend_container_port": 19182,
        "frontend_http_body_limit_mb": 144, "native_request_plane_max_message_bytes": 167772160,
        "native_image_data_url_limit_mb": 48, "strict_context_module_sha256": strict_context_sha256,
        "shared_pool_transport": "rdma", "shared_pool_hcas": list(worker_hcas),
        "cache_seed_source": str(cache_source) if cache_source else None,
        "speculative": SPECULATIVE_CONFIG, "draft_source": "embedded model weights",
        "instances": instances, "compose_sha256": sha256(compose.read_bytes()).hexdigest(),
    })
    return directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--model-manifest", type=Path, required=True)
    parser.add_argument("--engine-image", default=BASE_IMAGE)
    parser.add_argument("--engine-id", required=True)
    parser.add_argument("--frontend-image", default=BASE_IMAGE)
    parser.add_argument("--frontend-id", required=True)
    parser.add_argument("--pool-gib", type=int, default=2048)
    parser.add_argument("--cache-source", type=Path)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--rdma-host", type=IPv4Address, required=True)
    parser.add_argument("--rdma-hcas", nargs=2, metavar=("A", "B"), required=True)
    args = parser.parse_args()
    if len(set(args.rdma_hcas)) != 2 or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", hca) for hca in args.rdma_hcas):
        parser.error("为两个 NUMA 域分别提供有效的 RDMA HCA 名称")
    for image_id in [args.engine_id, args.frontend_id]:
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
            parser.error("须提供已由 Docker 核验的完整镜像 ID")
    if not 1 <= args.pool_gib <= 2048:
        parser.error("独立 Mooncake 池容量须介于 1 和 2048 GiB")
    print(prepare(args.root, args.model_manifest, args.engine_image, args.engine_id,
                  args.frontend_image, args.frontend_id, args.pool_gib, args.cache_source,
                  args.model_dir.resolve(), str(args.rdma_host), args.rdma_hcas))


if __name__ == "__main__":
    main()
