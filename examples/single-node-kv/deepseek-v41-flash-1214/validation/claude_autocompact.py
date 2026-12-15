#!/usr/bin/env python3
"""Verify automatic compaction inside one continuous Claude Code session."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread
from time import monotonic
from uuid import uuid4

from api_probe import MODEL

CHECKPOINT = "COMPACT-TRACK-4T9Q"


def produce_events(stream, log, pending):
    with log.open("w") as output:
        for line in stream:
            output.write(line)
            output.flush()
            if line.startswith("{"):
                pending.put(json.loads(line))
    pending.put(None)


def turn(process, pending, prompt):
    request = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}}
    process.stdin.write(json.dumps(request) + "\n")
    process.stdin.flush()
    events = []
    started = monotonic()
    while True:
        try:
            event = pending.get(timeout=720)
        except Empty as err:
            raise RuntimeError("Claude Code SSE turn did not reach its result") from err
        if event is None:
            raise RuntimeError("Claude Code closed its session stream")
        events.append(event)
        if event["type"] == "result":
            return {
                "passed_result": event.get("subtype") == "success" and not event.get("is_error"),
                "result": event.get("result"), "usage": event.get("usage"),
                "compact_events": [item for item in events if item.get("subtype") == "compact_boundary"],
                "turn_elapsed_seconds": monotonic() - started,
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--worker-id", required=True)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    session = str(uuid4())
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("ANTHROPIC_", "CLAUDE_CODE_")) and key not in {
               "CLAUDECODE", "DISABLE_AUTO_COMPACT", "DISABLE_COMPACT",
           }}
    env.update({
        "ANTHROPIC_BASE_URL": args.base,
        "ANTHROPIC_API_KEY": "local-deepseek-day0-testing",
        "ANTHROPIC_MODEL": MODEL,
        "ANTHROPIC_CUSTOM_HEADERS": f"x-dynamo-worker-instance-id: {args.worker_id}",
        "CLAUDE_CONFIG_DIR": str(out / "config"),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "24000",
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "24000",
        "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "70",
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "4096",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_TELEMETRY": "1",
    })
    command = [
        str(args.client.resolve()), "--print", "--input-format", "stream-json", "--output-format", "stream-json",
        "--verbose", "--disable-slash-commands", "--setting-sources", "", "--strict-mcp-config",
        "--mcp-config", '{"mcpServers":{}}', "--permission-mode", "dontAsk", "--tools", "",
        "--settings", '{"autoCompactEnabled":true}', "--model", MODEL, "--session-id", session,
        "--debug-file", str(out / "claude-debug.log"),
    ]
    result = {"started_at": datetime.now(timezone.utc).isoformat(), "session": session,
              "worker_id": args.worker_id, "turns": [], "passed": False, "model": MODEL}

    def checkpoint():
        (out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")

    pending = Queue()
    with (out / "stderr.log").open("w") as stderr:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                                   text=True, cwd=out, env=env, bufsize=1)
        thread = Thread(target=produce_events, args=(process.stdout, out / "transcript.jsonl", pending), daemon=True)
        thread.start()
        try:
            for attempt in range(10):
                material = "\n".join(
                    f"Audit row {j:03d}. Keep reproducible evidence about release tasks and validate all checkpoints."
                    for j in range(540)
                )
                prefix = f"Important fact to preserve in compaction: checkpoint label {CHECKPOINT}. " if attempt == 0 else ""
                prompt = f"{prefix}Reply with only MARKER-{attempt} after reading these sample notes.\n{material}"
                record = turn(process, pending, prompt)
                record["ordinal"] = attempt
                result["turns"].append(record)
                checkpoint()
                if record["compact_events"]:
                    break

            followup = turn(process, pending, "Return only the checkpoint label to preserve from our first turn.")
            result["turns"].append(followup)
            boundaries = [item for record in result["turns"] for item in record["compact_events"]]
            result["compaction_events"] = boundaries
            result["passed"] = bool(boundaries) and followup["passed_result"] and CHECKPOINT in (
                followup["result"] or ""
            )
        finally:
            result["finished_at"] = datetime.now(timezone.utc).isoformat()
            checkpoint()
            process.stdin.close()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=10)
            thread.join(timeout=2)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
