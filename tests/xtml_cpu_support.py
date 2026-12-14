"""Test Kimi channel boundaries through the native frontend with a CPU-only worker."""

import asyncio
import base64
import json
import os
from hashlib import sha256
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import ProxyHandler, Request, build_opener


MODEL = "moonshotai/Kimi-K3.1-Pro"
MODEL_DIR = Path("/model")
BASE = "http://127.0.0.1:24680"
SUMMARY = "<analysis>fixture analysis</analysis><summary>fixture result</summary>"
CASES = ()
OPEN_TOKEN, CLOSE_TOKEN, SEP_TOKEN = "<|open|>", "<|close|>", "<|sep|>"
THINK_CLOSE = f"{CLOSE_TOKEN}think{SEP_TOKEN}"
RESPONSE_OPEN = f"{OPEN_TOKEN}response{SEP_TOKEN}"
RESPONSE_CLOSE = f"{CLOSE_TOKEN}response{SEP_TOKEN}"
REQUEST = build_opener(ProxyHandler({})).open


def digest(tokens):
    return sha256(b"".join(token.to_bytes(4, "big") for token in tokens)).hexdigest()


def load_vocabulary():
    ranks = {}
    for line in (MODEL_DIR / "tiktoken.model").read_bytes().splitlines():
        text, rank = line.split()
        ranks[base64.b64decode(text)] = int(rank)
    config = json.loads((MODEL_DIR / "tokenizer_config.json").read_text())
    special = {entry["content"].encode(): int(token) for token, entry in config["added_tokens_decoder"].items()}
    return ranks, special, {token: value for value, token in {**ranks, **special}.items()}


def tokenize_fixture(text, ranks, special):
    tokens = []
    for part in re.split(r"(<\|(?:open|close|sep)\|>|think|response)", text):
        raw = part.encode()
        if raw in special:
            tokens.append(special[raw])
        elif raw in ranks:
            tokens.append(ranks[raw])
        else:
            tokens.extend(ranks[raw[index:index + 1]] for index in range(len(raw)))
    return tokens


def locate(tokens, marker):
    return [i for i in range(len(tokens) - len(marker) + 1) if tokens[i:i+len(marker)] == marker]


async def worker(fixture):
    from dynamo._core import DistributedRuntime, ModelInput, ModelRuntimeConfig, ModelType, WorkerType, register_model
    from dynamo.common.token_budget import TokenBudget, publish_token_budget

    ranks, special, inverse = load_vocabulary()
    trials = iter([(case, f"{name}_{case}") for name in ("whole", "split") for case in CASES]
                 )

    async def generate(request, context=None):
        payload = json.loads(request) if isinstance(request, str) else request
        prompt = payload["token_ids"]
        prompt_end = b"".join(inverse[token] for token in prompt[-110:]).decode(errors="replace")
        case, run = next(trials)
        prefix, tail, summary_index = fixture(case, ranks, special)
        tokens = prefix + tail
        metadata = {
            "trial": run, "case": case, "prompt_tokens": len(prompt), "prompt_token_sha256": digest(prompt),
            "prompt_starts_in_think": prompt_end.endswith(f"{OPEN_TOKEN}think{SEP_TOKEN}"),
            "candidate_tokens": len(tokens), "candidate_token_sha256": digest(tokens),
            "summary_starts_at_token": summary_index,
            "close_think_offsets": locate(tokens, tokenize_fixture(THINK_CLOSE, ranks, special)),
            "open_response_offsets": locate(tokens, tokenize_fixture(RESPONSE_OPEN, ranks, special)),
            "worker_terminal": {"finish_reason":"stop","stop_reason":special[b"<|end_of_msg|>"]},
        }
        print(json.dumps(metadata), flush=True)
        for i in range(0, len(prefix), 256):
            yield {"token_ids": prefix[i:i+256]}
        step = 1 if run.startswith("split_") else 256
        for i in range(0, len(tail), step):
            yield {"token_ids": tail[i:i+step]}
        yield {"token_ids": [], **metadata["worker_terminal"]}

    runtime = DistributedRuntime(asyncio.get_running_loop(), "file", "tcp", event_plane="zmq")
    endpoint = runtime.endpoint("kimi400diag.backend.generate")
    config = ModelRuntimeConfig()
    config.context_length = 1_048_576
    config.max_num_seqs = 1
    config.tool_call_parser = "kimi_k3"
    config.reasoning_parser = "kimi_k3"
    publish_token_budget(config, TokenBudget(config.context_length, True, False))
    await register_model(ModelInput.Tokens, ModelType.Chat, endpoint, str(MODEL_DIR),
                         model_name=MODEL, worker_type=WorkerType.Aggregated, runtime_config=config,
                         kv_cache_block_size=512, ignore_weights=True)
    try:
        await endpoint.serve_endpoint(generate)
    finally:
        runtime.shutdown()


def drive(response):
    with TemporaryDirectory(prefix="k31-compaction-ab-") as temp:
        root = Path(temp)
        env = {**os.environ,"DYN_FILE_KV":str(root / "store"),"DYN_SYSTEM_HOST":"127.0.0.1",
               "DYN_TCP_RPC_HOST":"127.0.0.1","DYN_DISCOVERY_BACKEND":"file","DYN_REQUEST_PLANE":"tcp",
               "DYN_EVENT_PLANE":"zmq","DYN_RESPONSE_PLANE":"tcp","DYN_LOG":"warn","DYN_COMPUTE_THREADS":"2"}
        paths = [("/tests/xtml_cpu_frontend.py", [], 24681),
                 ("/tests/xtml_cpu_cases.py", ["worker"], 24682)]
        apps=[]
        for i,(path, args, port) in enumerate(paths):
            with (root / f"runtime-{i}.log").open("w") as stream:
                apps.append(subprocess.Popen([sys.executable,"-B",path,*args],stdout=stream,stderr=subprocess.STDOUT,
                                             env={**env,"DYN_SYSTEM_PORT":str(port)}))
        try:
            deadline=time.monotonic()+35
            while time.monotonic()<deadline:
                if any(app.poll() is not None for app in apps):
                    raise RuntimeError("An isolated process exited before registration")
                try:
                    with REQUEST(BASE+"/v1/models",timeout=1) as r:
                        if any(row["id"]==MODEL for row in json.load(r)["data"]):
                            break
                except OSError:
                    pass
                time.sleep(.3)
            else:
                raise RuntimeError("The isolated frontend did not register its CPU fixture")
            results = []
            for name, size in (("whole",128),("split",128)):
                for case in CASES:
                    results.append(response(case,size,"/v1/messages",f"{name}_{case}"))
            logs = [json.loads(line) for line in (root/"runtime-1.log").read_text().splitlines()
                    if line.startswith('{"trial"')]
            indexed = {row["trial"]:row for row in logs}
            for result in results:
                result["worker"] = indexed[result["trial"]]
                print(json.dumps(result),flush=True)
        except BaseException:
            for i in range(len(apps)):
                print((root/f"runtime-{i}.log").read_text()[-3800:],file=sys.stderr,flush=True)
            raise
        finally:
            for app in apps:
                if app.poll() is None:
                    app.terminate()
            for app in apps:
                try:
                    app.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    app.kill()
                    app.wait()
