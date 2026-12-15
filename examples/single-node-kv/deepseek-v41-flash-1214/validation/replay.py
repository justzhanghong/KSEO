#!/usr/bin/env python3
"""Replay frozen KSEO online metadata as synthetic 1214 Messages for up to three hours."""

import argparse
import asyncio
from collections import Counter, defaultdict
from base64 import b64encode
import gzip
from hashlib import sha256
from heapq import heapify, heappop, heappush
import itertools
import json
from pathlib import Path
from statistics import median
from time import monotonic

import httpx
from tokenizers import Tokenizer

from api_probe import MODEL
from performance import now, save_scrapes, scrape, sse_lines, statistics

DURATION_SECONDS = 10800
CONCURRENCY = 140
CONTEXT = 1048576
CORPUS = (
    " The audit coordinator recorded the objective and verified that the primary materials were available."
    " During the second review the service counter showed that request traffic had recovered by the end of the window."
    " The evaluation comments distinguish observed response behavior from the projected capacity under sustained load."
    " Each inspection checked entry timestamps, the response record, unit conventions, and the exact effective settings."
    " A separate analyst cross checked the sample totals against the source inventory and documented remaining questions."
    " Future reviews should preserve the measurements, link the original evidence, and avoid merging events from different runs."
)


def freeze_source(path, expected_sha):
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    if digest != expected_sha:
        raise RuntimeError("业务画像 SHA-256 与冻结输入不符")
    records = [json.loads(line) for line in gzip.decompress(raw).splitlines()]
    if len(records) != 46848 or len({row["id"] for row in records}) != len(records):
        raise RuntimeError("冻结画像请求数或 ID 不符")
    if any(row.get("source_body_content_collected") is not False for row in records):
        raise RuntimeError("业务画像含原始请求内容")
    return records


def generation_settings(record, fallback_budget):
    budget = record.get("source_requested_output_budget")
    thinking_budget = record.get("source_thinking_budget")
    budget_imputed = not budget
    if budget_imputed:
        budget = max(fallback_budget, (thinking_budget or 0) + 1)
    source_mode = record.get("source_thinking_mode")
    if source_mode == "enabled" and thinking_budget:
        thinking = {"type": "enabled", "budget_tokens": thinking_budget}
    elif source_mode in {"adaptive", "enabled"}:
        thinking = {"type": "adaptive"}
    else:
        thinking = {"type": "disabled"} if source_mode == "disabled" else None
    return budget, budget_imputed, thinking


class Synthetic:
    def __init__(self, tokenizer, records):
        self.tokenizer = tokenizer
        self.corpus = tokenizer.encode(CORPUS, add_special_tokens=False).ids
        known = defaultdict(list)
        budgets = defaultdict(list)
        for row in records:
            if row.get("source_input_tokens"):
                known[row["session"]].append(row["source_input_tokens"])
            if row.get("source_requested_output_budget"):
                budgets[row["session"]].append(row["source_requested_output_budget"])
        self.per_session = {session: int(median(values)) for session, values in known.items()}
        self.global_median = int(median(x for values in known.values() for x in values))
        self.per_session_budget = {session: int(median(values)) for session, values in budgets.items()}
        self.global_budget_median = int(median(x for values in budgets.values() for x in values))

    def build(self, record, cohort=0):
        session = record["session"]
        ordinal = record["id"]
        seed = int(sha256(f"{cohort}:{session}".encode()).hexdigest()[:12], 16)
        target = record.get("source_input_tokens") or self.per_session.get(session, self.global_median)
        header = f"Cohort {cohort:06d}, session {str(session)[:16]}. Review the following records. "
        tail = f"\nCase {ordinal}. Return a short summary and report one validation step."
        wrapper = len(self.tokenizer.encode(header + tail, add_special_tokens=False).ids) + 12
        length = max(0, target - wrapper)
        offset = seed % len(self.corpus)
        tokens = (self.corpus * (2 + length // len(self.corpus)))[offset:offset + length]
        material = self.tokenizer.decode(tokens, skip_special_tokens=False)
        message = header + material + tail
        fallback_budget = min(self.per_session_budget.get(session, self.global_budget_median),
                              max(1, CONTEXT - target - 1024))
        budget, budget_imputed, thinking = generation_settings(record, fallback_budget)
        payload = {"model": MODEL, "max_tokens": budget, "temperature": 1.0, "top_p": 1.0,
                   "stream": True, "messages": [{"role": "user", "content": message}]}
        if thinking:
            payload["thinking"] = thinking
        original_effort = record.get("source_output_effort") or record.get("source_reasoning_effort")
        if original_effort in {"low", "medium", "high", "xhigh", "max"} and thinking and thinking["type"] == "adaptive":
            payload["output_config"] = {"effort": original_effort}
        resolved = {
            "source_input_target": target, "source_input_imputed": not bool(record.get("source_input_tokens")),
            "source_requested_budget": record.get("source_requested_output_budget"),
            "effective_budget": budget, "budget_imputed": budget_imputed,
            "source_thinking_mode": record.get("source_thinking_mode"),
            "source_thinking_budget": record.get("source_thinking_budget"),
            "source_effort": original_effort, "effective_thinking": thinking,
            "effective_output_config": payload.get("output_config"),
            "source_transport_family": record.get("source_transport_family"),
        }
        return payload, resolved


async def receive(client, url, body, origin, request_id):
    start = monotonic()
    row = {"started_s": start - origin, "first_s": None, "input_tokens": None,
           "output_tokens": None, "cache_read_tokens": None, "stop_event": False, "stop_reason": None}
    last = None
    gaps = []
    try:
        headers = {"Anthropic-Version": "2023-06-01", "x-request-id": "dsv41-replay-" + request_id}
        async with client.stream("POST", url, json=body, headers=headers) as response:
            row["http_status"] = response.status_code
            if response.status_code != 200:
                error = await response.aread()
                row["error_body"] = error.decode(errors="replace")[:4000]
                row["error_body_bytes"] = len(error)
                row["error_body_sha256"] = sha256(error).hexdigest()
                row["error_body_base64"] = b64encode(error).decode("ascii")
            else:
                async for line in sse_lines(response):
                    if not line.startswith(b"data: "):
                        continue
                    current = monotonic()
                    frame = json.loads(line[6:])
                    match = frame.get("type")
                    if match == "message_start":
                        usage = frame["message"]["usage"]
                        row["message_start_input_token_estimate"] = usage.get("input_tokens")
                    elif match == "content_block_delta":
                        if row["first_s"] is None:
                            row["first_s"] = current - origin
                        if last is not None:
                            gaps.append(current - last)
                        last = current
                    elif match == "message_delta":
                        usage = frame.get("usage") or {}
                        row["output_tokens"] = usage.get("output_tokens", row["output_tokens"])
                        if isinstance(usage.get("input_tokens"), int):
                            row["cache_read_tokens"] = usage.get("cache_read_input_tokens", 0)
                            row["input_tokens"] = usage["input_tokens"] + row["cache_read_tokens"] + usage.get(
                                "cache_creation_input_tokens", 0
                            )
                        row["stop_reason"] = frame.get("delta", {}).get("stop_reason", row["stop_reason"])
                    elif match == "message_stop":
                        row["stop_event"] = True
                    elif match == "error":
                        row["error"] = frame.get("error")
    except (httpx.HTTPError, ValueError) as error:
        row["error"] = f"{type(error).__name__}: {error}"
    row["ended_s"] = monotonic() - origin
    row["sse_content_event_count"] = len(gaps) + int(row["first_s"] is not None)
    row["max_sse_gap_s"] = max(gaps, default=None)
    return row


def status(record):
    code = record.get("http_status")
    if code == 200 and record["stop_event"] and record["stop_reason"] and not record.get("error") and (
        isinstance(record["input_tokens"], int) and isinstance(record["output_tokens"], int) and record["output_tokens"] > 0
    ):
        return "success"
    if code == 400:
        message = record.get("error_body", "").lower()
        if "context" in message and ("token" in message or "length" in message):
            return "context_rejected"
    if code == 429:
        return "http_429"
    if code is not None and code >= 500:
        return "http_5xx"
    if "Timeout" in str(record.get("error", "")):
        return "timeout"
    return "other_error"


async def run(args):
    records = freeze_source(args.source, args.source_sha256)
    generator = Synthetic(Tokenizer.from_file(str(args.model / "tokenizer.json")), records)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "contract.json").write_text(json.dumps({
        "candidate_manifest_sha256": sha256(args.candidate_manifest.read_bytes()).hexdigest(),
        "source_sha256": args.source_sha256, "available_rows": len(records),
        "concurrency_cap": CONCURRENCY, "duration_seconds": DURATION_SECONDS,
        "profile_order": "source arrival priority, serial within each session; new cohorts refill closed-loop slots",
        "closed_loop": True,
        "minimum_success_ratio": 0.999, "acceptance_denominator": "all_sent",
        "candidate_http_entrypoint": args.base,
        "source_missing_budget": "session median known budget, otherwise global median, subject to synthetic context",
        "type": "synthetic request body reconstructed from anonymous online timing and size metadata",
    }, indent=2) + "\n")
    metrics = args.out / "metrics"
    metrics.mkdir()
    rows = []
    sessions = defaultdict(list)
    for record in records:
        sessions[record["session"]].append(record)
    order = {session: index for index, session in enumerate(sessions)}
    head = [(rows[0]["replay_offset_seconds"], order[session], session, 0)
            for session, rows in sessions.items()]
    ready = []
    pending = {}
    next_cohort = 0
    task_errors = []
    peak_on_wire = 0
    on_wire = 0
    beginning = now()
    origin = monotonic()
    timeout = httpx.Timeout(3600.0, connect=10.0, pool=10.0)
    done = asyncio.Event()
    serialized_source = itertools.count()

    async with httpx.AsyncClient(timeout=timeout, trust_env=False,
                                 limits=httpx.Limits(max_connections=CONCURRENCY + 12)) as client:
        with (args.out / "requests.jsonl").open("w") as receipt:
            async def send(record, cohort):
                nonlocal peak_on_wire, on_wire
                payload, resolved = await asyncio.to_thread(generator.build, record, cohort)
                if monotonic() - origin >= DURATION_SECONDS:
                    return
                request_id = f"{cohort}:{record['id']}"
                dispatch = next(serialized_source)
                on_wire += 1
                peak_on_wire = max(peak_on_wire, on_wire)
                try:
                    result = await receive(client, args.base + "/v1/messages", payload, origin, request_id)
                finally:
                    on_wire -= 1
                result.update(resolved, id=request_id, source_id=record["id"], cohort=cohort, dispatch_index=dispatch,
                              session=record["session"], source_scheduled_s=record["replay_offset_seconds"])
                result["status"] = status(result)
                rows.append(result)
                receipt.write(json.dumps(result, ensure_ascii=False) + "\n")
                receipt.flush()

            async def observe():
                index = 0
                while not done.is_set():
                    directory = metrics / f"{index:05d}"
                    directory.mkdir()
                    save_scrapes(directory, await scrape(client))
                    progress = {
                        "at": now(), "relative_s": monotonic() - origin, "concurrency_slots_occupied": len(pending),
                        "on_wire": on_wire, "peak_on_wire": peak_on_wire,
                        "completed": len(rows), "completed_by_status": Counter(row["status"] for row in rows),
                    }
                    (directory / "observation.json").write_text(json.dumps(progress) + "\n")
                    (args.out / "progress.json").write_text(json.dumps(progress) + "\n")
                    index += 1
                    try:
                        await asyncio.wait_for(done.wait(), timeout=30)
                    except TimeoutError:
                        pass

            monitor = asyncio.create_task(observe())
            def duration_left():
                return DURATION_SECONDS - (monotonic() - origin)

            while duration_left() > 0:
                while len(pending) < CONCURRENCY and duration_left() > 0:
                    if not ready:
                        ready = [(next_cohort, *entry) for entry in head]
                        heapify(ready)
                        next_cohort += 1
                    cohort, _, _, session, index = heappop(ready)
                    task = asyncio.create_task(send(sessions[session][index], cohort))
                    pending[task] = (cohort, session, index)
                if not pending:
                    break
                completed, _ = await asyncio.wait(pending, timeout=max(0, duration_left()),
                                                  return_when=asyncio.FIRST_COMPLETED)
                for task in completed:
                    cohort, session, index = pending.pop(task)
                    if task.exception() is not None:
                        task_errors.append(repr(task.exception()))
                    index += 1
                    if index < len(sessions[session]):
                        following = sessions[session][index]
                        heappush(ready, (cohort, following["replay_offset_seconds"], order[session], session, index))
            if pending:
                results = await asyncio.gather(*pending, return_exceptions=True)
                task_errors.extend(repr(error) for error in results if isinstance(error, BaseException))
            done.set()
            await monitor

    successful = [row for row in rows if row["status"] == "success"]
    sent = {row["source_id"] for row in rows}
    unobserved = [row["id"] for row in records if row["id"] not in sent]
    (args.out / "unsent.json").write_text(json.dumps(unobserved) + "\n")
    actual_inputs = sum(row["input_tokens"] for row in successful)
    actual_cached = sum(row["cache_read_tokens"] for row in successful)
    summary = {
        "beginning_utc": beginning, "final_utc": now(), "elapsed_with_drain_seconds": monotonic() - origin,
        "execution_completed": not task_errors, "coverage_complete": not unobserved,
        "scheduler_errors": task_errors,
        "ended_reason": "three_hour_dispatch_deadline",
        "source_rows": len(records), "sent": len(rows), "not_sent": len(unobserved),
        "distinct_source_rows_sent": len(sent), "cohorts_admitted": next_cohort,
        "full_cohorts": sum(total == len(records) for total in Counter(row["cohort"] for row in rows).values()),
        "peak_requests_on_wire": peak_on_wire,
        "status_counts": Counter(row["status"] for row in rows),
        "success_ratio_all": len(successful) / len(rows) if rows else None,
        "success_ratio_eligible": len(successful) / len(rows) if rows else None,
        "token_weighted_cache_ratio": actual_cached / actual_inputs if actual_inputs else None,
        "ttft_s": statistics([row["first_s"] - row["started_s"] for row in successful if row["first_s"] is not None]),
        "tpot_s": statistics([(row["ended_s"] - row["first_s"]) / (row["output_tokens"] - 1)
                              for row in successful if row["first_s"] is not None and row["output_tokens"] >= 2]),
    }
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--candidate-manifest", type=Path, required=True)
    parser.add_argument("--model", type=Path, default=Path("/model"))
    parser.add_argument("--base", default="http://127.0.0.1:19182")
    parser.add_argument("--out", type=Path, required=True)
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
