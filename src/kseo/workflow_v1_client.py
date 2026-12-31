"""Workflow v1 评测端。对外只访问已部署的集群统一入口，不创建推理服务。"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kseo.adapter import emit
from kseo.util import KSEOError, digest, file_digest, positive_int, read_json
from kseo.workflow_v1 import WINDOW_MS, check_contract, questions, require, trace


def call(body, timeout):
    url = os.environ["KSEO_BASE_URL"].rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if os.environ.get("KSEO_API_KEY"):
        headers["Authorization"] = "Bearer " + os.environ["KSEO_API_KEY"]
    req = urllib.request.Request(url, json.dumps(body, allow_nan=False).encode(), headers)
    return urllib.request.urlopen(req, timeout=timeout)


def stream(body, clock):
    """读取服务端实际 usage。边界用客户端单调时钟，包括终止帧。"""
    first = usage = finish = None
    with call(dict(body, stream=True, stream_options={"include_usage": True}), 600) as response:
        for raw in response:
            if not raw.strip() or raw.startswith(b":"):
                continue
            require(raw.startswith(b"data:"), "AgentX 流格式错误")
            value = raw[5:].strip()
            if value == b"[DONE]":
                require(first is not None and finish in ("stop", "length", "tool_calls") and usage,
                        "AgentX 响应不完整")
                return dict(first_ms=first, end_ms=clock(), status="completed", done=True,
                            input_tokens=usage["prompt_tokens"], output_tokens=usage["completion_tokens"])
            frame = json.loads(value)
            require(isinstance(frame, dict) and not frame.get("error"), "AgentX 服务异常")
            require(isinstance(frame.get("choices", []), list), "AgentX choices 必须是列表")
            if frame.get("usage"):
                require(usage is None, "重复 usage")
                usage = frame["usage"]
            choices = frame.get("choices", [])
            require(len(choices) <= 1 and not (choices and finish), "多路返回或终态后继续输出")
            for c in choices:
                require(isinstance(c, dict) and c.get("index", 0) == 0 and isinstance(c.get("delta", {}), dict),
                        "AgentX 流帧异常")
                delta = c.get("delta", {})
                if first is None and any(delta.get(k) for k in ("reasoning", "reasoning_content", "content", "tool_calls")):
                    first = clock()
                finish = c.get("finish_reason")
    raise KSEOError("AgentX 缺少 DONE")


def replay(rows, model, *, workers=32):
    """按冻结时间偏移与父子关系回放录制的消息，HTTP 并发限制由评测端固定。"""
    origin = time.monotonic_ns()

    def clock():
        return (time.monotonic_ns() - origin) / 1e6

    def send(req):
        start = clock()
        if start >= WINDOW_MS:
            return dict(status="not_sent")
        try:
            return dict(start_ms=start, **stream(dict(req["payload"], model=model), clock))
        except (OSError, ValueError, KeyError, TypeError, KSEOError) as exc:
            return dict(start_ms=start, end_ms=clock(), error=type(exc).__name__,
                        status="timeout" if isinstance(exc, TimeoutError) else "failed")

    pending = {r["request_id"]: r for r in rows}
    running, completed = {}, {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while pending or running:
            now = clock()
            next_ms = WINDOW_MS
            for key, req in list(pending.items()):
                parents = req["parents"]
                if now >= WINDOW_MS or any(p in completed and completed[p]["status"] != "completed" for p in parents):
                    completed[key] = dict(status="not_sent")
                elif not all(p in completed for p in parents):
                    continue
                elif req["offset_ms"] > now:
                    next_ms = min(next_ms, req["offset_ms"])
                    continue
                elif len(running) < workers:
                    running[pool.submit(send, req)] = key
                else:
                    continue
                del pending[key]
            delay = max(0, next_ms - clock()) / 1000
            if running:
                done, _ = wait(running, timeout=delay if pending else None, return_when=FIRST_COMPLETED)
                for future in done:
                    completed[running.pop(future)] = future.result()
            elif pending:
                time.sleep(delay)
    time.sleep(max(0, WINDOW_MS - clock()) / 1000)
    return [dict(request_id=r["request_id"], payload_sha256=digest(r["payload"]), **completed[r["request_id"]])
            for r in rows]


def evaluate_math(model, generation, *, workers=8):
    """全量单次生成。参考值只留在控制侧，逐题发送问题。"""
    def request(case):
        sid, prompt, _ = case
        row = dict(sample_id=sid, prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                   generation_sha256=digest(generation))
        try:
            params = dict(model=model, messages=[dict(role="user", content=prompt)], stream=False,
                          temperature=generation["temperature"], top_p=1, seed=generation.get("seed", 20261020),
                          chat_template_kwargs={"enable_thinking": generation["thinking"] == "think"})
            with call(params, 600) as response:
                content = json.load(response)
            choice, = content["choices"]
            require(positive_int(content["usage"]["prompt_tokens"], "GSM8K 输入长度")
                    + positive_int(content["usage"]["completion_tokens"], "GSM8K 输出长度")
                    <= generation["context_limit"], "GSM8K 上下文越界")
            require(choice["finish_reason"] == "stop", "GSM8K 缺失有效自然终止")
            text = choice["message"]["content"]
            require(isinstance(text, str), "GSM8K 返回内容无效")
            return dict(row, status="completed", final_content=text)
        except (OSError, ValueError, KeyError, TypeError, KSEOError) as exc:
            return dict(row, status="failed", error=type(exc).__name__)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(request, questions()))


def synthetic(stage, task):
    """只用于 CPU 协议回归。人工构造答案与时钟，禁止用于 measured。"""
    spec = task["validation"]
    if stage == "quality":
        gen = digest(spec["gsm8k"]["generation"])
        emit(samples=[dict(sample_id=sid, prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                           generation_sha256=gen, status="completed", final_content=f"#### {expected}")
                      for sid, prompt, expected in questions()])
    else:
        params = read_json(Path(os.environ["KSEO_PARAMETERS_PATH"]))
        tokens = 24 if params["chunk_tokens"] == 1024 else 16
        emit(runtime={"window_ms": WINDOW_MS},
             requests=[dict(request_id=m["request_id"], payload_sha256=m["payload_sha256"], status="completed",
                            input_tokens=m["input_tokens"], output_tokens=tokens, done=True, start_ms=m["offset_ms"],
                            first_ms=m["offset_ms"] + 10, end_ms=m["offset_ms"] + 500)
                       for m in spec["agentx"]["requests"]])


def main():
    stage = os.environ["KSEO_STAGE"]
    mode = os.environ["KSEO_MODE"]
    task = read_json(Path(os.environ["KSEO_RUN_DIR"]) / "task.json")
    require(task["mode"] == mode and stage in ("benchmark", "quality"), "Workflow v1 身份错误")
    check_contract(task)
    if mode == "synthetic":
        synthetic(stage, task)
        return
    require(mode == "measured" and os.environ.get("KSEO_BASE_URL"), "请提供实测集群服务的 KSEO_BASE_URL")
    model = task["inputs"]["model"]
    if stage == "benchmark":
        path = Path(task["inputs"]["workload"])
        rows = trace(path)
        require(file_digest(path) == task["inputs"]["workload_sha256"], "加载 AgentX 期间负载发生变化")
        emit(requests=replay(rows, model), runtime={"window_ms": WINDOW_MS})
    else:
        emit(samples=evaluate_math(model, task["validation"]["gsm8k"]["generation"]))


if __name__ == "__main__":
    main()
