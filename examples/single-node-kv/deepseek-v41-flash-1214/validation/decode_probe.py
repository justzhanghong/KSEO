#!/usr/bin/env python3
"""Compare native streaming progress with and without tool constraints."""

import argparse
import asyncio
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx

from api_probe import MODEL, TOOL
from performance import now, save_scrapes, scrape, statistics, stream_once, worker_ids

TOOL_PARAMETERS = TOOL["input_schema"]
NO_PROGRESS_SECONDS = 30
REQUESTS_PER_MODE_AND_WORKER = 12
TARGET_PARALLEL_PER_WORKER = 8


def request_body(mode, ordinal):
    prompts = {
        "plain": (
            "Write a detailed incident review with at least twenty numbered observations on cache locality, "
            "model startup timing, and cold versus warm prefixes."
        ),
        "auto-tool": f"Call lookup_city with city set to Shanghai and wait for the call result. Case {ordinal}.",
        "strict-tool": f"Use the lookup_city tool to request the verification code for Shanghai. Case {ordinal}.",
    }
    body = {
        "model": MODEL, "messages": [{"role": "user", "content": prompts[mode]}],
        "max_tokens": 768, "stream": True, "temperature": 1.0, "top_p": 1.0,
        "stream_options": {"include_usage": True}, "chat_template_kwargs": {"thinking": False},
    }
    if mode != "plain":
        body["tools"] = [{
            "type": "function",
            "function": {
                "name": TOOL["name"], "description": TOOL["description"],
                "parameters": TOOL_PARAMETERS, **({"strict": True} if mode == "strict-tool" else {}),
            },
        }]
        body["tool_choice"] = "auto"
    return body


def valid(row):
    return (row.get("http_status") == 200 and row["terminal"] and row["first_s"] is not None
            and (row.get("usage") or {}).get("completion_tokens", 0) > 0 and "error" not in row
            and (row["max_sse_output_gap_s"] or 0) <= NO_PROGRESS_SECONDS)


async def run(args):
    args.out.mkdir(parents=True, exist_ok=False)
    model_url = args.base + "/v1/chat/completions"
    run_id = uuid4().hex
    timeout = httpx.Timeout(180, connect=8)
    all_rows = []
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as stats:
        snapshots = await scrape(stats)
        for phase in ["before", "after"]:
            (args.out / phase).mkdir()
        save_scrapes(args.out / "before", snapshots)
        workers = {role: worker_ids(snapshots[role]) for role in ("worker-a", "worker-b")}
        origin = monotonic()
        start = now()
        with gzip.open(args.out / "streams.jsonl.gz", "wt", compresslevel=3, encoding="utf-8") as raw:
            async def worker_probe(role, worker_id):
                headers = {"x-dynamo-worker-instance-id": worker_id}
                slots = asyncio.Semaphore(TARGET_PARALLEL_PER_WORKER)
                async with httpx.AsyncClient(timeout=timeout, trust_env=False, headers=headers) as client:
                    async def one(mode, ordinal):
                        async with slots:
                            row = await stream_once(client, model_url, request_body(mode, ordinal),
                                                    f"decode-{run_id}-{role}-{mode}-{ordinal}", origin, raw)
                            row.update(role=role, mode=mode)
                            row["passed"] = valid(row)
                            all_rows.append(row)

                    jobs = (one(mode, ordinal) for ordinal in range(REQUESTS_PER_MODE_AND_WORKER)
                            for mode in ("auto-tool", "strict-tool", "plain"))
                    await asyncio.gather(*jobs)

            await asyncio.gather(*(worker_probe(role, worker) for role, worker in workers.items()))
        save_scrapes(args.out / "after", await scrape(stats))

    raw_digest = sha256((args.out / "streams.jsonl.gz").read_bytes()).hexdigest()
    (args.out / "requests.jsonl").write_text("".join(json.dumps(row) + "\n" for row in all_rows))
    result = {
        "started_utc": start, "finished_utc": now(), "worker_ids": workers,
        "passed": sum(row["passed"] for row in all_rows), "total": len(all_rows),
        "requests_per_worker_and_mode": REQUESTS_PER_MODE_AND_WORKER,
        "sse_no_progress_window_seconds": NO_PROGRESS_SECONDS, "max_parallel_per_worker": TARGET_PARALLEL_PER_WORKER,
        "terminal_reasons": Counter(f'{row["role"]}:{row["mode"]}:{row.get("finish_reason")}' for row in all_rows),
        "sse_output_event_gap_s": statistics([gap for row in all_rows for gap in row["sse_output_gaps"]]),
        "max_sse_output_gap_s": max((row["max_sse_output_gap_s"] or 0 for row in all_rows), default=None),
        "raw_digest": raw_digest,
    }
    (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
    return int(result["passed"] != result["total"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:19182")
    parser.add_argument("--out", type=Path, required=True)
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
