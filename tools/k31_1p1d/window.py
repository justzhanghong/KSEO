#!/usr/bin/env python3
"""Kimi K3.1 的生产摘流、独立实验和 2P2D 回切。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
import fcntl
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time

from settings import CONTEXT, KEEP, NODES, RETIRE, make_context, site_config

HERE = Path(__file__).resolve().parent
HELPERS = ("settings.py", "runtime.py", "role.py", "restore_node.py", "production_discovery.py", "http_probe.py")


def report(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(path)


def read(path):
    return json.loads(path.read_text())


def transport(node, script, timeout):
    from runtime import SITE
    argv = SITE["nodes"][str(node)]["transport"]
    try:
        result = subprocess.run(argv, input=script, text=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"节点 {node:03d} 的操作超时，须先核对节点状态") from error
    return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}


@contextmanager
def exclusive(root):
    with (root / "controller.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("另一个本工具操作正在运行。可先使用 status 查看。") from error
        yield


def stage_preflight(trace):
    import lab
    from live_observe import command, production
    from nginx_routes import CONFIG, render
    from production_ops import container_identity, native_discovery, probe, stage, verify_gateway_peers, verify_pool
    from runtime import ADDR, MODEL, PYTHON, ROOT, RUN

    def stage_host(node):
        body = f"""
test "$(id -u)" -eq 0
ip -j -4 addr show | {PYTHON} -c 'import json,sys; a={{i["local"] for r in json.load(sys.stdin) for i in r["addr_info"]}}; assert sys.argv[1] in a' {ADDR[node]}
command -v docker >/dev/null
command -v systemd-run >/dev/null
{PYTHON} -c 'import sys; assert sys.version_info >= (3, 10)'
"""
        command(transport, node, body)
        stage(transport, node, ROOT / "context.json", (trace / "context.json").read_bytes())
        for file in HELPERS:
            stage(transport, node, ROOT / file, (HERE / file).read_bytes())

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(stage_host, NODES))
    lab.stage_plan(transport)
    checked = lab.check(transport)
    verified_pool = verify_pool(transport)
    discovery = native_discovery(transport, "observe")
    if set(discovery) != set(map(str, NODES)):
        raise RuntimeError("生产发现中缺少预期的两个 Prefill 或两个 Decode")
    for node in RETIRE:
        if container_identity(transport, node)["state"] != "running":
            raise RuntimeError(f"生产节点 {node:03d} 的原容器未运行")
    if MODEL not in probe(transport, 5, "prod-models"):
        raise RuntimeError("正式生产入口未列出预期模型")
    verify_gateway_peers(transport)
    before = production(transport, NODES)
    original = command(transport, 5, f"cat -- {CONFIG}")
    render(original, discovery["3"]["worker_id"], discovery["5"]["worker_id"], 25)
    output = {"id": RUN["id"], "read_only_service_checks": True,
              "production_pool": verified_pool, "production_metrics": before,
              "production_workers": sorted(discovery), "experiment_preflight": checked}
    report(trace / "preflight.json", output)
    return output


def invocation(site_path, action, workload=()):
    from runtime import RUN
    return [sys.executable, "-B", str(HERE / "window.py"), "--site", str(site_path),
            "--date", RUN["start"][:10], "--id", RUN["id"], action, *workload]


def arm_controller(site_path, when, action, workload=()):
    from runtime import PREFIX, calendar, now
    if when <= now():
        raise RuntimeError("定时触发点已过去，请使用本窗口内的显式操作")
    unit = f"{PREFIX}-{action}"
    subprocess.run([
        "systemd-run", f"--unit={unit}", f"--on-calendar={calendar(when)}",
        "--timer-property=AccuracySec=1s", "--property=Type=exec", "--property=TimeoutStartSec=0",
        *invocation(site_path, action, workload),
    ], check=True)
    subprocess.run(["systemctl", "is-active", "--quiet", unit + ".timer"], check=True)


def set_phase(base, trace, phase, **fields):
    from runtime import RUN, now
    data = {"id": RUN["id"], "phase": phase, "at": now().isoformat(), **fields}
    report(trace / "state.json", data)
    if phase != "restored":
        report(base / "active.json", data)
    else:
        (base / "active.json").unlink(missing_ok=True)
    with (trace / "events.jsonl").open("a") as stream:
        print(json.dumps(data, ensure_ascii=False), file=stream)
    print(json.dumps(data, ensure_ascii=False), flush=True)


def require_phase(base, *accepted):
    from runtime import RUN
    current = read(base / "active.json")
    if current["id"] != RUN["id"] or current["phase"] not in accepted:
        raise RuntimeError(f"活动任务不支持此操作 {current}")
    return current


def remove_timers():
    from live_observe import command
    from runtime import PREFIX, RESTORE_UNIT
    for node, unit in ((2, RESTORE_UNIT), (4, RESTORE_UNIT), (5, f"{PREFIX}-nginx-route-revert")):
        command(transport, node,
                f"if systemctl is-active --quiet {unit}.timer; then systemctl stop {unit}.timer; fi")
    timer = f"{PREFIX}-restore.timer"
    if subprocess.run(["systemctl", "is-active", "--quiet", timer]).returncode == 0:
        subprocess.run(["systemctl", "stop", timer], check=True)


def restore(base, trace):
    import lab
    from live_observe import production
    from production_ops import native_discovery, probe, real_traffic, restore_early, verify_pool
    from runtime import DEADLINE, MODEL, RUN, now
    if not (base / "active.json").exists():
        if (trace / "restoration.json").is_file():
            print((trace / "restoration.json").read_text())
            return
        raise RuntimeError("没有已启动的隔离任务")
    require_phase(base, "isolating", "isolated", "starting", "ready", "restoring")
    set_phase(base, trace, "restoring")
    until = max(now() + timedelta(minutes=30), DEADLINE)
    last_issue = None
    last_recovery = 0
    while now() < until:
        if time.monotonic() - last_recovery >= 120:
            report(trace / "recovery-command.json", restore_early(transport))
            last_recovery = time.monotonic()
        try:
            discovery = native_discovery(transport, "observe")
            if set(discovery) != set(map(str, NODES)):
                raise RuntimeError("等待原生产角色完成加载和注册")
            pool = verify_pool(transport)
            production(transport, NODES)
            if MODEL not in probe(transport, 5, "prod-models"):
                raise RuntimeError("正式入口未验证模型")
            prior, observed, count = real_traffic(transport, NODES, 120, require_decode_transfer=True)
            stream = probe(transport, 5, "live")
            lab.stop_controls(transport)
            receipt = {"at": now().isoformat(), "before_07": now() < DEADLINE,
                       "live_generate_counts": count, "production_pool": pool, "sse": stream,
                       "decode_nixl_bytes_delta": {str(n): observed[n]["nixl_bytes"]-prior[n]["nixl_bytes"]
                                                  for n in (4, 5)},
                       "experiment_released": True}
            report(trace / "restoration.json", receipt)
            remove_timers()
            set_phase(base, trace, "restored", before_07=receipt["before_07"])
            if not receipt["before_07"]:
                raise TimeoutError("已恢复并验收 2P2D，完成时间晚于 07:00")
            return
        except (OSError, RuntimeError, ValueError) as error:
            if not (base / "active.json").exists():
                raise
            last_issue = str(error)
            time.sleep(15)
    raise TimeoutError(f"尚未验收 2P2D，活动状态已保留，可重试 restore。最后状态 {last_issue}")


def isolate(base, trace, site_path):
    from production_ops import assert_window, isolate as drain
    from runtime import RESTORE
    assert_window()
    if (base / "active.json").exists():
        raise RuntimeError("已有活动任务，请先查询 status 并恢复上一轮")
    if (trace / "state.json").exists():
        raise RuntimeError("该运行 ID 已使用，请为新一轮分配独立 ID")
    stage_preflight(trace)
    assert_window()
    arm_controller(site_path, RESTORE, "restore")
    set_phase(base, trace, "isolating")
    try:
        proof = drain(transport, trace)
        report(trace / "drain-proof.json", proof)
        set_phase(base, trace, "isolated")
    except (Exception, KeyboardInterrupt):
        restore(base, trace)
        raise


def start_lab(base, trace):
    import lab
    from production_ops import container_identity, native_discovery, verify_pool
    require_phase(base, "isolated")
    try:
        if set(native_discovery(transport, "observe")) != set(map(str, KEEP)) or any(
            container_identity(transport, node)["state"] != "exited" for node in RETIRE
        ):
            raise RuntimeError("生产单对拓扑已变化")
        verify_pool(transport)
        plan = lab.stage_plan(transport)
        preflight = lab.check(transport)
        set_phase(base, trace, "starting")
        ready = lab.deploy(transport, trace, read(trace / "drain-proof.json"), plan, preflight)
        set_phase(base, trace, "ready", endpoint=ready["endpoint"])
    except (Exception, KeyboardInterrupt):
        restore(base, trace)
        raise


def run_workload(trace, argv):
    from live_observe import command
    from production_ops import assert_window, startup_watch
    from runtime import CUTOFF, JOB, LAB, ROOT, now
    assert_window()
    watch = startup_watch(transport, trace / "prod-during-workload.jsonl")
    name = now().strftime("%Y%m%d-%H%M%S")
    output = ROOT / "results" / name
    if not argv:
        while now() < CUTOFF:
            watch()
            time.sleep(min(30, max(0, (CUTOFF - now()).total_seconds())))
        return
    duration = max(1, int((CUTOFF - now()).total_seconds()))
    launch = shlex.join(("systemd-run", f"--unit={JOB}", "--property=Type=exec",
                        f"--property=RuntimeMaxSec={duration}", "--property=TimeoutStopSec=30s",
                        f"--property=WorkingDirectory={output}", f"--setenv=KSEO_EXPERIMENT_URL={LAB}",
                        f"--setenv=KSEO_RESULTS_DIR={output}", "--remain-after-exit", "--",
                        "/bin/bash", "-c", 'exec "$@" >>"$KSEO_RESULTS_DIR/workload.log" 2>&1', "kseo-workload", *argv))
    report(trace / f"workload-{name}.json", {"command": argv, "remote_output": str(output),
                                             "stop_at": CUTOFF.isoformat()})
    unit = JOB + ".service"
    start = f"test ! -e {ROOT}/restore-requested\nmkdir -p -- {output}\n{launch}"
    command(transport, 2, start, 30)
    try:
        while now() < CUTOFF:
            watch()
            state = command(transport, 2,
                            f"systemctl show {unit} -p ActiveState -p SubState -p ExecMainStatus -p Result")
            fields = dict(line.split("=", 1) for line in state.splitlines())
            if fields.get("SubState") == "exited" and fields.get("Result") == "success" and fields.get("ExecMainStatus") == "0":
                return
            if fields.get("ActiveState") in ("failed", "inactive"):
                raise RuntimeError(f"实验任务未完成，见 {output}/workload.log，{fields}")
            time.sleep(min(30, max(0, (CUTOFF - now()).total_seconds())))
        raise TimeoutError("实验任务到达 06:25 停止时间")
    finally:
        command(transport, 2, f"systemctl stop {unit}", 45)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
        epilog="默认北京时间 22:00 开始摘除 P002 与 D004，次日 07:00 前恢复 2P2D。")
    parser.add_argument("--site", type=lambda value: Path(value).resolve(), default=HERE / "site.local.json",
                        help="现场配置 JSON")
    parser.add_argument("--date", help="隔离当晚日期 YYYY-MM-DD（北京时间）")
    parser.add_argument("--id", help="自定义本轮唯一运行 ID")
    parser.add_argument("action", choices=("plan", "check", "schedule", "run", "isolate", "start", "exec", "restore", "status"))
    parser.add_argument("workload", nargs=argparse.REMAINDER, help="run、schedule 或 exec 后接 -- 及 P002 的实验命令")
    args = parser.parse_args()
    work = args.workload[1:] if args.workload[:1] == ["--"] else args.workload
    if (work and args.action not in ("run", "schedule", "exec")) or (args.action == "exec" and not work):
        parser.error("仅 run、schedule 和 exec 支持实验命令，exec 必须提供命令")
    site = site_config(args.site)
    ctx = make_context(site, args.date, args.id, current=args.action not in ("plan", "check", "schedule"))
    if args.action == "plan":
        times = {key: value for key, value in ctx.items() if key != "site"}
        print(json.dumps({**times, "retire": ["P002", "D004"], "keep": ["P003", "D005"],
                          "lab_url": "http://127.0.0.1:27680"}, indent=2))
        return
    os.umask(0o077)
    base = Path(site["controller_state"])
    trace = base / ctx["id"]
    if args.action == "status":
        for item in (trace / "schedule.json", base / "active.json", trace / "state.json", trace / "restoration.json"):
            if item.is_file():
                print(item.read_text())
        return
    if args.action != "check":
        # Validate the controller before creating state in a production operation.
        addresses = json.loads(subprocess.check_output(("ip", "-j", "-4", "addr", "show"), text=True))
        if os.geteuid() != 0 or site["nodes"]["3"]["address"] not in {
            info["local"] for link in addresses for info in link["addr_info"]
        }:
            raise RuntimeError("请从 B300 003 以具备生产运维权限的账号执行生产操作")
    trace.mkdir(parents=True, exist_ok=True)
    with exclusive(base):
        lock_context = trace / "context.json"
        if lock_context.exists() and read(lock_context) != ctx:
            raise RuntimeError("运行配置有变化，请沿用原配置或使用新运行 ID")
        if not lock_context.exists():
            report(lock_context, ctx)
        os.environ[CONTEXT] = str(lock_context)
        if args.action == "check":
            stage_preflight(trace)
            print(f"预检通过，证据 {trace / 'preflight.json'}")
        elif args.action == "schedule":
            from runtime import PREFIX, START, now
            arm_controller(args.site, START, "run", ["--", *work] if work else [])
            report(trace / "schedule.json", {"scheduled_at": now().isoformat(),
                   "starts_at": START.isoformat(), "unit": f"{PREFIX}-run.timer"})
        elif args.action == "isolate":
            isolate(base, trace, args.site)
        elif args.action == "start":
            start_lab(base, trace)
        elif args.action == "restore":
            restore(base, trace)
        elif args.action == "exec":
            require_phase(base, "ready")
            try:
                run_workload(trace, work)
            except (Exception, KeyboardInterrupt):
                restore(base, trace)
                raise
        elif args.action == "run":
            isolate(base, trace, args.site)
            try:
                start_lab(base, trace)
                run_workload(trace, work)
            finally:
                if (base / "active.json").is_file():
                    restore(base, trace)


def stop(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, stop)
    try:
        main()
    except (OSError, RuntimeError, KeyError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        print(f"操作退出 {error or '用户中止'}", file=sys.stderr)
        sys.exit(1)
