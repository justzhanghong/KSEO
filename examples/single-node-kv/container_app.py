"""Container helpers: native SDK CPU provider and read-only readiness checks."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import signal
import socket
import threading
import urllib.request
import uuid


def capabilities(dynamo: bool, hybrid: bool) -> dict:
    # Read installed source; do not instantiate a model, CUDA context or connector.
    spec = importlib.util.find_spec("vllm")
    if spec is None or spec.origin is None:
        raise RuntimeError("image has no vLLM")
    root = Path(spec.origin).parent
    files = sorted({*root.glob("distributed/mooncake_store.py"),
                    *root.glob("distributed/kv_transfer/kv_connector/v1/mooncake*/**/*.py")})
    source = "\n".join(p.read_text() for p in files)
    for marker in ["MooncakeStoreConnector", "standalone-store", "save_decode_cache"]:
        if marker not in source:
            raise RuntimeError(f"installed vLLM lacks required native capability: {marker}")
    if hybrid and "mamba_cache_mode" not in source:
        raise RuntimeError("hybrid cache support must be verified in this image")
    from mooncake.store import MooncakeDistributedStore
    if not callable(getattr(MooncakeDistributedStore, "setup", None)):
        raise RuntimeError("Mooncake CPU Store SDK unavailable")
    packages = {}
    for name in ["vllm", "mooncake-transfer-engine", "ai-dynamo"]:
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = None
    if dynamo and (packages["ai-dynamo"] is None or
                   importlib.util.find_spec("dynamo.frontend") is None or
                   importlib.util.find_spec("dynamo.vllm") is None):
        raise RuntimeError("official Dynamo frontend/vLLM modules unavailable")
    return {"packages": packages, "native_connector_source_sha256": {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        "scope": "CPU import/source capability check; not a GPU correctness test"}


def provider(config: dict, state_dir: Path) -> None:
    # Classic Mooncake SDK, using the documented positional setup API.
    from mooncake.store import MooncakeDistributedStore
    store = MooncakeDistributedStore()
    address = socket.gethostbyname(socket.gethostname())
    stopped = threading.Event()
    for sig in [signal.SIGTERM, signal.SIGINT]:
        signal.signal(sig, lambda *_: stopped.set())
    ready = state_dir / "provider.ready.json"
    ready.unlink(missing_ok=True)
    try:
        result = store.setup(address, "P2PHANDSHAKE", config["bytes"],
                             16 * 1024 * 1024, "tcp", "", config["master"])
        if result != 0:
            raise RuntimeError(f"Mooncake setup failed: {result}")
        key = "__kseo_cpu_provider_probe_" + uuid.uuid4().hex
        value = b"KSEO CPU-only shared Store provider"
        store.put(key, value)
        if store.get(key) != value:
            raise RuntimeError("CPU provider SDK put/get self-check failed")
        status = {"pid": os.getpid(), "hostname": address, "bytes": config["bytes"],
                  "master": config["master"], "protocol": "tcp", "self_check": "put_get_passed",
                  "gpu_model_test": "not_tested"}
        ready.write_text(json.dumps(status, indent=2) + "\n")
        print(json.dumps(status), flush=True)
        while not stopped.wait(1):
            pass
    finally:
        ready.unlink(missing_ok=True)
        store.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    cap = sub.add_parser("capabilities")
    cap.add_argument("--dynamo", action="store_true")
    cap.add_argument("--hybrid", action="store_true")
    pool = sub.add_parser("provider")
    pool.add_argument("--config", type=Path, required=True)
    sub.add_parser("provider-health")
    tcp = sub.add_parser("tcp-health")
    tcp.add_argument("port", type=int)
    http = sub.add_parser("http-health")
    http.add_argument("url")
    args = parser.parse_args()
    if args.action == "capabilities":
        print(json.dumps(capabilities(args.dynamo, args.hybrid)))
    elif args.action == "provider":
        provider(json.loads(args.config.read_text()), Path("/run/state"))
    elif args.action == "provider-health":
        status = json.loads(Path("/run/state/provider.ready.json").read_text())
        os.kill(status["pid"], 0)
    elif args.action == "tcp-health":
        with socket.create_connection(("127.0.0.1", args.port), timeout=3):
            pass
    else:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(args.url, timeout=5) as response:
            if response.status != 200:
                raise RuntimeError(f"unhealthy: {response.status}")


if __name__ == "__main__":
    main()
