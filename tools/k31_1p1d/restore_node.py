#!/usr/bin/env python3
"""Recover the retired production role without touching retained production members."""
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

from runtime import ADDR, EXPERIMENT, JOB, PREFIX, PROD as PRODUCTION, RETIRE, ROOT, START

ROLES = {ADDR[node]: (node, role) for node, role in RETIRE.items()}
IN_PROGRESS = ("active", "activating", "deactivating")


def command(*args, timeout=45):
    return subprocess.check_output(args, timeout=timeout, text=True).strip()


def container(name):
    result = subprocess.run(["docker", "container", "inspect", name], text=True,
                            capture_output=True, timeout=20)
    if result.returncode:
        if "No such" in result.stderr:
            return None
        raise RuntimeError(result.stderr.strip())
    return json.loads(result.stdout)[0]


def local_role():
    config = json.loads(command("ip", "-j", "-4", "addr", "show"))
    addresses = {addr["local"] for link in config for addr in link["addr_info"]}
    matches = addresses & ROLES.keys()
    if len(matches) != 1:
        raise RuntimeError("This machine is not assigned an experimental GPU role")
    return ROLES[matches.pop()]


def lock_restore(lock, deadline):
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise RuntimeError("An earlier recovery invocation still owns the node lock")
            time.sleep(2)


def wait_original_stop(node, deadline):
    unit = f"{PREFIX}-drain-node{node}.service"
    while True:
        pending = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=15)
        if pending.stdout.strip() not in IN_PROGRESS:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError("The original role still has a stop in progress")
        time.sleep(2)


def configure_store_requester(production, receipt):
    source = Path(receipt["mooncake_config"])
    attached = [Path(item["Source"]) for item in production["Mounts"]
                if item["Destination"] == "/mooncake-roce.json"]
    if attached != [source]:
        raise RuntimeError("Mooncake configuration mount changed after preflight")
    original = (ROOT / "original-mooncake-roce.json").read_bytes()
    if hashlib.sha256(original).hexdigest() != receipt["mooncake_original_sha256"]:
        raise RuntimeError("Mooncake configuration backup failed validation")
    variant = json.loads(original)
    variant.update(mode="standalone-store", global_segment_size=0)
    payload = (json.dumps(variant, indent=2) + "\n").encode()
    current = source.read_bytes()
    if current == payload:
        return
    if current != original:
        raise RuntimeError("The production Mooncake configuration changed independently")
    stat = source.stat()
    tmp = source.with_name(f".{source.name}.requester-{os.getpid()}")
    with tmp.open("xb") as stream:
        stream.write(payload)
        os.fchmod(stream.fileno(), stat.st_mode & 0o777)
        os.fchown(stream.fileno(), stat.st_uid, stat.st_gid)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, source)


def run():
    node, role = local_role()
    arm = ROOT / "rollback-arm.json"
    if not arm.is_file():
        print("No task rollback is armed on this machine.", flush=True)
        return
    receipt = json.loads(arm.read_text())
    if datetime.now(START.tzinfo) < START or receipt["node"] != node or receipt["role"] != role:
        raise RuntimeError("Invalid rollback identity or time")
    (ROOT / "restore-requested").touch(exist_ok=True)
    with (ROOT / "restore.lock").open("a") as lock:
        prerequisite_deadline = time.monotonic() + 125
        lock_restore(lock, prerequisite_deadline)
        wait_original_stop(node, prerequisite_deadline)
        production_name = f"{PRODUCTION}-node{node}-{role}"
        production = container(production_name)
        if (not production or production["Id"] != receipt["production_id"]
                or production["Image"] != receipt["production_image"] or production["HostConfig"]["AutoRemove"]):
            raise RuntimeError("The production recovery container identity changed")
        if node == 2:
            active = subprocess.run(["systemctl", "is-active", f"{JOB}.service"],
                                    timeout=15, text=True, capture_output=True)
            if active.stdout.strip() in IN_PROGRESS:
                command("systemctl", "stop", f"{JOB}.service", timeout=50)
        lab_name = f"{EXPERIMENT}-node{node}-{role}"
        lab = container(lab_name)
        if lab and lab["Config"]["Labels"].get("com.kseo.deployment") != EXPERIMENT:
            raise RuntimeError("Unexpected container owns the experiment role name")
        if lab and lab["State"]["Running"]:
            print(f"Stopping the owned experiment worker {lab_name}", flush=True)
            command("docker", "stop", "--time", "60", lab["Id"], timeout=85)
        if not production["State"]["Running"]:
            for _ in range(12):
                if not command("nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader"):
                    break
                time.sleep(5)
            else:
                raise RuntimeError("Another GPU process is active after stopping the experiment")
            configure_store_requester(production, receipt)
            command("docker", "start", production["Id"], timeout=45)
        latest = container(production_name)
        if not latest or latest["Id"] != receipt["production_id"] or not latest["State"]["Running"]:
            raise RuntimeError("The original production container did not remain running after recovery")
        print(json.dumps(dict(at=datetime.now(START.tzinfo).isoformat(), node=node, role=role,
                              production_container_id=latest["Id"], state=latest["State"]["Status"],
                              waiting_for_model_readiness=True)), flush=True)


if __name__ == "__main__":
    run()
