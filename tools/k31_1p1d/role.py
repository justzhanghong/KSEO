#!/usr/bin/env python3
"""Preflight or start a role from the frozen, private experiment plan."""
import argparse
from datetime import datetime
import fcntl
import hashlib
import json
from pathlib import Path
import socket
import subprocess

from runtime import ADDR, CUTOFF as STOP, EXPERIMENT as NAMESPACE, ROOT, SITE, START

WORKERS = ("prefill", "decode")


def stdout(*cmd):
    return subprocess.check_output(cmd, timeout=30, text=True).strip()


def host_has_address(ip):
    links = json.loads(stdout("ip", "-j", "-4", "addr", "show"))
    return any(info.get("local") == ip for link in links for info in link["addr_info"])


def check_port(address, port):
    with socket.socket() as listener:
        listener.bind((address, port))


def check_mounts(role):
    for token in role["argv"]:
        if token.startswith("type=bind,src="):
            source = Path(token.split("src=", 1)[1].split(",", 1)[0])
            if not source.exists() and str(source) not in role["files"]:
                raise RuntimeError(f"Required read-only mount missing: {source}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "start"))
    parser.add_argument("role", choices=("etcd", "nats", "mooncake", "frontend", *WORKERS))
    args = parser.parse_args()
    plan = json.loads((ROOT / "deploy-plan.json").read_text())
    spec = plan[args.role]
    address = ADDR[spec["node"]]
    if not host_has_address(address) or not spec["name"].startswith(NAMESPACE + "-"):
        raise RuntimeError("Experiment role is running on an unexpected host")
    checks = {
        "etcd": [(address, 27379), ("127.0.0.1", 27380)], "nats": [(address, 27422)],
        "mooncake": [(address, 27511), ("127.0.0.1", 27513)], "frontend": [("127.0.0.1", 27680)],
        "prefill": [(address, 27681), (address, 27202)], "decode": [(address, 27682), (address, 27202)],
    }
    for endpoint in checks[args.role]:
        check_port(*endpoint)
    check_mounts(spec)
    if args.role == "frontend":
        digest = hashlib.sha256((ROOT / "assets/_core.abi3.so").read_bytes()).hexdigest()
        if digest != SITE["frontend_patch_sha256"]:
            raise RuntimeError("Validated Dynamo frontend patch is not present")
    image_id = stdout("docker", "image", "inspect", "--format", "{{.Id}}", spec["image"])
    if args.role in WORKERS:
        gpu_ids = stdout("nvidia-smi", "--query-gpu=uuid", "--format=csv,noheader").splitlines()
        if len(set(gpu_ids)) != 8:
            raise RuntimeError("The experimental role requires 8 distinct GPUs")
        for rail in ("mlx5_bond_" + str(i) for i in range(7)):
            port = Path("/sys/class/infiniband") / rail / "ports/1"
            if "ACTIVE" not in (port / "state").read_text() or "RoCE v2" not in (port / "gid_attrs/types/3").read_text():
                raise RuntimeError(f"Expected RoCE v2 GID 3 on {rail}")
    print(json.dumps(dict(role=args.role, address=address, image=image_id, preflight=True)), flush=True)
    if args.action == "preflight":
        return
    with (ROOT / "restore.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        start_role(args.role, spec)


def start_role(role, spec):
    if not (START <= datetime.now(START.tzinfo) < STOP) or (ROOT / "restore-requested").exists():
        raise RuntimeError("Experiment lease is outside its authorized start window")
    receipt = json.loads((ROOT / "activation-authorized.json").read_text())
    if receipt["namespace"] != NAMESPACE or receipt["production_protection_ok"] is not True:
        raise RuntimeError("The production protection gate is missing")
    if role in WORKERS:
        running = stdout("nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader")
        if running:
            raise RuntimeError("The GPUs are not yet free")
    for name, body in spec["files"].items():
        asset = Path(name).resolve()
        if not asset.is_relative_to(ROOT):
            raise RuntimeError("Generated asset escaped the task lease")
        asset.parent.mkdir(parents=True, exist_ok=True)
        if asset.exists():
            if asset.read_text() != body:
                raise RuntimeError(f"Existing generated asset differs from plan: {asset}")
        else:
            with asset.open("x") as output:
                output.write(body)
            asset.chmod(0o444)
    subprocess.run(spec["argv"], check=True, timeout=40)


if __name__ == "__main__":
    main()
