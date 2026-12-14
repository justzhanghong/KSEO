"""Compare the active and candidate Frontend binaries in networkless CPU containers."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys


TESTS = Path(__file__).resolve().parents[1] / "tests"
REPAIRED = {"quote_cross", "tick_cross", "fence_cross", "single_cross", "orphan_argument", "orphan_header", "orphan_json"}
LITERAL = ("before <|close|>think<|sep|><|open|>response<|sep|>protocol example"
           "<|close|>response<|sep|> after")


def fingerprint(path):
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def collect(args):
    role, api, core, options = args
    extras = [
        item
        for index, directory in enumerate(options.python_deps)
        for item in ("-v", f"{directory.resolve()}:/deps{index}:ro")
    ]
    pythonpath = ":".join(["/dynamo-runtime", *(f"/deps{i}" for i in range(len(options.python_deps)))])
    uid = int(os.environ.get("SUDO_UID", os.getuid()))
    gid = int(os.environ.get("SUDO_GID", os.getgid()))
    cmd = ["docker", "run", "--rm", "--pull", "never", "--network", "none", "--runtime", "runc",
           "--cpus", "2", "--memory", "6g", "--tmpfs", "/tmp:size=768m,mode=1777,nosuid,nodev",
           "--tmpfs", "/.cache:size=384m,mode=1777,nosuid,nodev", "--user", f"{uid}:{gid}",
           "--ulimit", "nofile=65536:65536",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "-e", f"PYTHONPATH={pythonpath}",
           "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "KIMI_CPU_STRIP_PREAMBLE=1",
           "-e", "CUDA_VISIBLE_DEVICES=", "-e", "NVIDIA_VISIBLE_DEVICES=void", "-e", f"KSEO_CPU_API={api}",
           "-e", "HF_HUB_OFFLINE=1", "-e", "TRANSFORMERS_OFFLINE=1", "-e", "HF_HOME=/tmp/hf",
           "-e", "XDG_CACHE_HOME=/tmp/cache", "-e", "OMP_NUM_THREADS=1", "-e", "RAYON_NUM_THREADS=2",
           "-v", f"{options.runtime.resolve()}:/dynamo-runtime:ro", "-v", f"{options.tokenizer.resolve()}:/model:ro",
           "-v", f"{options.python_prefix.resolve()}:/py:ro", "-v", f"{TESTS}:/tests:ro", *extras,
           "-v", f"{core.resolve()}:/dynamo-runtime/dynamo/_core.abi3.so:ro", "--entrypoint", "/py/bin/python3.12",
           options.image, "-B", "/tests/xtml_cpu_cases.py"]
    result = subprocess.run(cmd, timeout=230, text=True, capture_output=True)
    (options.out / f"cpu-{role}-{api}.jsonl").write_text(result.stdout)
    if result.returncode:
        print(result.stderr[-6000:], file=sys.stderr, flush=True)
        raise RuntimeError(f"{role}/{api} CPU fixture failed ({result.returncode})")
    rows = {row["trial"]: row for row in map(json.loads, result.stdout.splitlines())}
    print(f"{role}/{api}: {len(rows)} cases", flush=True)
    return rows


def verify(active, candidate, api):
    assert len(active) == len(candidate) == 28 and active.keys() == candidate.keys()
    repaired = []
    for name, result in candidate.items():
        old = active[name]
        case = result["case"]
        assert old["worker"] == result["worker"], name
        assert old["http"] == result["http"] == 200 and old["terminal"] and result["terminal"], name
        assert old["output_tokens"] == result["output_tokens"] > 0, name
        for row in (old, result):
            assert not row["unexpected_markup"], name
        if case in REPAIRED:
            assert not old["text_has_summary"], name
            assert result["text_has_summary"] and not result["thinking_has_summary"], name
            assert not result["tool_names"] and not result["tool_arguments"], name
            repaired.append(name)
        elif case == "tool_with_literal_markers":
            for row in (old, result):
                assert row["tool_names"] == ["probe"] and json.loads(row["tool_arguments"]) == {"q": LITERAL}, name
                assert row["stop"] == ("tool_calls" if api == "chat" else "tool_use"), name
        else:
            assert result == old, name
        if case == "quoted_example_then_response":
            assert result["thinking_has_example"] and result["text_has_summary"]
    return repaired


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate", "runtime", "tokenizer", "python-prefix", "out"):
        cli.add_argument(f"--{name}", required=True, type=Path)
    cli.add_argument("--python-deps", action="append", type=Path, default=[])
    cli.add_argument("--image", default="ubuntu:24.04")
    options = cli.parse_args()
    options.out.mkdir(parents=True)
    revisions = (("baseline", options.baseline), ("candidate", options.candidate))
    jobs = [(role, api, binary, options) for role, binary in revisions for api in ("messages", "chat")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        baseline_messages, baseline_chat, candidate_messages, candidate_chat = pool.map(collect, jobs)
    proof = {"passed": True, "core_sha256": fingerprint(options.candidate),
             "baseline_sha256": fingerprint(options.baseline),
             "messages": {"cases": len(candidate_messages),
                          "recovered": verify(baseline_messages, candidate_messages, "messages")},
             "chat": {"cases": len(candidate_chat), "recovered": verify(baseline_chat, candidate_chat, "chat")}}
    (options.out / "cpu-verified.json").write_text(json.dumps(proof, indent=2) + "\n")
    print(json.dumps(proof), flush=True)


if __name__ == "__main__":
    main()
