#!/usr/bin/env python3
"""Exercise the verified Claude Code client against the isolated candidate."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

from api_probe import MODEL, png_fixture


def read_transcript(path):
    with path.open() as stream:
        return [json.loads(line) for line in stream if line.startswith("{")]


class Claude:
    def __init__(self, binary, base, out, worker=None):
        self.binary = binary
        self.out = out
        self.base = base
        self.worker = worker

    def turn(self, case, prompt, *, session=None, resume=False, tools=""):
        directory = self.out
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("ANTHROPIC_", "CLAUDE_CODE_")) and key != "CLAUDECODE"}
        environment.update({
            "ANTHROPIC_BASE_URL": self.base,
            "ANTHROPIC_API_KEY": "local-deepseek-day0-testing",
            "ANTHROPIC_MODEL": MODEL,
            "CLAUDE_CONFIG_DIR": str(directory / "config"),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_TELEMETRY": "1",
            "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "24000",
            "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "75",
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "4096",
        })
        if self.worker:
            environment["ANTHROPIC_CUSTOM_HEADERS"] = f"x-dynamo-worker-instance-id: {self.worker}"
        argv = [
            str(self.binary), "--bare", "--setting-sources", "", "--strict-mcp-config",
            "--mcp-config", '{"mcpServers":{}}', "--disable-slash-commands",
            "--permission-mode", "dontAsk", "--tools", tools, "--model", MODEL,
            "--print", "--output-format", "stream-json", "--verbose", "--max-turns", "4",
        ]
        if tools:
            argv.extend(["--allowedTools", tools])
        if session:
            argv.extend(["--resume" if resume else "--session-id", session])
        else:
            argv.append("--no-session-persistence")
        transcript = directory / f"{case}.jsonl"
        with transcript.open("w") as log, (directory / f"{case}.stderr").open("w") as diagnostics:
            status = subprocess.run(argv, input=prompt, cwd=directory, env=environment, text=True,
                                    stdout=log, stderr=diagnostics, timeout=600)
        records = read_transcript(transcript)
        result = next((row for row in reversed(records) if row["type"] == "result"), {})
        return {
            "case": case, "returncode": status.returncode, "result": result.get("result"),
            "success": status.returncode == 0 and result.get("subtype") == "success" and not result.get("is_error"),
            "usage": result.get("usage"),
            "compact_events": [row for row in records if row.get("subtype") == "compact_boundary"],
            "assistant_tool_calls": [block for row in records if row.get("type") == "assistant"
                                     for block in row["message"]["content"] if block.get("type") == "tool_use"],
            "tool_results": [block for row in records if row.get("type") == "user"
                             for block in row.get("message", {}).get("content", [])
                             if isinstance(block, dict) and block.get("type") == "tool_result"],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--worker-id")
    args = parser.parse_args()
    args.client = args.client.resolve()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    client = Claude(args.client, args.base, args.out, args.worker_id)
    results = []

    def record(result, passed):
        results.append({**result, "passed": bool(passed)})
        summary = {"model": MODEL, "worker_requested": args.worker_id,
                   "updated_at": datetime.now(timezone.utc).isoformat(), "cases": results}
        (args.out / "result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")

    text = client.turn("text", "Output this exact verification code and nothing else: CLAUDE-93K7.")
    record(text, text["success"] and "CLAUDE-93K7" in (text["result"] or ""))

    fixture = args.out / "verification.txt"
    fixture.write_text("The release verification code is TOOL-17P2.\n")
    tool = client.turn("read", f"Use Read to read {fixture}. Return only the code from the file.", tools="Read")
    record(tool, tool["success"] and "TOOL-17P2" in (tool["result"] or "") and bool(
        tool["assistant_tool_calls"] and tool["tool_results"]
    ))

    import base64
    picture = args.out / "red.png"
    picture.write_bytes(base64.b64decode(png_fixture()))
    image = client.turn("image", f"Use Read to view {picture}. Name the main color in English.", tools="Read")
    record(image, image["success"] and "red" in (image["result"] or "").lower() and bool(image["tool_results"]))

    session = str(uuid4())
    seed = "The internal checkpoint label is VELO-5832. Preserve this label for a future request. "
    seen_compact = []
    for index in range(7):
        material = "\n".join(
            f"Entry {j:03d}: track observation batches, latency, source tokens, and remaining work in version {index}."
            for j in range(430)
        )
        prompt = (seed if index == 0 else "") + (
            f"Treat the following as background for an audit. Reply only AUDIT-{index}.\n{material}"
        )
        result = client.turn(f"history-{index}", prompt, session=session, resume=index != 0)
        record(result, result["success"] and f"AUDIT-{index}" in (result["result"] or ""))
        seen_compact.extend(result["compact_events"])
        if seen_compact:
            break
    after = client.turn("after-compaction",
                        "What internal checkpoint label was registered in the first message? Return only that label.",
                        session=session, resume=True)
    seen_compact.extend(after["compact_events"])
    after["observed_automatic_compaction"] = bool(seen_compact)
    record(after, bool(seen_compact) and after["success"] and "VELO-5832" in (after["result"] or ""))
    print(json.dumps({result["case"]: result["passed"] for result in results}))
    return 0 if all(result["passed"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
