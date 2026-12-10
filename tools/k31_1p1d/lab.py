"""Launch and validate the separate 16-GPU experimental service."""
from concurrent.futures import ThreadPoolExecutor
import json
import shlex
import time

from live_observe import command, metrics, segment_inventory, select
from production_ops import assert_window, helper, json_stage, probe, startup_watch
from runtime import ADDR, EXPERIMENT, MODEL, ROOT, SITE, LAB, now
from settings import load_plan
from pathlib import Path

CONTROL = ("etcd", "nats", "mooncake", "frontend")
GPU = {2: "prefill", 4: "decode"}


def stage_plan(run):
    settings = Path(SITE["experiment_plan"])
    plan = load_plan(settings, EXPERIMENT, ROOT, SITE)
    patch = shlex.quote(SITE["frontend_patch"])
    digest = SITE["frontend_patch_sha256"]
    command(run, 2, f"""
printf '%s  %s\\n' {digest} {patch} | sha256sum -c -
install -d -m 700 {ROOT}/assets
if ! test -e {ROOT}/assets/_core.abi3.so; then
    ln -s -- {patch} {ROOT}/assets/_core.abi3.so
fi
printf '%s  %s\\n' {digest} {ROOT}/assets/_core.abi3.so | sha256sum -c -
""")
    for node in GPU:
        json_stage(run, node, ROOT / "deploy-plan.json", plan)
    return plan


def role(run, node, action, name):
    line = command(run, node, helper("role.py", action, name), 90).splitlines()[0]
    return json.loads(line)


def check(run):
    with ThreadPoolExecutor(2) as pool:
        pre = pool.submit(lambda: [role(run, 2, "preflight", item) for item in (*CONTROL, "prefill")])
        return pre.result() + [role(run, 4, "preflight", "decode")]


def container_roles(run, plan, images):
    receipt = {}
    fields = "{{.State.Status}} {{.RestartCount}} {{.Image}} {{json .Args}} {{json .Config.Env}}"
    for node, name in GPU.items():
        spec = plan[name]
        raw = command(run, node, shlex.join(("docker", "inspect", "-f", fields, spec["name"])))
        state, restarts, image, rest = raw.strip().split(" ", 3)
        argv, end = json.JSONDecoder().raw_decode(rest)
        env = dict(token.split("=", 1) for token in json.loads(rest[end:].lstrip()))
        planned = spec["argv"]
        expected = planned[planned.index("--entrypoint") + 3:]
        req = dict(planned[i+1].split("=", 1) for i, token in enumerate(planned[:-1]) if token == "--env")
        if (state != "running" or restarts != "0" or image != images[name] or argv != expected
            or any(env.get(key) != val for key, val in req.items())):
            raise RuntimeError(f"{name} 实际运行身份与冻结计划不符")
        receipt[name] = {"image": image, "status": state, "argv_matched": True, "environment_matched": True}
    return receipt


def deploy(run, trace, proof, plan, preflight):
    assert_window()
    if not proof.get("predecessor_ingress_drained"):
        raise RuntimeError("缺少生产摘流验收证据")
    watch = startup_watch(run, trace / "prod-during-lab.jsonl")
    gate = {"namespace": EXPERIMENT, "production_protection_ok": True, "drain": proof}
    for node in GPU:
        json_stage(run, node, ROOT / "activation-authorized.json", gate)
    for name in CONTROL:
        assert_window()
        role(run, 2, "start", name)
        watch()
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda node: role(run, node, "start", GPU[node]), GPU))
    images = {r["role"]: r["image"] for r in preflight}
    deadline = time.monotonic() + 65 * 60
    while time.monotonic() < deadline:
        watch()
        assert_window()
        identities = container_roles(run, plan, images)
        try:
            pool_metrics = metrics(run, 2, "127.0.0.1", 27513)
            ranks = segment_inventory(pool_metrics)
            models = probe(run, 2, "lab-models", timeout=12)
        except (OSError, RuntimeError):
            time.sleep(8)
            continue
        if set(ranks) - {"2", "4"}:
            raise RuntimeError(f"实验 Mooncake 出现非实验节点 segment {ranks}")
        if ranks == {"2": 8, "4": 8} and MODEL in models:
            break
        time.sleep(8)
    else:
        raise TimeoutError("实验两个角色未在启动窗口内就绪")
    before = metrics(run, 4, ADDR[4], 27682)
    stream = probe(run, 2, "lab")
    after = metrics(run, 4, ADDR[4], 27682)
    nixl_bytes = "vllm:nixl_bytes_transferred_sum"
    delta = select(after, nixl_bytes) - select(before, nixl_bytes, optional=True)
    if delta <= 0 or select(after, "vllm:nixl_num_failed_transfers_total", optional=True):
        raise RuntimeError("实验流式请求未验证实际 NIXL 传输")
    ready = {"endpoint": LAB, "roles": identities, "mooncake_segments": ranks, "stream": stream,
             "nixl_bytes_delta": delta, "at": now().isoformat()}
    json_stage(run, 2, ROOT / "instance2-ready.json", ready)
    (trace / "experiment-ready.json").write_text(json.dumps(ready, indent=2) + "\n")
    return ready


def stop_controls(run):
    for role_name in reversed(CONTROL):
        name = f"{EXPERIMENT}-node2-{role_name}"
        command(run, 2, f"""
if docker inspect {name} >/dev/null 2>&1; then
    label="$(docker inspect -f '{{{{index .Config.Labels "com.kseo.deployment"}}}}' {name})"
    test "$label" = {EXPERIMENT}
    docker stop --time 20 {name}
fi
""", 45)
    for node in GPU:
        active = command(run, node, f"docker ps -q --filter label=com.kseo.deployment={EXPERIMENT}").strip()
        if active:
            raise RuntimeError(f"节点 {node} 的本轮实验容器仍在运行")
