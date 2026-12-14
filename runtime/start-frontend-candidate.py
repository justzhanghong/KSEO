"""Plan or launch a CPU-only Frontend and admission pair beside the active one."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path


CORE_MOUNT = "/opt/rsi-dynamo/dynamo/_core.abi3.so"


def option(args, flag):
    if args.count(flag) != 1 or args.index(flag) == len(args) - 1:
        raise ValueError(f"Expected one {flag} in the active container")
    return args.index(flag) + 1


def port(value):
    parsed = int(value)
    if not 1024 <= parsed <= 65535:
        raise ValueError("Use a TCP port between 1024 and 65535")
    return str(parsed)


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def inspect(name):
    return json.loads(docker("inspect", "--type", "container", name))[0]


def plan(active, name, options, core=None):
    config, host = active["Config"], active["HostConfig"]
    if (not active["State"]["Running"] or host["NetworkMode"] != "host" or host.get("DeviceRequests")
            or host.get("Devices") or host.get("Privileged")):
        raise ValueError("Expected a running CPU-only host-network container")
    args = active["Args"].copy()
    for flag, value in options.items():
        args[option(args, flag)] = value
    restart = host["RestartPolicy"]
    policy = restart["Name"] or "no"
    if policy == "on-failure" and restart.get("MaximumRetryCount"):
        policy = f"{policy}:{restart['MaximumRetryCount']}"
    argv = ["docker", "run", "-d", "--pull=never", "--name", name, "--network", "host",
            "--restart", policy, "--entrypoint", active["Path"]]
    if config["User"]:
        argv += ["--user", config["User"]]
    if config.get("WorkingDir"):
        argv += ["--workdir", config["WorkingDir"]]
    for flag, key in (("--cap-drop", "CapDrop"), ("--cap-add", "CapAdd"), ("--security-opt", "SecurityOpt")):
        for constraint in host.get(key) or ():
            argv += [flag, constraint]
    if host["ReadonlyRootfs"]:
        argv.append("--read-only")
    if host.get("Init"):
        argv.append("--init")
    for mount in active["Mounts"]:
        if core and mount["Destination"] == CORE_MOUNT:
            continue
        if mount["Type"] != "bind" or mount["RW"]:
            raise ValueError("Review the source container's writable or non-bind mounts before cloning")
        argv += ["--mount", f"type=bind,src={mount['Source']},dst={mount['Destination']},readonly"]
    if core:
        argv += ["--mount", f"type=bind,src={core},dst={CORE_MOUNT},readonly"]
    variables = dict(item.split("=", 1) for item in config.get("Env") or () if not item.startswith("HOSTNAME="))
    variables["NVIDIA_VISIBLE_DEVICES"] = "void"
    for key in variables:
        argv += ["--env", key]
    return argv + [active["Image"], *args], {**os.environ, **variables}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("active-frontend", "active-admission", "candidate-frontend", "candidate-admission",
                 "frontend-port", "admission-port", "sha256"):
        cli.add_argument(f"--{name}", required=True)
    cli.add_argument("--core", required=True, type=Path)
    cli.add_argument("--apply", action="store_true", help="Launch both private candidates without changing ingress")
    args = cli.parse_args()
    names = (args.active_frontend, args.active_admission, args.candidate_frontend, args.candidate_admission)
    if len(set(names)) != 4 or any(not re.fullmatch(r"[\w][\w.-]+", name, re.ASCII) for name in names):
        raise ValueError("Use distinct Docker container names")
    binary = args.core.resolve(strict=True)
    digest = hashlib.sha256()
    with binary.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    if digest.hexdigest() != args.sha256:
        raise ValueError("The candidate binary differs from the verified checksum")
    frontend, admission = inspect(args.active_frontend), inspect(args.active_admission)
    front_args = frontend["Args"]
    current_port = front_args[option(front_args, "--http-port")]
    if front_args[option(front_args, "--http-host")] != "127.0.0.1":
        raise ValueError("Expected the active Frontend on loopback")
    admission_args = admission["Args"]
    current_admission_port = admission_args[option(admission_args, "--port")]
    if admission_args[option(admission_args, "--upstream")] != f"http://127.0.0.1:{current_port}":
        raise ValueError("The active admission is not pointed at the active Frontend")
    if "--messages-upstream" in admission_args:
        raise ValueError("A separate Messages upstream needs a separately reviewed candidate plan")
    frontend_port, admission_port = port(args.frontend_port), port(args.admission_port)
    if len({current_port, current_admission_port, frontend_port, admission_port}) != 4:
        raise ValueError("The two candidate ports must be unused and distinct from the active ports")
    for candidate in (frontend_port, admission_port):
        if subprocess.check_output(["ss", "-Hlnt", f"sport = :{candidate}"], text=True).strip():
            raise ValueError(f"Port {candidate} is already listening")
    commands = [plan(frontend, args.candidate_frontend, {"--http-port": frontend_port}, binary),
                plan(admission, args.candidate_admission,
                     {"--port": admission_port, "--upstream": f"http://127.0.0.1:{frontend_port}"})]
    result = {"sha256": args.sha256, "frontend": args.candidate_frontend, "admission": args.candidate_admission,
              "frontend_port": int(frontend_port), "admission_port": int(admission_port), "applied": args.apply}
    if args.apply:
        result["containers"] = [subprocess.check_output(argv, env=env, text=True).strip() for argv, env in commands]
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
