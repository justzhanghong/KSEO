#!/usr/bin/env python3
"""Publish scripted 1214 chunks to a private native Dynamo Frontend."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
import re

from dynamo.llm import ModelInput, ModelRuntimeConfig, ModelType, WorkerType, register_model
from dynamo.runtime import dynamo_worker
from tokenizers import Tokenizer

MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
REASONING = "分析缓存边界。该引号跨越思考分界：\"把当前工作和剩余事项写清楚"
VISIBLE = "请保留这部分\"。最终摘要：蓝色标记和待办均已保留。"
FENCE_REASONING = "检查回放，开始一个跨思考分界的代码块。\n```python\npartial"
FENCE_VISIBLE = "\nprint('summary checkpoint')\n```\n最终正文可读。"
TOOL_OPEN = '<｜DSML｜ calls><｜DSML｜ invoke name="lookup_city">'
TOOL_CLOSE = '</｜DSML｜ invoke></｜DSML｜ calls>'
TOOL_PARAM = '<｜DSML｜ parameter name="city" string="true">Shanghai</｜DSML｜ parameter>'
INVALID_PARAM = '<｜DSML｜ parameter name="city" string="false">{invalid</｜DSML｜ parameter>'


def vectors():
    return {
        "quote": (REASONING + "</think>" + VISIBLE, "stop"),
        "fence": (FENCE_REASONING + "</think>" + FENCE_VISIBLE, "stop"),
        "valid": ("Resolve the city." + "</think>" + TOOL_OPEN + TOOL_PARAM + TOOL_CLOSE, "stop"),
        "invalid": ("Inspect the argument." + "</think>" + TOOL_OPEN + INVALID_PARAM + TOOL_CLOSE + VISIBLE, "stop"),
        "truncated": ("Inspect incomplete output." + "</think>" + TOOL_OPEN + TOOL_PARAM[:51], "length"),
    }


def dsml_vectors():
    cite = '< | DSML | calls >'
    naked = '<parameter name="city">Shanghai</parameter>'
    return {
        "ascii": (cite + naked + '</invoke></functions>', "stop"),
        "noinvoke": ('<｜DSML｜ calls>\n' + naked + '\n</｜DSML｜ calls>', "stop"),
        "xmlinvoke": (TOOL_OPEN + naked + '</invoke></functions>', "stop"),
        "xmlclose": (TOOL_OPEN + naked + TOOL_CLOSE, "stop"),
        "native": (TOOL_OPEN + TOOL_PARAM + TOOL_CLOSE, "stop"),
        "quoted": ("Here is a literal example:\n```xml\n" + cite + "\n```", "stop"),
        "quotedfull": (
            "Here is a literal example:\n```xml\n" + cite + "\n" + naked + "\n</invoke></functions>\n```",
            "stop",
        ),
        "quotedblank": (
            "Here is a literal example:\n```xml\n\n" + cite + "\n" + naked + "\n</invoke></functions>\n```",
            "stop",
        ),
        "literal": ("The marker is " + cite + " in this example.", "stop"),
        "indata": (TOOL_OPEN + TOOL_PARAM.replace("Shanghai", naked) + TOOL_CLOSE, "stop"),
        "cutoff": (TOOL_OPEN + TOOL_PARAM[:51], "length"),
    }


@dynamo_worker()
async def worker(runtime):
    tokenizer = Tokenizer.from_file("/model/tokenizer.json")
    endpoint = runtime.endpoint(f"{os.environ['DYN_NAMESPACE']}.backend.generate")
    config = ModelRuntimeConfig()
    config.context_length = 1048576
    config.reasoning_parser = "deepseek_v41"
    config.tool_call_parser = "deepseek_v41"

    async def generate(request):
        prompt = tokenizer.decode(request["token_ids"], skip_special_tokens=False)
        control_case = re.search(r"CONTROLTEST=([a-z]+)", prompt)
        if control_case:
            payload = re.search(r"CTLPAYLOADSTART=(.*?)=CTLPAYLOADEND", prompt, re.S)
            digest = hashlib.sha256(json.dumps(request["token_ids"]).encode()).hexdigest()
            with Path("/evidence/tool-output-worker.jsonl").open("a") as evidence:
                evidence.write(json.dumps({
                    "case": control_case[1],
                    "payload": payload[1] if payload else None,
                    "tokens": digest,
                }, ensure_ascii=True) + "\n")
            yield {"token_ids": tokenizer.encode("OK", add_special_tokens=False).ids, "text": "OK"}
            yield {"token_ids": [], "finish_reason": "stop"}
            return
        effort_case = re.search(r"EFFORTTEST=([a-z-]+)", prompt)
        if effort_case:
            effort = re.search(r"Reasoning Effort: (\d+) ", prompt)
            thinking = prompt.endswith("<think>")
            with Path("/evidence/effort-prompt-observations.jsonl").open("a") as evidence:
                evidence.write(json.dumps({"case": effort_case[1],
                                           "budget": int(effort[1]) if effort else None,
                                           "thinking": thinking}) + "\n")
            text = "Check the request.</think>OK" if thinking else "OK"
            yield {"token_ids": tokenizer.encode(text, add_special_tokens=False).ids, "text": text}
            yield {"token_ids": [], "finish_reason": "stop"}
            return
        hotfix = re.search(r"DSMLTEST=([a-z]+)-(char|token)-(\d+)", prompt)
        if hotfix:
            case, mode, cut = hotfix.groups()
            text, finish_reason = dsml_vectors()[case]
            if prompt.endswith("<think>"):
                text = "Consider the tool request.</think>" + text
        else:
            case, mode, cut = re.search(r"DYNTEST=(quote|fence|valid|invalid|truncated)-(char|token)-(\d+)", prompt).groups()
            text, finish_reason = vectors()[case]
        split = int(cut)
        tokens = tokenizer.encode(text, add_special_tokens=False).ids
        if mode == "token":
            for part in (tokens[:split], tokens[split:]):
                if part:
                    yield {"token_ids": part}
                    await asyncio.sleep(0)
        else:
            for part in (text[:split], text[split:]):
                if part:
                    ids = tokenizer.encode(part, add_special_tokens=False).ids
                    yield {"token_ids": ids, "text": part}
                    await asyncio.sleep(0)
        yield {"token_ids": [], "finish_reason": finish_reason}

    await register_model(ModelInput.Tokens, ModelType.Chat, endpoint, "/model", MODEL,
                         worker_type=WorkerType.Aggregated, runtime_config=config, ignore_weights=True)
    await endpoint.serve_endpoint(generate)


if __name__ == "__main__":
    asyncio.run(worker())
