#!/usr/bin/env python3
"""Render, start, and check the five-host Kimi RDMA deployment."""

import argparse
import fcntl
import hashlib
from ipaddress import IPv4Address, IPv6Address
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parent
NODES = ("001", "002", "003", "004", "005")
CONTROL = ("etcd", "nats", "master", "frontend")
REPLICA = ("provider", "worker")
MODEL = "moonshotai/Kimi-K3.1-Pro"
CORE_SHA = "208d7a561e59f878e3d51b6869227b5fca3c582bdb2b7653170e492dc9c376e5"
HTTP = build_opener(ProxyHandler({}))
TOKEN = re.compile(r"@([A-Z0-9_]+)@")


def json_read(path):
    return json.loads(path.read_text())


def json_text(value):
    return json.dumps(value, indent=2) + "\n"


def config_at(path):
    config = json_read(path)
    if set(config["nodes"]) != set(NODES) or config["anchor"] not in NODES:
        raise ValueError("Expected exactly five nodes and one anchor")
    if not re.fullmatch(r"[a-z][a-z0-9-]{2,38}", config["project"]):
        raise ValueError("Set a unique lowercase Compose project and Dynamo namespace")
    addresses = [IPv4Address(row["ip"]) for row in config["nodes"].values()]
    gids = [IPv6Address(row["gid"]) for row in config["nodes"].values()]
    if len(set(addresses)) != 5 or len(set(gids)) != 5 or any(not int(gid) for gid in gids):
        raise ValueError("Every node must have its own private address and RoCE GID")
    rdma = config["rdma"]
    if (not re.fullmatch(r"[a-zA-Z0-9_]+", rdma["device"])
            or not re.fullmatch(r"/dev/infiniband/uverbs\d+", rdma["uverbs"])
            or type(rdma["port"]) is not int or rdma["port"] < 1
            or type(rdma["gid_index"]) is not int or rdma["gid_index"] < 0):
        raise ValueError("Invalid RoCE device, port, GID index, or uverbs path")
    for value in (*config["models"].values(), *(x for x in (config["coding_core"],) if x)):
        if not Path(value).is_absolute() or any(ch in value for ch in (":", "$", "\n", "\r")):
            raise ValueError("Use absolute mount paths without Compose or volume delimiters")
    for row in config["nodes"].values():
        if not 0 < float(row["gpu_memory_utilization"]) < 1:
            raise ValueError("Invalid worker GPU memory utilization")
    return config


def install_file(path, content):
    if path.exists():
        if path.read_text() != content:
            raise ValueError(f"Configuration differs at {path}; render into a new deployment directory")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x") as stream:
            stream.write(content)


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(2**20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def render(config, node, run):
    local = config["nodes"][node]
    anchor = config["anchor"]
    rdma = config["rdma"]
    values = {
        "ASSETS": str(ROOT / "assets"), "CODING": str(ROOT / "coding"), "RUN": str(run),
        "PROJECT": config["project"], "NODE": node, "IP": local["ip"], "GID": local["gid"],
        "GPU_MEMORY": str(local["gpu_memory_utilization"]), "CONTROL": config["nodes"][anchor]["ip"],
        "MODEL": config["models"]["target"], "DRAFT": config["models"]["draft"], "DEVICE": rdma["device"],
        "CORE": config["coding_core"] or "", **{f"IP{n}": config["nodes"][n]["ip"] for n in NODES},
    }

    def profile(path):
        return TOKEN.sub(lambda match: values[match[1]], (ROOT / path).read_text())

    # Substitute mount paths after JSON decoding so spaces and quoting survive.
    def expand(value):
        if isinstance(value, str):
            return TOKEN.sub(lambda match: values[match[1]], value)
        if isinstance(value, list):
            return [expand(item) for item in value]
        if isinstance(value, dict):
            return {key: expand(item) for key, item in value.items()}
        return value

    compose = expand(json_read(ROOT / "profiles/compose.json"))
    if node != anchor:
        for role in CONTROL:
            del compose["services"][role]
    for role in REPLICA:
        service = compose["services"][role]
        service["devices"] = [rdma["uverbs"]]
        service["environment"].update(MC_GID_INDEX=str(rdma["gid_index"]), MC_IB_PORT=str(rdma["port"]))

    files = {"worker/mooncake.json": profile("profiles/worker-store.json"),
             "provider/provider.json": profile("profiles/provider.json")}
    if node == anchor:
        files["nats.conf"] = profile("profiles/nats.conf")
    if config["coding_core"] and node in {anchor, "005"}:
        extra = expand(json_read(ROOT / "coding/compose.json"))
        if node != anchor:
            del extra["messages"]
        for role, service in extra.items():
            service["labels"] = {"kseo.fleet": config["project"], "kseo.node": node}
            compose["services"][role] = service
        nginx = "nginx-anchor.conf" if node == anchor else "nginx-peer.conf"
        files["nginx/nginx.conf"] = profile(f"coding/{nginx}")

    for destination, content in files.items():
        install_file(run / destination, content)
    install_file(run / "compose.json", json_text(compose))
    return compose


def command(*args, timeout=30):
    return subprocess.check_output(args, text=True, timeout=timeout).strip()


def validate_host(config, node, roles, compose):
    local = config["nodes"][node]
    addrs = json.loads(command("ip", "-j", "-4", "addr", "show"))
    if not any(row["local"] == local["ip"] for interface in addrs for row in interface["addr_info"]):
        raise ValueError(f"Node {node} does not own the configured address")
    for image in sorted({compose["services"][role]["image"] for role in roles}):
        if command("docker", "image", "inspect", "--format", "{{.Id}}", image) != image:
            raise ValueError(f"Required local image identity differs from {image}")
    for name in ("target", "draft"):
        model = Path(config["models"][name])
        if not (model / "config.json").is_file():
            raise ValueError(f"{name} model config is missing under {model}")
    if "provider" in roles:
        rdma = config["rdma"]
        port = Path("/sys/class/infiniband") / rdma["device"] / "ports" / str(rdma["port"])
        slot = str(rdma["gid_index"])
        if (not Path(rdma["uverbs"]).exists() or "ACTIVE" not in (port / "state").read_text()
                or (port / "link_layer").read_text().strip() != "Ethernet"
                or (port / "gid_attrs/types" / slot).read_text().strip() != "RoCE v2"
                or IPv6Address((port / "gids" / slot).read_text().strip()) != IPv6Address(local["gid"])):
            raise ValueError(f"RoCE v2 device and GID do not match node {node}")
        if len(set(command("nvidia-smi", "--query-gpu=uuid", "--format=csv,noheader").splitlines())) != 8:
            raise ValueError("Each replica requires exactly eight visible GPUs")
    if "messages" in roles:
        if file_sha256(Path(config["coding_core"])) != CORE_SHA:
            raise ValueError("The optional Coding frontend core does not match the frozen artifact")


def docker_compose(run, *args, timeout=90):
    return command("docker", "compose", "-f", str(run / "compose.json"), *args, timeout=timeout)


def container(run, project, role):
    receipt = subprocess.run(["docker", "container", "inspect", f"{project}-{role}-1"],
                             text=True, capture_output=True, timeout=15)
    if receipt.returncode:
        if "No such container" in receipt.stderr or "No such object" in receipt.stderr:
            return None
        raise RuntimeError(receipt.stderr.strip())
    row, = json.loads(receipt.stdout)
    labels = row["Config"]["Labels"]
    if (labels.get("com.docker.compose.project.config_files") != str(run / "compose.json")
            or labels.get("com.docker.compose.service") != role):
        raise RuntimeError(f"{role} belongs to a different deployment of {project}")
    return row


def response(url, body=None):
    payload = None if body is None else json.dumps(body).encode()
    request = Request(url, data=payload, headers={"Content-Type": "application/json"})
    with HTTP.open(request, timeout=12) as result:
        return result.read()


def wait_until(check, seconds, label):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except OSError:
            pass
        time.sleep(3)
    raise TimeoutError(f"{label} readiness timeout")


def start(config, node, run, kind):
    compose = render(config, node, run)
    if kind == "control":
        if node != config["anchor"]:
            raise ValueError("Control services belong to the anchor")
        roles = CONTROL
    elif kind == "replica":
        roles = REPLICA
    else:
        roles = tuple(role for role in ("messages", "admission") if role in compose["services"])
        if not roles:
            raise ValueError("Coding is not enabled for this node")

    validate_host(config, node, roles, compose)
    docker_compose(run, "config", "--quiet")
    project = config["project"]
    old = {role: container(run, project, role) for role in roles}
    ip = config["nodes"][config["anchor"]]["ip"]
    service_ports = {"etcd": (2379, 2380), "nats": (4222, 8222), "master": (50051, 9003),
                     "frontend": (19180, 53111, 53112), "provider": (),
                     "worker": (19181, 20080, 51001, 53101, 53102),
                     "messages": (19182, 53171, 53172), "admission": (19085,)}
    new_ports = {port for role in roles if not old[role] or not old[role]["State"]["Running"]
                 for port in service_ports[role]}
    listening = {int(line.split()[3].rsplit(":", 1)[1]) for line in command("ss", "-H", "-ltn").splitlines()}
    if listening & new_ports:
        raise RuntimeError(f"Ports are occupied: {sorted(listening & new_ports)}")

    def up(role):
        docker_compose(run, "up", "-d", "--no-deps", "--no-recreate", "--pull", "never", role)

    def healthy(role, limit):
        def ready():
            state = container(run, project, role)["State"]
            if not state["Running"] and state["Status"] == "exited":
                raise RuntimeError(f"{role} exited with status {state['ExitCode']}; inspect its logs")
            return state.get("Health", {}).get("Status") == "healthy"
        wait_until(ready, limit, role)

    if kind == "control":
        etcd = run / "etcd"
        if not etcd.exists():
            etcd.mkdir()
            os.chown(etcd, 1001, 0)
        (run / "nats").mkdir(exist_ok=True)
        up("etcd")
        wait_until(lambda: json.loads(response(f"http://{ip}:2379/health")).get("health") in (True, "true"),
                   90, "etcd")
        up("nats")
        wait_until(lambda: response("http://127.0.0.1:8222/healthz"), 90, "NATS")
        up("master")
        healthy("master", 120)
        up("frontend")
        healthy("frontend", 180)
    elif kind == "replica":
        if not old["worker"] or not old["worker"]["State"]["Running"]:
            if command("nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits"):
                raise RuntimeError("GPU compute is already active on this node")
        if not old["provider"] or not old["provider"]["State"]["Running"]:
            available = next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
                             if line.startswith("MemAvailable:"))
            if available < (2 << 30):
                raise RuntimeError("Available RAM is below the 2 TiB provider contribution")
        with socket.create_connection((ip, 50051), timeout=5):
            pass
        up("provider")
        healthy("provider", 600)
        up("worker")
        healthy("worker", 3900)
    else:
        if "messages" in roles:
            state = run / "messages"
            if not state.exists():
                state.mkdir()
                os.chown(state, 1000, 0)
            up("messages")
            wait_until(lambda: MODEL.encode() in response(f"http://{ip}:19182/v1/models"), 180, "Coding frontend")
        up("admission")
        wait_until(lambda: MODEL.encode() in response("http://127.0.0.1:19085/v1/models"), 90, "HTTP admission")


def verify(config):
    anchor = config["nodes"][config["anchor"]]["ip"]
    base = f"http://{anchor}:19180"
    if MODEL not in {row["id"] for row in json.loads(response(base + "/v1/models"))["data"]}:
        raise ValueError("Native model registration is missing")
    metrics = response(base + "/metrics").decode()
    workers = {re.search(r'router_worker_id="(\d+)"', line)[1]
               for line in metrics.splitlines() if line.startswith("dynamo_component_router_worker_registered{")
               and 'router_worker_id="' in line and float(line.rsplit(None, 1)[-1]) == 1}
    if len(workers) != 5:
        raise ValueError(f"Dynamo routes to {len(workers)} workers")
    ips = {row["ip"] for row in config["nodes"].values()}
    for ip in sorted(ips):
        response(f"http://{ip}:19181/health")
        if b"vllm:num_requests_running" not in response(f"http://{ip}:19181/metrics"):
            raise ValueError(f"Missing worker metrics at {ip}")
    segments = json.loads(response("http://127.0.0.1:9003/get_segments_detail"))["segments"]
    owners = {row["te_endpoint"].rsplit(":", 1)[0] for row in segments}
    if (len(segments) != 5 or owners != ips
            or any(row["size_bytes"] != 2**41 or row["status"] not in {"OK", "MOUNTED"} for row in segments)):
        raise ValueError("Expected five mounted 2 TiB Mooncake segments on the configured hosts")
    print(json.dumps({"registered_workers": len(workers), "mounted_segments": len(segments), "capacity_tib": 10}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("render", "start-control", "start-replica", "start-coding", "status", "verify"))
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--node", choices=NODES)
    parser.add_argument("--run-dir", type=Path)
    args = parser.parse_args()
    try:
        config = config_at(args.config)
        if args.action == "verify":
            verify(config)
            return 0
        if args.node is None or args.run_dir is None:
            parser.error("--node and --run-dir are required for local deployment operations")
        run = args.run_dir.resolve()
        if any(ch in str(run) for ch in (":", "$", "\n", "\r")):
            raise ValueError("Use a deployment path without Compose or volume delimiters")
        if args.action == "status":
            print(docker_compose(run, "ps", "--all"))
        else:
            run.mkdir(parents=True, exist_ok=True)
            with (run / ".deployment.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if args.action == "render":
                    render(config, args.node, run)
                    print(run / "compose.json")
                else:
                    start(config, args.node, run, args.action.removeprefix("start-"))
    except (ValueError, KeyError, TypeError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
