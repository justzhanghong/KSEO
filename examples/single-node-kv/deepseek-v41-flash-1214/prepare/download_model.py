#!/usr/bin/env python3
import argparse
import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path


def checksum(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch_range(entry, parts, start, stop):
    part = parts / f"{start}.part"
    ready = parts / str(start)
    length = stop - start
    if ready.is_file() and ready.stat().st_size == length:
        return ready
    for attempt in range(1, 5):
        result = subprocess.run([
            "curl", "--fail", "--silent", "--show-error", "--location",
            "--connect-timeout", "12", "--speed-limit", "65536", "--speed-time", "45",
            "--range", f"{start}-{stop - 1}", "--max-filesize", str(length),
            "--output", str(part), "--write-out", "%{http_code}", entry["url"],
        ], capture_output=True, text=True)
        if result.returncode == 0 and result.stdout == "206" and part.stat().st_size == length:
            os.replace(part, ready)
            print(f"received range {entry['path']} {start}-{stop - 1}", flush=True)
            return ready
        print(f"retry range {entry['path']} {start}-{stop - 1}: {result.returncode}/{result.stdout}", flush=True)
        time.sleep(attempt * 2)
    raise RuntimeError(f"Range retries exhausted for {entry['path']} at {start}")


def download_large_file(entry, target):
    parts = target.with_name(target.name + ".ranges.part")
    parts.mkdir(exist_ok=True)
    part = target.with_name(target.name + ".part")
    size = entry["size"]
    step = 8 * 1024**3
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as workers:
        downloads = [workers.submit(fetch_range, entry, parts, start, min(size, start + step))
                     for start in range(0, size, step)]
        for future in concurrent.futures.as_completed(downloads):
            future.result()
    with part.open("wb") as assembled:
        for future in downloads:
            with future.result().open("rb") as segment:
                shutil.copyfileobj(segment, assembled, 8 * 1024 * 1024)
    if part.stat().st_size != size or checksum(part) != entry["sha256"]:
        shutil.rmtree(parts)
        part.unlink()
        raise RuntimeError(f"Assembled SHA-256 mismatch for {entry['path']}")
    os.replace(part, target)
    shutil.rmtree(parts)
    print(f"verified {entry['path']} {size}", flush=True)


def download(entry, destination):
    target = destination / entry["path"]
    if target.is_file():
        if target.stat().st_size == entry["size"] and checksum(target) == entry["sha256"]:
            print(f"verified existing {entry['path']} {entry['size']}", flush=True)
            return
        raise ValueError(f"Existing file differs from the manifest: {target}")

    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    print(f"downloading {entry['path']} {entry['size']}", flush=True)
    if entry["size"] > 32 * 1024**3:
        download_large_file(entry, target)
        return
    for attempt in range(1, 5):
        size = part.stat().st_size if part.exists() else 0
        if size > entry["size"]:
            part.unlink()
            size = 0
        if size != entry["size"]:
            result = subprocess.run([
                "curl", "--fail", "--silent", "--show-error", "--location",
                "--connect-timeout", "12", "--speed-limit", "65536", "--speed-time", "45",
                "--output", str(part), "--continue-at", "-", entry["url"],
            ], capture_output=True, text=True)
            if result.returncode:
                print(f"retry {entry['path']} {attempt}: curl exit {result.returncode}", flush=True)
                if result.returncode == 33 and size:
                    part.unlink(missing_ok=True)
                time.sleep(attempt * 2)
                continue
        if part.stat().st_size == entry["size"] and checksum(part) == entry["sha256"]:
            os.replace(part, target)
            print(f"verified {entry['path']} {entry['size']}", flush=True)
            return
        print(f"retry {entry['path']} {attempt}: size or SHA-256 mismatch", flush=True)
        part.unlink()
    raise RuntimeError(f"Retries exhausted for {entry['path']}")


def verify(entry, destination):
    target = destination / entry["path"]
    if not target.is_file() or target.stat().st_size != entry["size"] or checksum(target) != entry["sha256"]:
        raise ValueError(f"Missing or mismatched frozen file: {target}")
    print(f"verified {entry['path']} {entry['size']}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Download or verify a frozen model manifest.")
    parser.add_argument("manifest_path", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("concurrency", type=int)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if args.concurrency < 1:
        parser.error("concurrency must be positive")
    manifest = json.loads(args.manifest_path.read_text())
    if not args.verify_only:
        args.destination.mkdir(parents=True, exist_ok=True)
    errors = []
    ordered = sorted(manifest["files"], key=lambda entry: entry["size"] <= 32 * 1024**3)
    runner = verify if args.verify_only else download
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as workers:
        tasks = [workers.submit(runner, entry, args.destination) for entry in ordered]
        for future in concurrent.futures.as_completed(tasks):
            if error := future.exception():
                errors.append(str(error))
                print(error, flush=True)
    if errors:
        raise SystemExit(1)
    print(f"complete {len(manifest['files'])} files, {sum(x['size'] for x in manifest['files'])} bytes", flush=True)


if __name__ == "__main__":
    main()
