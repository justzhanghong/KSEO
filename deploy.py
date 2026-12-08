#!/usr/bin/env python3
"""Plan, preflight, and start one role of the Kimi-K3.1-Pro 2P2D deployment."""

import argparse
import fcntl
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network
import json
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
from urllib.request import ProxyHandler, build_opener


ROOT = Path(__file__).resolve().parent
INFRA_ROLES = ("etcd", "nats", "mooncake", "frontend", "admission")
WORKER_ROLES = ("prefill", "decode")
ROLES = INFRA_ROLES + WORKER_ROLES
PRIVATE_NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
PORT_NAMES = {*ROLES, "etcd_peer", "nixl", "mooncake_metrics"}
PRODUCTION_PORTS = {18080, 19080, 19180, 19181, 19182, 2379, 4222, 8222, 9003, 50051, 53101}
HTTP = build_opener(ProxyHandler({}))


def read_json(path):
    return json.loads(path.read_text())


def argument(argv, name):
    if argv.count(name) != 1:
        raise ValueError(f"Expected one {name} argument")
    return argv[argv.index(name) + 1]


def validate_config(config):
    hosts = config["nodes"]
    all_nodes = [node for role in WORKER_ROLES for node in config["roles"][role]["nodes"]]
    if (len(hosts) != 4 or len(set(hosts.values())) != 4 or len(set(all_nodes)) != 4
            or set(all_nodes) != hosts.keys() or any(len(config["roles"][r]["nodes"]) != 2 for r in WORKER_ROLES)):
        raise ValueError("Assign exactly two Prefill and two Decode workers on four distinct hosts")
    if any(not any(IPv4Address(ip) in network for network in PRIVATE_NETWORKS) for ip in hosts.values()):
        raise ValueError("Use private IPv4 addresses for the four hosts")
    ports = config["ports"]
    if (set(ports) != PORT_NAMES or len(set(ports.values())) != len(ports)
            or any(type(port) is not int or not 1024 <= port <= 65535 for port in ports.values())
            or PRODUCTION_PORTS.intersection(ports.values())):
        raise ValueError("Assign distinct 2P2D ports outside the production service ports")
    image = config["images"]["vllm"]
    if not image.endswith("@" + config["image_digest"]) or not re.fullmatch(r"sha256:[0-9a-f]{64}", config["image_digest"]):
        raise ValueError("The vLLM image must use the frozen digest")
    for role in ("etcd", "nats", "admission"):
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", config["images"][role]["id"]):
            raise ValueError(f"Missing frozen image ID for {role}")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", config["image_id"]):
        raise ValueError("Missing frozen vLLM image ID")
    if config.get("stream_guard_mode", "off") not in ("off", "observe", "abort"):
        raise ValueError("Set stream_guard_mode to off, observe, or abort")
    ingress = config["ingress"]
    suffixes = ingress["metrics_suffixes"]
    if (ingress["node"] not in hosts or ingress["port"] != 18080 or set(suffixes) != set(hosts)
            or len(set(suffixes.values())) != len(hosts)
            or any(not re.fullmatch(r"[a-zA-Z0-9_-]+", value) for value in suffixes.values())):
        raise ValueError("Configure ingress on port 18080 and a distinct metrics suffix per worker")
    rails = config["network"]["rails"]
    if not rails or len(set(rails)) != len(rails) or any(not re.fullmatch(r"[A-Za-z0-9_]+:[1-9]\d*", rail) for rail in rails):
        raise ValueError("Set the common RoCE rails as RDMA_DEVICE:PORT")
    if type(config["network"]["gid_index"]) is not int or config["network"]["gid_index"] < 0:
        raise ValueError("Set a valid RoCE v2 GID index")
    store = config["mooncake_store"]
    if store["protocol"] != "rdma" or store["mode"] != "embedded" or store["enable_offload"]:
        raise ValueError("Expected an embedded Mooncake RDMA CPU pool")
    for field in ("global_segment_size", "local_buffer_size"):
        if not re.fullmatch(r"[1-9]\d*GB", store[field]):
            raise ValueError(f"Set a positive per-rank {field} in GB")
    for role in WORKER_ROLES:
        argv = config["roles"][role]["args"]
        spec = json.loads(argument(argv, "--speculative-config"))
        transfer = json.loads(argument(argv, "--kv-transfer-config"))
        connectors = transfer["kv_connector_extra_config"]["connectors"]
        if (transfer["kv_connector"] != "MultiConnector"
                or [connector["kv_connector"] for connector in connectors] != ["NixlConnector", "MooncakeStoreConnector"]
                or connectors[0]["kv_connector_extra_config"]["backends"] != ["UCX"]
                or any(connector["kv_role"] != "kv_both" for connector in connectors)):
            raise ValueError(f"{role} needs NIXL/UCX for handoff and MooncakeStoreConnector for shared cache")
        if (spec["method"] != "dspark" or spec["rejection_sample_method"] != "standard"
                or any(key.startswith("synthetic_") for key in spec) or "--language-model-only" in argv):
            raise ValueError("The candidate requires standard DSpark verification and multimodal input")
        if (argument(argv, "--tensor-parallel-size") != "8"
                or argument(argv, "--decode-context-parallel-size") != "8"):
            raise ValueError("The candidate uses TP8/DCP8 per worker")
    for key, path in config["paths"].items():
        if not Path(path).is_absolute() or "," in path or "\n" in path:
            raise ValueError(f"Expected an absolute path without mount delimiters for {key}")


def bind(source, dest):
    return ["--mount", f"type=bind,src={source},dst={dest},readonly"]


def command_plan(config, node, role, deployment_id):
    hosts, ports, paths = (config[key] for key in ("nodes", "ports", "paths"))
    infra_node = config["roles"]["prefill"]["nodes"][0]
    infra, host = hosts[infra_node], hosts[node]
    valid_nodes = config["roles"][role]["nodes"] if role in WORKER_ROLES else [infra_node]
    if node not in valid_nodes:
        raise ValueError(f"{role} is assigned to {', '.join(valid_nodes)}")
    namespace = f"kseo-k31-2p2d-{deployment_id}"
    name = f"{namespace}-{node}-{role}"
    directory = Path(paths["run_root"]) / deployment_id / node / role
    assets = {}
    image = config["images"]["vllm"]
    docker = ["docker", "run", "-d", "--pull=never", "--network=host", "--name", name,
              "--label", f"com.kseo.deployment={namespace}", "--label", f"com.kseo.2p2d.role={role}",
              "--restart", "on-failure:5" if role in WORKER_ROLES else "unless-stopped"]
    if role == "etcd":
        image = config["images"]["etcd"]["id"]
        client, peer = f"http://{infra}:{ports['etcd']}", f"http://127.0.0.1:{ports['etcd_peer']}"
        command = ["--entrypoint", "/opt/bitnami/etcd/bin/etcd", image, "--name", "dynamo",
                   "--listen-client-urls", client, "--advertise-client-urls", client,
                   "--listen-peer-urls", peer, "--initial-advertise-peer-urls", peer,
                   "--initial-cluster", f"dynamo={peer}", "--data-dir", "/tmp/dynamo-etcd"]
    elif role == "nats":
        image = config["images"]["nats"]["id"]
        path = directory / "nats.conf"
        assets[path] = f"host: {infra}\nport: {ports['nats']}\nmax_payload: 33554432\n"
        docker += bind(path, "/nats.conf")
        command = ["--entrypoint", "nats-server", image, "-c", "/nats.conf"]
    elif role == "mooncake":
        command = ["--entrypoint", "mooncake_master", image, f"--rpc_address={infra}",
                   f"--rpc_port={ports['mooncake']}", "--metrics_host=127.0.0.1",
                   f"--metrics_port={ports['mooncake_metrics']}",
                   *config["mooncake_master_args"]]
    elif role == "admission":
        image = config["images"]["admission"]["id"]
        docker += bind(ROOT / "admission", "/admission")
        docker += ["--env", "NVIDIA_VISIBLE_DEVICES=void", "--user", "dynamo"]
        command = ["--entrypoint", "python3", image, "-uB", "/admission/serve.py",
                   "--host", infra, "--port", str(ports["admission"]),
                   "--upstream", f"http://127.0.0.1:{ports['frontend']}",
                   "--stream-guard-mode", config.get("stream_guard_mode", "off")]
    else:
        docker += bind(paths["dynamo_runtime"], "/opt/rsi-dynamo") + bind(paths["model"], "/model")
        common = {
            "PYTHONPATH": "/opt/rsi-dynamo", "DYN_DISCOVERY_BACKEND": "etcd", "DYN_REQUEST_PLANE": "tcp",
            "DYN_TCP_RPC_HOST": host, "ETCD_ENDPOINTS": f"http://{infra}:{ports['etcd']}",
            "NATS_SERVER": f"nats://{infra}:{ports['nats']}", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
        }
        if role == "frontend":
            frontend = config["frontend"]
            docker += bind(paths["frontend_core"], "/opt/rsi-dynamo/dynamo/_core.abi3.so")
            environment = {**frontend["environment"], **common, "NVIDIA_VISIBLE_DEVICES": "void"}
            command = ["--entrypoint", "python3", image, "-m", "dynamo.frontend", "--namespace", namespace,
                       "--http-host", "127.0.0.1", "--http-port", str(ports["frontend"]), *frontend["args"]]
        else:
            rails = config["network"]["rails"]
            store = {**config["mooncake_store"], "master_server_address": f"{infra}:{ports['mooncake']}",
                     "device_name": ",".join(name.split(":")[0] for name in rails)}
            path = directory / "mooncake-roce.json"
            assets[path] = json.dumps(store, indent=2) + "\n"
            docker += bind(path, "/mooncake-roce.json") + bind(paths["draft"], "/draft")
            docker += ["--gpus", "all", "--ipc=host", "--cap-add=IPC_LOCK", "--cap-add=SYS_NICE",
                       "--ulimit", "memlock=-1:-1", "--device", "/dev/infiniband", "--security-opt", "label=disable"]
            spec = config["roles"][role]
            environment = {
                **spec["environment"], **common, "DYN_SYSTEM_HOST": host, "DYN_SYSTEM_PORT": str(ports[role]),
                "MOONCAKE_CONFIG_PATH": "/mooncake-roce.json", "UCX_NET_DEVICES": ",".join(rails),
                "UCX_IB_GID_INDEX": str(config["network"]["gid_index"]),
                "VLLM_NIXL_SIDE_CHANNEL_HOST": host, "VLLM_NIXL_SIDE_CHANNEL_PORT": str(ports["nixl"]),
            }
            command = ["--entrypoint", "python3", image, "-m", "dynamo.vllm", "--model", "/model",
                       "--namespace", namespace, "--disaggregation-mode", role, *spec["args"]]
        for key, value in environment.items():
            docker += ["--env", f"{key}={value}"]
    return name, image, [*docker, *command], assets


def stdout(*args):
    return subprocess.check_output(args, text=True, timeout=15).strip()


def check_sha256(path, expected):
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(2**20), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch for {path}")


def preflight(config, node, role, image):
    host = config["nodes"][node]
    addresses = json.loads(stdout("ip", "-j", "-4", "address", "show"))
    if not any(info["local"] == host for nic in addresses for info in nic["addr_info"]):
        raise ValueError(f"{host} is not an address on this host")
    ports = config["ports"]
    local_ports = {ports[role]}
    extra_port = {"etcd": "etcd_peer", "mooncake": "mooncake_metrics", "prefill": "nixl", "decode": "nixl"}.get(role)
    if extra_port:
        local_ports.add(ports[extra_port])
    listening = {int(line.split()[3].rsplit(":", 1)[1]) for line in stdout("ss", "-Hltn").splitlines()}
    if local_ports.intersection(listening):
        raise ValueError(f"Required ports are already listening: {sorted(local_ports.intersection(listening))}")
    expected_image = config["images"][role]["id"] if role in ("etcd", "nats", "admission") else config["image_id"]
    if stdout("docker", "image", "inspect", "--format", "{{.Id}}", image) != expected_image:
        raise ValueError(f"Local image identity differs for {role}")
    paths = {key: Path(value) for key, value in config["paths"].items()}
    if role in (*WORKER_ROLES, "frontend"):
        runtime = paths["dynamo_runtime"]
        for item in ("dynamo", "ai_dynamo-1.8.0.dist-info", "ai_dynamo_runtime-1.8.0.dist-info"):
            if not (runtime / item).is_dir():
                raise ValueError(f"Incomplete frozen Dynamo runtime at {runtime}")
        check_sha256(runtime / "dynamo/_core.abi3.so", config["runtime_sha256"]["base_core"])
        if role == "frontend":
            check_sha256(paths["frontend_core"], config["runtime_sha256"]["frontend_core"])
        model = read_json(paths["model"] / "config.json")
        if model.get("text_config", {}).get("max_position_embeddings") != 1048576:
            raise ValueError("The local Kimi model config does not match the expected 1,048,576-token context")
    if role in WORKER_ROLES:
        read_json(paths["draft"] / "config.json")
        for directory in (paths["model"], paths["draft"]):
            index = directory / "model.safetensors.index.json"
            if index.is_file():
                missing = [name for name in set(read_json(index)["weight_map"].values()) if not (directory / name).is_file()]
                if missing:
                    raise ValueError(f"Missing model shards in {directory}: {len(missing)}")
            elif not any(directory.glob("*.safetensors")):
                raise ValueError(f"No safetensors weights in {directory}")
        gpus = stdout("nvidia-smi", "--query-gpu=uuid", "--format=csv,noheader").splitlines()
        if len(set(gpus)) != 8 or stdout("nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits"):
            raise ValueError("The worker requires eight GPUs with no running GPU compute processes")
        if not Path("/dev/infiniband").is_dir():
            raise ValueError("Missing /dev/infiniband")
        for rail in config["network"]["rails"]:
            device, port = rail.split(":")
            root = Path("/sys/class/infiniband") / device / "ports" / port
            index = str(config["network"]["gid_index"])
            if ("ACTIVE" not in (root / "state").read_text() or (root / "link_layer").read_text().strip() != "Ethernet"
                    or (root / "gid_attrs/types" / index).read_text().strip() != "RoCE v2"
                    or not int((root / "gids" / index).read_text().strip().replace(":", ""), 16)):
                raise ValueError(f"RoCE v2 was not verified on {rail} GID {index}")
        store = config["mooncake_store"]
        reserved = 8 * sum(int(store[key].removesuffix("GB")) for key in ("global_segment_size", "local_buffer_size"))
        kb = next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemAvailable:"))
        if kb < reserved * 2**20:
            raise ValueError(f"Available host RAM is below the Mooncake contribution and buffers of {reserved} GiB")


def check(config):
    ports = config["ports"]
    infra = config["nodes"][config["roles"]["prefill"]["nodes"][0]]
    master_metrics = f"http://127.0.0.1:{ports['mooncake_metrics']}/metrics"
    probes = {f"http://127.0.0.1:{ports['frontend']}/v1/models": b"moonshotai/Kimi-K3.1-Pro",
              f"http://127.0.0.1:{ports['frontend']}/metrics": b"dynamo_frontend_inflight_requests",
              f"http://{infra}:{ports['admission']}/v1/models": b"moonshotai/Kimi-K3.1-Pro",
              master_metrics: b"master_total_capacity_bytes",
              f"http://{infra}:{ports['etcd']}/health": b"true"}
    for role in WORKER_ROLES:
        for node in config["roles"][role]["nodes"]:
            base = f"http://{config['nodes'][node]}:{ports[role]}"
            probes[base + "/health"] = b""
            probes[base + "/metrics"] = b"vllm:num_requests_running"
    with socket.create_connection((infra, ports["nats"]), timeout=5):
        pass
    for url, marker in probes.items():
        with HTTP.open(url, timeout=8) as reply:
            body = reply.read(2**20)
            if reply.status != 200 or marker not in body:
                raise RuntimeError(f"Readiness check failed: {url}")
        if url == master_metrics:
            capacity = re.search(rb"^master_total_capacity_bytes\s+([^\s]+)", body, re.M)
            workers = sum(len(config["roles"][role]["nodes"]) for role in WORKER_ROLES)
            segment_gib = int(config["mooncake_store"]["global_segment_size"].removesuffix("GB"))
            expected = workers * 8 * segment_gib * 2**30
            if not capacity or float(capacity[1]) < expected:
                raise RuntimeError(f"Mooncake has not registered the expected {expected / 2**40:.3f} TiB")
        print(f"OK {url}")


def render_nginx(config):
    ingress, ports = config["ingress"], config["ports"]
    control = config["nodes"][config["roles"]["prefill"]["nodes"][0]]
    lines = ["# Include this server block in the approved Nginx http context.", "server {",
             f"    listen {ingress['port']};", "    client_max_body_size 0;"]
    for role in WORKER_ROLES:
        for node in config["roles"][role]["nodes"]:
            suffix = ingress["metrics_suffixes"][node]
            host = config["nodes"][node]
            lines.extend((f"    location = /metrics/{suffix} {{",
                          "        proxy_connect_timeout 2s;", "        proxy_read_timeout 5s;",
                          f"        proxy_pass http://{host}:{ports[role]}/metrics;", "    }"))
    lines.extend(("    location / {", "        proxy_http_version 1.1;",
                  '        proxy_set_header Connection "";', "        proxy_request_buffering off;",
                  "        proxy_buffering off;", "        proxy_connect_timeout 10s;",
                  "        proxy_read_timeout 3600s;", "        proxy_send_timeout 300s;",
                  "        proxy_next_upstream off;", f"        proxy_pass http://{control}:{ports['admission']};", "    }", "}"))
    return "\n".join(lines) + "\n"


def start(config, node, role, deployment_id, image, command, assets):
    directory = Path(config["paths"]["run_root"]) / deployment_id / node / role
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "launch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        preflight(config, node, role, image)
        for path, value in assets.items():
            if path.exists():
                if path.read_text() != value:
                    raise ValueError(f"Configuration changed for {path}; use a new deployment ID")
            else:
                with path.open("x") as stream:
                    stream.write(value)
        subprocess.run(command, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "preflight", "start", "check", "render-nginx"))
    parser.add_argument("role", nargs="?", choices=ROLES)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--node")
    parser.add_argument("--deployment-id", help="Use the same unique ID on all four hosts")
    args = parser.parse_args()
    try:
        config = read_json(args.config)
        validate_config(config)
        if args.action == "check":
            check(config)
            return 0
        if args.action == "render-nginx":
            print(render_nginx(config), end="")
            return 0
        if args.node not in config["nodes"] or args.role is None:
            parser.error("Select a configured --node and its role")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,29}", args.deployment_id or ""):
            parser.error("Set a shared --deployment-id of 3 to 30 lowercase letters, digits or hyphens")
        name, image, command, assets = command_plan(config, args.node, args.role, args.deployment_id)
        if args.action == "plan":
            print(json.dumps({"container": name, "command": shlex.join(command),
                              "generated_files": {str(path): value for path, value in assets.items()}}, indent=2))
            return 0
        if args.action == "preflight":
            preflight(config, args.node, args.role, image)
            print(f"OK {args.node} {args.role} {image}")
            return 0
        start(config, args.node, args.role, args.deployment_id, image, command, assets)
        return 0
    except (OSError, ValueError, KeyError, TypeError, IndexError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
