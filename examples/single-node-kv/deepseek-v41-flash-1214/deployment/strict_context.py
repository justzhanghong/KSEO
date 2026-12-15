#!/usr/bin/env python3
"""Publish strict total context rejection using the pinned vLLM runtime module."""

import argparse
from hashlib import sha256
from pathlib import Path
import subprocess


MODULE = "/usr/local/lib/python3.12/dist-packages/dynamo/vllm/capacity.py"
ORIGINAL_SHA256 = "edff1a1e95e1f28ae95c6fb6979d12c6d5009cf182abfb6f0b28625be66d9a85"
ORIGINAL = b"# vLLM caps oversized output budgets instead of rejecting them.\n            reject_total_overflow=False,"
STRICT = b"# Day0 ingress rejects input plus an oversized requested output budget.\n            reject_total_overflow=True,"


def write_strict_context(path: Path, image: str) -> str:
    original = subprocess.check_output([
        "docker", "run", "--rm", "--pull", "never", "--network", "none", "--entrypoint", "cat", image, MODULE,
    ])
    if sha256(original).hexdigest() != ORIGINAL_SHA256 or original.count(ORIGINAL) != 1:
        raise RuntimeError("Pinned vLLM capacity module did not match the expected source")
    strict = original.replace(ORIGINAL, STRICT)
    temporary = path.with_suffix(".incoming")
    with temporary.open("xb") as output:
        output.write(strict)
    temporary.chmod(0o644)
    temporary.replace(path)
    return sha256(strict).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(write_strict_context(args.out, args.image))
