#!/usr/bin/env python3
"""生成昼夜副本与CPU池联动的离线目标计划；不连接机器或执行部署。"""
from __future__ import annotations

import argparse
from datetime import datetime, time, timezone
import hashlib
import json
from pathlib import Path
import re
import uuid
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
START_ORDER = ["acquire_exclusive_node_allocation", "start_local_provider_and_verify_shared_master_registration",
               "load_warm_and_register_vllm", "verify_frontend_inference_before_ready"]
STOP_ORDER = ["withdraw_native_worker_from_new_routing", "drain_inflight_model_requests_and_stop_vllm",
              "unmount_local_provider_segments_and_drain_remote_kv_io", "close_local_provider_and_release_memory",
              "verify_owned_processes_gpu_memory_pinned_memory_ports_and_segments_released",
              "handoff_node_only_after_release_evidence"]


def validate(policy: dict) -> None:
    if not isinstance(policy, dict) or policy.get("schema") != "coupled_daynight_policy_v1":
        raise ValueError("不支持的联动策略")
    ZoneInfo(policy["timezone"])
    nodes = policy["nodes"]
    if (not isinstance(nodes, list) or not nodes or
            any(not isinstance(n, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", n) for n in nodes) or
            len(set(nodes)) != len(nodes) or
            policy["anchor"] not in nodes):
        raise ValueError("需要唯一逻辑节点和有效常驻节点")
    if (type(policy["day_replicas"]) is not int or policy["day_replicas"] != len(nodes) or
            type(policy["night_replicas"]) is not int or policy["night_replicas"] != 1):
        raise ValueError("日间必须使用全部节点，夜间固定保留一个完整副本")
    if type(policy.get("total_budget_nodes")) is not int or policy["total_budget_nodes"] < len(nodes):
        raise ValueError("总预算必须覆盖当前可用节点；预算不等于可分配节点")
    if any(type(policy[key]) is not int or policy[key] < 1 for key in
           ["gpus_per_replica", "pool_gib_per_node", "api_port"]):
        raise ValueError("GPU、池容量和端口必须为正整数")
    if policy["api_port"] != 19180:
        raise ValueError("固定原生Frontend入口19180")
    if not time.fromisoformat(policy["day_start"]) < time.fromisoformat(policy["night_start"]):
        raise ValueError("日间开始时间必须早于夜间开始时间")
    required = {"replica_policy": "fixed_schedule", "provider_lifecycle": "coupled_to_local_vllm",
                "retired_cache_policy": "invalidate_and_recompute",
                "resource_handoff": "after_verified_gpu_cpu_and_storage_release",
                "actuator": "not_configured",
                "native_planner_actuation": "disabled_until_coupled_lifecycle_validated",
                "node_binding_status": "logical_names_not_bound_to_hosts"}
    if any(policy.get(key) != value for key, value in required.items()):
        raise ValueError("离线计划不能冒充已绑定机器或已验证的执行器，也不能保留退役节点的池")
    for key in ["prewarm_lead_seconds", "drain_lead_seconds"]:
        value = policy[key]
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError("提前量须为非负秒数或未实测的null")


def decide(policy: dict, at: datetime) -> dict:
    validate(policy)
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("时间必须带明确UTC偏移，不能依赖执行主机时区")
    local = at.astimezone(ZoneInfo(policy["timezone"]))
    day = time.fromisoformat(policy["day_start"]) <= local.time() < time.fromisoformat(policy["night_start"])
    active = list(policy["nodes"]) if day else [policy["anchor"]]
    count = len(active)
    return {"schema": "coupled_daynight_plan_v1", "local_time": local.isoformat(),
            "timezone": policy["timezone"], "phase": "day" if day else "night",
            "total_budget_nodes": policy["total_budget_nodes"], "available_node_count": len(policy["nodes"]),
            "api_port": policy["api_port"], "desired_replicas": count,
            "desired_gpu_count": count * policy["gpus_per_replica"],
            "nominal_pool_gib": count * policy["pool_gib_per_node"],
            "nominal_capacity_is_measured": False,
            "desired_active_nodes": active, "nodes_to_release": [n for n in policy["nodes"] if n not in active],
            "desired_node_units": [{"node": node, "vllm": "running" if node in active else "stopped",
                                    "provider": "running" if node in active else "stopped",
                                    "global_control": "running" if node == policy["anchor"] else "absent"}
                                   for node in policy["nodes"]],
            "native_planner_budget_reference_only": {"mode": "agg", "min_endpoint": count,
                "min_gpu_budget": count * policy["gpus_per_replica"],
                "max_gpu_budget": count * policy["gpus_per_replica"], "applied": False},
            "start_order": list(START_ORDER), "stop_order": list(STOP_ORDER),
            "cached_data_on_retired_nodes": policy["retired_cache_policy"],
            "prewarm_lead_seconds": policy["prewarm_lead_seconds"],
            "drain_lead_seconds": policy["drain_lead_seconds"],
            "schedule_interpretation": "desired_state_switch_not_instant_ready_or_resource_handoff",
            "execution_status": "plan_only_not_executed", "handoff_status": "not_verified",
            "production_acceptance": "not_tested"}


def prepare(policy_path: Path, task_root: Path, at: datetime) -> Path:
    policy_bytes = policy_path.read_bytes()
    policy = json.loads(policy_bytes)
    plan = decide(policy, at)
    identifier = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex
    root = task_root.resolve()
    if root == HERE or HERE in root.parents:
        raise ValueError("任务目录不能位于示例源码内")
    run = root / "daynight-plans" / identifier
    run.mkdir(parents=True, exist_ok=False)
    (run / "policy.json").write_bytes(policy_bytes)
    (run / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    (run / "manifest.json").write_text(json.dumps({"policy_sha256": hashlib.sha256(policy_bytes).hexdigest(),
        "plan_sha256": hashlib.sha256((run / "plan.json").read_bytes()).hexdigest(),
        "source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "execution_status": "plan_only_not_executed", "model_requests_sent": 0,
        "deployments_started": 0}, indent=2) + "\n")
    return run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, default=HERE / "three-node-daynight.json")
    parser.add_argument("--at", help="带UTC偏移的ISO时间；默认当前时间")
    parser.add_argument("--task-root", type=Path, help="填写时写入独立离线准备包；否则仅打印计划")
    args = parser.parse_args(argv)
    try:
        at = datetime.fromisoformat(args.at.replace("Z", "+00:00")) if args.at else datetime.now(timezone.utc)
        if args.task_root:
            print(prepare(args.policy, args.task_root, at))
        else:
            print(json.dumps(decide(json.loads(args.policy.read_text()), at), ensure_ascii=False, indent=2))
    except (ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
