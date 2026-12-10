"""Configuration and the one-night window for the B300 Kimi experiment."""
from datetime import date, datetime, time, timedelta
import ipaddress
import json
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Asia/Shanghai")
NODES = (2, 3, 4, 5)
RETIRE = {2: "prefill", 4: "decode"}
KEEP = (3, 5)
ROLES = {2: "prefill", 3: "prefill", 4: "decode", 5: "decode"}
CONTEXT = "KSEO_K31_WINDOW_CONTEXT"
SAFE_ID = re.compile(r"[a-z][a-z0-9-]{0,43}")
SAFE_PATH = re.compile(r"/[A-Za-z0-9_./-]+")


def absolute(value):
    if not isinstance(value, str) or not SAFE_PATH.fullmatch(value) or ".." in Path(value).parts:
        raise ValueError(f"需要安全的绝对路径，收到 {value!r}")
    return value


def site_config(path):
    site = json.loads(path.read_text())
    nodes = site["nodes"]
    if set(nodes) != {str(n) for n in NODES}:
        raise ValueError("现场配置必须提供 node 002、003、004 和 005")
    ips = {ipaddress.IPv4Address(node["address"]) for node in nodes.values()}
    if len(ips) != len(NODES) or any(ip.is_unspecified or ip.is_loopback for ip in ips):
        raise ValueError("机器地址应为四个不同的非回环 IPv4")
    for node in nodes.values():
        launch = node["transport"]
        if not isinstance(launch, list) or not launch or not all(isinstance(a, str) and a for a in launch):
            raise ValueError("transport 必须是从标准输入读取 shell 脚本的命令数组")
    for key in ("remote_root", "controller_state", "remote_python", "experiment_plan", "frontend_patch"):
        absolute(site[key])
    for key in ("runtime_dir", "model_dir", "draft_dir"):
        absolute(site["lab_assets"][key])
    prod = site["production"]
    absolute(prod["nginx_config"])
    if not SAFE_ID.fullmatch(prod["namespace"]):
        raise ValueError("production.namespace 无效")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.@-]*\.service", prod["nginx_service"]):
        raise ValueError("production.nginx_service 无效")
    if type(prod["minimum_segments_per_kept_node"]) is not int or prod["minimum_segments_per_kept_node"] < 1:
        raise ValueError("必须提供正数的留守节点最小 segment 数")
    if not re.fullmatch(r"[0-9a-f]{64}", site["frontend_patch_sha256"]):
        raise ValueError("frontend_patch_sha256 无效")
    return site


def make_context(site, night=None, run_id=None, *, now=None, current=False):
    now = now or datetime.now(ZONE)
    if night is None:
        night = now.date() - timedelta(days=bool(current and now.hour < 7))
    night = date.fromisoformat(night) if isinstance(night, str) else night
    start = datetime.combine(night, time(22), ZONE)
    deadline = datetime.combine(night + timedelta(days=1), time(7), ZONE)
    run_id = run_id or f"k31-1p1d-{night:%Y%m%d}"
    if not SAFE_ID.fullmatch(run_id):
        raise ValueError("运行 ID 由小写字母、数字和短横线组成，最长 44 字符")
    return {
        "id": run_id,
        "site": site,
        "start": start.isoformat(),
        "cutoff": (deadline - timedelta(minutes=35)).isoformat(),
        "fallback": (deadline - timedelta(minutes=32)).isoformat(),
        "restore": (deadline - timedelta(minutes=30)).isoformat(),
        "deadline": deadline.isoformat(),
    }


def load_plan(path, namespace, run_root, site):
    text = path.read_text()
    values = {key: site["lab_assets"][key] for key in ("runtime_dir", "model_dir", "draft_dir")}
    values.update(namespace=namespace, run_root=str(run_root),
                  p002_address=site["nodes"]["2"]["address"], d004_address=site["nodes"]["4"]["address"])
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    plan = json.loads(text)
    expected = {"etcd": 2, "nats": 2, "mooncake": 2, "frontend": 2, "prefill": 2, "decode": 4}
    if set(plan) != set(expected):
        raise ValueError("实验计划必须包含四个控制面容器和 P/D 两个 worker")
    for role, node in expected.items():
        spec = plan[role]
        name = f"{namespace}-node{node}-{role}"
        argv = spec["argv"]
        if spec["node"] != node or spec["name"] != name or argv[:2] != ["docker", "run"]:
            raise ValueError(f"{role} 的容器身份不匹配")
        if argv[argv.index("--name") + 1] != name or f"com.kseo.deployment={namespace}" not in argv:
            raise ValueError(f"{role} 缺少运行所有权标签")
        if "@sha256:" not in spec["image"] and not spec["image"].startswith("sha256:"):
            raise ValueError(f"{role} 的镜像必须固定到 digest 或 Image ID")
        if spec["image"] not in argv or "--rm" in argv:
            raise ValueError(f"{role} 未使用固定镜像或设置了自动删除")
        if any(not Path(absolute(filename)).is_relative_to(run_root) for filename in spec["files"]):
            raise ValueError(f"{role} 的生成文件超出运行目录")
        if role in ("prefill", "decode", "frontend"):
            env = dict(argv[i + 1].split("=", 1) for i, token in enumerate(argv[:-1]) if token == "--env")
            private = site["nodes"]["2"]["address"]
            if (argv[argv.index("--namespace") + 1] != namespace
                or env.get("ETCD_ENDPOINTS") != f"http://{private}:27379"
                or env.get("NATS_SERVER") != f"nats://{private}:27422"):
                raise ValueError(f"{role} 的 namespace、etcd 或 NATS 指向非预期控制面")
            if role == "frontend":
                if argv[argv.index("--http-host") + 1] != "127.0.0.1" or argv[argv.index("--http-port") + 1] != "27680":
                    raise ValueError("实验入口必须使用 127.0.0.1:27680")
            else:
                mooncake, = (data for path, data in spec["files"].items() if path.endswith("/mooncake-roce.json"))
                if json.loads(mooncake).get("master_server_address") != f"{private}:27511":
                    raise ValueError(f"{role} Mooncake 指向非实验池")
    return plan


def context():
    return json.loads(Path(os.environ[CONTEXT]).read_text())
