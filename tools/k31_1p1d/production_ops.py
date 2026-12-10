"""Safely observe, drain and restore the exact two selected production workers."""
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from hashlib import sha256
from pathlib import Path
import shlex
import time

from live_observe import append_log, command, production
from nginx_routes import CONFIG, SERVICE, LOCK, install as install_nginx, render, worker_generations
from runtime import ADDR, CFG, CUTOFF, FALLBACK, KEEP, MASTER, NODES as ALL, PREFIX, PROD, PYTHON, RESTORE, RESTORE_UNIT, RETIRE as HZ, ROOT, START, calendar, now

NGINX_DIR = ROOT / "ingress"
ROUTING_PERCENTAGES = (25, 60, 100)


def helper(filename, *args):
    return shlex.join(("env", f"KSEO_K31_WINDOW_CONTEXT={ROOT / 'context.json'}",
                       PYTHON, "-B", str(ROOT / filename), *args))


def probe(run, node, action, *args, timeout=160):
    return json.loads(command(run, node, helper("http_probe.py", action, *args), timeout))


def pool_details(run):
    raw = command(run, 3, "curl --noproxy '*' -fsS --max-time 7 http://127.0.0.1:29513/get_segments_detail")
    return json.loads(raw)["segments"]


def verify_pool(run):
    details = pool_details(run)
    allowed = {ADDR[node] for node in KEEP}
    healthy = Counter()
    for row in details:
        address = row["segment_name"].split(":", 1)[0]
        if address not in allowed or row["status"] != "OK" or row["protocol"].lower() != "rdma":
            raise RuntimeError(f"Mooncake 仍有未排空或非预期的 segment，地址 {address}，状态 {row['status']}")
        if row["allocator_capacity_bytes"] <= 0:
            raise RuntimeError("Mooncake segment 的可分配容量为零")
        healthy[address] += 1
    if any(healthy[addr] < CFG["minimum_segments_per_kept_node"] for addr in allowed):
        raise RuntimeError("留守 Mooncake 池容量尚未达到现场配置的最低要求")
    return dict(segments=dict(healthy), capacity_bytes=sum(row["allocator_capacity_bytes"] for row in details
                                                          if row["segment_name"].split(":", 1)[0] in allowed))


def original_name(node):
    return f"{PROD}-node{node}-{HZ[node]}"


def stage(run, node, file, payload):
    from base64 import b64encode
    from hashlib import sha256
    path = shlex.quote(str(file))
    digest = sha256(payload).hexdigest()
    text = b64encode(payload).decode()
    command(run, node, f"""
umask 077
install -d -m 700 {shlex.quote(str(file.parent))}
if test ! -f {path}; then
    base64 -d > {path}.temporary <<'KSEO_STAGE_EOF'
{text}
KSEO_STAGE_EOF
    printf '%s  %s\n' {digest} {path}.temporary | sha256sum -c - >/dev/null
    chmod 400 {path}.temporary
    ln {path}.temporary {path}
    rm -- {path}.temporary
fi
printf '%s  %s\n' {digest} {path} | sha256sum -c -
""")


def json_stage(run, node, file, payload):
    return stage(run, node, file, (json.dumps(payload, indent=2) + "\n").encode())


def native_discovery(run, action, nodes=()):
    args = [action]
    for node in nodes:
        args += ["--node", str(node)]
    return json.loads(command(run, 3, helper("production_discovery.py", *args), 30))


def container_identity(run, node):
    fields = ("{{.Id}} {{.Image}} {{.State.Status}} {{.State.StartedAt}} "
              "{{.HostConfig.AutoRemove}} {{index .Config.Labels \"com.kseo.deployment\"}}")
    items = command(run, node, shlex.join(("docker", "container", "inspect", "-f", fields,
                                         original_name(node)))).strip().split()
    if len(items) != 6 or items[4:] != ["false", PROD]:
        raise RuntimeError(f"The original worker identity is not restorable on node {node}")
    return dict(id=items[0], image=items[1], state=items[2], started_at=items[3])


def route_probes(run, pairs, explicitly_target, path):
    expected = {"prefill_worker_id": pairs["3"]["worker_id"], "decode_worker_id": pairs["5"]["worker_id"]}
    args = tuple(str(worker) for worker in expected.values()) if explicitly_target else ()
    checks = probe(run, 5, "routes", *args)
    for row in checks:
        observed = row["response_roles"]
        if (row["api"] == "/v1/chat/completions" and not observed) or (observed and observed != expected) or not row["usage"]:
            raise RuntimeError(f"{row['api']} 未证实预期 P/D 角色及 usage")
    path.write_text(json.dumps(checks, indent=2) + "\n")


def arm_restore(run, trace):
    timers = {}
    timer = RESTORE_UNIT + ".timer"
    bus_path = "/org/freedesktop/systemd1/unit/" + "".join(
        char if char.isalnum() else f"_{ord(char):02x}" for char in timer)
    for node, role in HZ.items():
        identity = container_identity(run, node)
        if identity["state"] != "running":
            raise RuntimeError(f"Node {node} is not at the four-worker production baseline")
        config_path = command(run, node, shlex.join((
            "docker", "inspect", "-f",
            '{{range .Mounts}}{{if eq .Destination "/mooncake-roce.json"}}{{.Source}}{{end}}{{end}}',
            identity["id"]))).strip()
        if not Path(config_path).is_absolute() or not config_path.endswith("/mooncake-roce.json"):
            raise RuntimeError(f"Unexpected Mooncake configuration mount on node {node}")
        original = command(run, node, f"cat -- {shlex.quote(config_path)}").encode()
        config = json.loads(original)
        store_layout = config.get("mode"), config.get("global_segment_size")
        if config.get("master_server_address") != MASTER or store_layout not in (
            ("embedded", "190GB"), ("standalone-store", 0)
        ):
            raise RuntimeError(f"Unexpected original Mooncake configuration on node {node}")
        stage(run, node, ROOT / "original-mooncake-roce.json", original)
        json_stage(run, node, ROOT / "rollback-arm.json", dict(node=node, role=role,
                   mooncake_config=config_path, mooncake_original_sha256=sha256(original).hexdigest(),
                   production_id=identity["id"], production_image=identity["image"],
                   production_started_at=identity["started_at"]))
        run_at = shlex.quote(calendar(FALLBACK))
        restore = helper("restore_node.py")
        output = command(run, node, f"""
if ! systemctl is-active --quiet {RESTORE_UNIT}.timer; then
    systemd-run --unit={RESTORE_UNIT} --on-calendar={run_at} --timer-property=AccuracySec=1s \
        --property=TimeoutStartSec=6min {restore}
fi
systemctl is-active --quiet {RESTORE_UNIT}.timer
busctl get-property org.freedesktop.systemd1 {bus_path} org.freedesktop.systemd1.Timer NextElapseUSecRealtime
date +%s.%N
""").strip()
        sampled_controller_at = time.time()
        scheduled_us, sampled_node_at = output.splitlines()[-2:]
        armed_epoch = int(scheduled_us.removeprefix("t ")) / 1_000_000
        seconds_remaining = armed_epoch - float(sampled_node_at)
        controller_upper_bound = sampled_controller_at + seconds_remaining
        if (armed_epoch != FALLBACK.timestamp() or seconds_remaining <= 0
                or controller_upper_bound > RESTORE.timestamp()):
            raise RuntimeError(f"Node {node} did not arm a rollback deadline before the controller cutoff")
        timers[str(node)] = {"node": node, "role": role, "timer_epoch": armed_epoch,
                             "node_clock_at_verification": float(sampled_node_at),
                             "controller_latest_estimated_trigger_epoch": controller_upper_bound}
    (trace / "rollback-timers.json").write_text(json.dumps(
        {"calendar": calendar(FALLBACK), "nodes": timers}, indent=2) + "\n")


def verify_gateway_peers(run):
    peers = command(run, 3, """
ss -Htn state established '( sport = :29688 )' | awk '{print $NF}' |
    sed 's/:[0-9]*$//' | sort -u
""").splitlines()
    if set(peers) - {ADDR[5], "127.0.0.1"}:
        raise RuntimeError(f"Unknown direct production admission clients: {peers}")


def production_errors_increased(before, after):
    return (after["front"]["internal"] > before["front"]["internal"] or
            any(after[n]["nixl_failures"] > before[n]["nixl_failures"] for n in KEEP))


def ttft_window(before, current):
    left, right = before["front"]["ttft_buckets"], current["front"]["ttft_buckets"]
    samples = right.get("+Inf", 0) - left.get("+Inf", 0)
    if samples <= 0 or left.keys() != right.keys():
        return {"samples": 0, "p90_seconds": None}
    previous_limit, previous_count = 0, 0
    for limit in sorted(right, key=float):
        count = right[limit] - left[limit]
        if count < previous_count:
            return {"samples": samples, "p90_seconds": None}
        if count >= samples * 0.90:
            estimate = previous_limit
            if limit != "+Inf" and count > previous_count:
                estimate += (float(limit) - previous_limit) * (samples * 0.90 - previous_count) / (count - previous_count)
            return {"samples": samples, "p90_seconds": estimate, "bucket_upper_seconds": limit}
        previous_limit, previous_count = float(limit), count
    return {"samples": samples, "p90_seconds": None}


def startup_watch(run, trace):
    previous = production(run, KEEP)
    readings = deque([(time.monotonic(), previous)])
    violations = 0

    def check():
        nonlocal previous, violations
        current = production(run, KEEP)
        tick = time.monotonic()
        readings.append((tick, current))
        while len(readings) > 1 and readings[1][0] <= tick - 300:
            readings.popleft()
        left_at, left = readings[0]
        window = ttft_window(left, current)
        window["seconds"] = round(tick - left_at, 1)
        violations = violations + 1 if production_errors_increased(previous, current) else 0
        previous = current
        append_log(trace, {"snapshot": current, "ttft_window": window,
                           "consecutive_protection_thresholds": violations})
        if violations >= 2:
            raise RuntimeError("Production errors increased in two consecutive startup samples")

    return check


def drain_old(run, generations, roles, trace):
    deadline = time.monotonic() + 30 * 60
    previous = None
    first_idle = None
    bad_streak = 0
    while time.monotonic() <= deadline:
        snapshot = production(run, ALL)
        old_alive = worker_generations(run).intersection(generations)
        verify_gateway_peers(run)
        idling = all(snapshot[n]["inflight"] == snapshot[n]["running"] == snapshot[n]["waiting"] == 0 for n in HZ)
        if previous is not None:
            if production_errors_increased(previous, snapshot):
                bad_streak += 1
            else:
                bad_streak = 0
            idling = idling and all(
                snapshot[n][key] == previous[n][key]
                for n in HZ for key in ("generate_total", "nixl_bytes", "nixl_failures")
            )
        append_log(trace, {"old_generations": sorted(old_alive), "idle": idling, "snapshot": snapshot})
        if bad_streak >= 2:
            raise RuntimeError("Production errors increased in two consecutive drain samples")
        if not old_alive and idling:
            first_idle = first_idle or time.monotonic()
            stable = time.monotonic() - first_idle
            if stable >= 45:
                return dict(namespace=PROD, predecessor_ingress_drained=True,
                            retiring_workers=list(map(str, HZ)), retiring_all_idle_seconds=stable,
                            worker_ids={node: item["worker_id"] for node, item in roles.items()})
        else:
            first_idle = None
        previous = snapshot
        time.sleep(5)
    raise TimeoutError("Old ingress or the retiring workers did not fully drain")


def restore_nginx(run):
    original = NGINX_DIR / "original.conf"
    candidates = " ".join(str(NGINX_DIR / f"pinned-{n}.conf") for n in ROUTING_PERCENTAGES)
    saved = command(run, 5, f"""
if test ! -f {original}; then echo not-armed; exit 0; fi
if cmp -s {original} {CONFIG}; then echo original; exit 0; fi
for candidate in {candidates}; do
    if cmp -s "$candidate" {CONFIG}; then echo "$candidate"; exit 0; fi
done
echo unrelated
""").strip()
    if saved == "unrelated":
        raise RuntimeError("Ingress changed independently. Refusing to replace it.")
    if saved not in ("original", "not-armed"):
        install_nginx(run, original, Path(saved), apply=True)


def arm_nginx_revert(run):
    original = NGINX_DIR / "original.conf"
    candidates = " ".join(str(NGINX_DIR / f"pinned-{n}.conf") for n in ROUTING_PERCENTAGES)
    restore = f"""#!/usr/bin/env bash
set -euo pipefail
exec 9>{LOCK}
flock -w 10 9
if cmp -s {original} {CONFIG}; then exit 0; fi
matched=false
for candidate in {candidates}; do
    if cmp -s "$candidate" {CONFIG}; then matched=true; break; fi
done
test "$matched" = true
/usr/sbin/nginx -t -c {original}
install -m "$(stat -c %a {CONFIG})" -- {original} {CONFIG}.kseo1p1d
mv -f -- {CONFIG}.kseo1p1d {CONFIG}
systemctl reload {SERVICE}
"""
    script = NGINX_DIR / "automatic-revert.sh"
    stage(run, 5, script, restore.encode())
    unit = f"{PREFIX}-nginx-route-revert"
    command(run, 5, f"""
systemd-run --unit={unit} --on-active=60min --timer-property=AccuracySec=1s /bin/bash {script}
systemctl is-active --quiet {unit}.timer
""")


def assert_window():
    if not START <= now() < CUTOFF:
        raise RuntimeError("Production withdrawal lies outside the authorized window")


def await_retired_store(run, node, watch, trace):
    address = ADDR[node]
    deadline = time.monotonic() + 9 * 60
    stable_since = None
    while time.monotonic() < deadline:
        watch()
        raw = command(run, 3, "curl --noproxy '*' -fsS --max-time 7 http://127.0.0.1:29513/get_segments_detail")
        rows = json.loads(raw)["segments"]
        status = {r["segment_name"]: r["status"] for r in rows if r["segment_name"].startswith(address + ":")}
        keep = {r["segment_name"].split(":")[0] for r in rows if r["status"] == "OK"}
        append_log(trace, {"at": datetime.now(START.tzinfo).isoformat(), "node": node, "segments": status})
        if {ADDR[n] for n in KEEP} <= keep and all(v == "DRAINED" for v in status.values()):
            stable_since = stable_since or time.monotonic()
            if time.monotonic() - stable_since >= 75:
                return
        else:
            stable_since = None
        time.sleep(6)
    raise TimeoutError(f"Mooncake on node {node} still has routed replicas")


def isolate(run, trace):
    assert_window()
    verify_pool(run)
    roles = native_discovery(run, "observe")
    if set(roles) != set(map(str, ALL)):
        raise RuntimeError("Production lacks the expected two Prefill and two Decode workers")
    verify_gateway_peers(run)
    initial = production(run, ALL)
    append_log(trace / "production-before.jsonl", initial)
    route_probes(run, roles, True, trace / "production-native-role-probes.json")
    arm_restore(run, trace)
    config = command(run, 5, f"cat -- {CONFIG}")
    original = NGINX_DIR / "original.conf"
    stage(run, 5, original, config.encode())
    candidates = {n: NGINX_DIR / f"pinned-{n}.conf" for n in ROUTING_PERCENTAGES}
    for n, candidate in candidates.items():
        pending = render(config, roles["3"]["worker_id"], roles["5"]["worker_id"], n)
        stage(run, 5, candidate, pending.encode())
        install_nginx(run, candidate, original)
    arm_nginx_revert(run)
    before = worker_generations(run)
    if not before:
        raise RuntimeError("Nginx currently has no identifiable running worker")
    check = startup_watch(run, trace / "gradual-cutover-health.jsonl")
    current = original
    for n in ROUTING_PERCENTAGES[:-1]:
        install_nginx(run, candidates[n], current, apply=True)
        current = candidates[n]
        append_log(trace / "gradual-cutover.jsonl",
                   {"percent": n, "at": datetime.now(START.tzinfo).isoformat()})
        for _ in range(4):
            check()
            time.sleep(10)
        before.update(worker_generations(run))
    with ThreadPoolExecutor(1) as pool:
        stream = pool.submit(probe, run, 5, "span")
        deadline = time.monotonic() + 45
        while not stream.done() and time.monotonic() < deadline:
            if command(run, 5, f"test ! -s {ROOT}/span-first-event || echo ready").strip() == "ready":
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("切流前未观察到仍在输出的生产 SSE 探针")
        if stream.done():
            raise RuntimeError("SSE 探针已结束，无法证明跨切流")
        stamp = install_nginx(run, candidates[100], current, apply=True).splitlines()
        cutover, reloaded = map(float, stamp)
        append_log(trace / "gradual-cutover.jsonl", {"percent": 100, "at": now().isoformat()})
        result = stream.result(timeout=120)
    result.update(cutover=cutover, reload_returned=reloaded)
    (trace / "inflight.json").write_text(json.dumps(result, indent=2) + "\n")
    if not (result["status"] == 200 and not result["errors"] and result["first_event_at"] < cutover
            and result.get("message_stop_at", 0) > reloaded and result.get("final_usage", {}).get("output_tokens", 0) > 0):
        raise RuntimeError("The spanning production stream did not complete as expected")
    route_probes(run, roles, False, trace / "production-pinned-role-probes.json")
    proof = drain_old(run, before, roles, trace / "retired-drain.jsonl")
    json_stage(run, 3, ROOT / "production-drain-ok.json", proof)
    assert_window()
    current = native_discovery(run, "withdraw")
    if set(current) != set(map(str, KEEP)):
        raise RuntimeError("Production native discovery does not match the intended single pair")
    route_probes(run, roles, False, trace / "production-postwithdraw-probes.json")
    for node in HZ:
        await_retired_store(run, node, check, trace / "retired-storage-drain.jsonl")
    state = {node: container_identity(run, node) for node in HZ}
    for node in HZ:
        cid = state[node]["id"]
        service = f"{PREFIX}-drain-node{node}"
        command(run, node, shlex.join(("systemd-run", f"--unit={service}", "--property=Type=exec",
                                     "/usr/bin/docker", "stop", "--signal", "SIGTERM", "-t", "-1", cid)))
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            if container_identity(run, node)["state"] == "exited":
                break
            check()
            time.sleep(6)
        else:
            raise RuntimeError(f"Original container on node {node} did not stop gracefully")
        route_probes(run, current_roles := native_discovery(run, "observe"), False,
                     trace / f"production-after-retiring-node{node}.json")
        if set(current_roles) != set(map(str, KEEP)):
            raise RuntimeError("The real production pair changed during retirement")
    restore_nginx(run)
    current = native_discovery(run, "observe")
    route_probes(run, current, False, trace / "production-default-single-pair.json")
    pool = verify_pool(run)
    (trace / "production-single-pair-pool.json").write_text(json.dumps(pool, indent=2) + "\n")
    prior, observed, deltas = real_traffic(run, KEEP, 180)
    (trace / "production-real-traffic.json").write_text(json.dumps({
        "before": prior, "after": observed, "generate_deltas": deltas}, indent=2) + "\n")
    return proof


def real_traffic(run, nodes, timeout, require_decode_transfer=False):
    prior = production(run, nodes)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(6)
        observed = production(run, nodes)
        deltas = {str(n): observed[n]["generate_total"] - prior[n]["generate_total"] for n in nodes}
        if observed["front"]["internal"] > prior["front"]["internal"] or any(
            observed[n]["nixl_failures"] > prior[n]["nixl_failures"] for n in nodes
        ):
            raise RuntimeError("生产验收观察到入口内部错误或 NIXL 失败")
        if any(delta < 0 for delta in deltas.values()):
            raise RuntimeError("生产请求计数发生重置")
        transfers = [observed[n]["nixl_bytes"] - prior[n]["nixl_bytes"] for n in nodes if n in (4, 5)]
        if all(delta > 0 for delta in deltas.values()) and (not require_decode_transfer or all(t > 0 for t in transfers)):
            return prior, observed, deltas
    raise TimeoutError("验收窗口内未观察到所有目标角色的真实业务和所需 NIXL 交接")


def restore_early(run):
    errors = []
    try:
        restore_nginx(run)
    except (OSError, RuntimeError) as error:
        errors.append(f"Production Nginx: {error}")
    deadline = time.monotonic() + 300
    while True:
        active = []
        for node in HZ:
            try:
                state = command(run, node, f"systemctl is-active kseo-k31-1p1d-20261209-r2-drain-node{node}.service || true").strip()
                if state in ("active", "activating", "deactivating"):
                    active.append(node)
            except (OSError, RuntimeError) as error:
                errors.append(f"Unable to verify the stop job on node {node}: {error}")
                active.append(node)
        if not active:
            break
        if time.monotonic() >= deadline:
            errors.append(f"Production stop still in progress on nodes: {active}")
            break
        time.sleep(5)
    try:
        if command(run, 3, f"if test -e {ROOT}/production-discovery-original.json; then echo yes; fi").strip() == "yes":
            current = native_discovery(run, "observe")
            for node in HZ:
                if node in active or str(node) in current:
                    continue
                try:
                    identity = container_identity(run, node)
                    baseline = json.loads(command(run, node, f"cat {ROOT}/rollback-arm.json"))
                    if (identity["state"] == "running" and identity["id"] == baseline["production_id"]
                            and identity["started_at"] == baseline["production_started_at"]):
                        native_discovery(run, "restore", (node,))
                except (OSError, RuntimeError, ValueError, KeyError) as error:
                    errors.append(f"Production discovery for node {node}: {error}")
    except (OSError, RuntimeError, ValueError) as error:
        errors.append(f"Production discovery: {error}")

    def restore_node(node):
        return command(run, node, f"""
if test -f {ROOT}/rollback-arm.json; then
    {helper("restore_node.py")}
fi
""", timeout=350)
    outputs = {}
    with ThreadPoolExecutor(len(HZ)) as pool:
        pending = {node: pool.submit(restore_node, node) for node in HZ}
        for node, item in pending.items():
            try:
                outputs[node] = item.result()
            except (OSError, RuntimeError) as error:
                errors.append(f"Production node {node}: {error}")
    return {"nodes": outputs, "errors": errors}
