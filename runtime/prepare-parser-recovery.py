"""Patch the pinned Kimi parser in a disposable wheel build directory."""

import argparse
import hashlib
import re
import shutil
import subprocess
from pathlib import Path


RECIPE = Path(__file__).resolve().parent
PACKAGE = "dynamo-parsers-v2"
VERSION = "0.10.2"
PARSER = Path("src/unified/kimi_k3.rs")


def checked_hash(path, name):
    manifest = (RECIPE / "kimi-xtml-recovery.sha256").read_text().splitlines()
    expected, = (digest for digest, file in map(str.split, manifest) if file == name)
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"Kimi parser does not match {name}")


def prepare(source, cargo_home):
    # The Python bindings have their own workspace and lock file.
    bindings = source / "lib/bindings/python"
    manifest_path = bindings / "Cargo.toml"
    lock_path = bindings / "Cargo.lock"
    manifest, original_lock = manifest_path.read_text(), lock_path.read_text()
    if "[patch.crates-io]" in manifest:
        raise ValueError("Review the Python binding workspace's existing Cargo patch table")
    lock_entry = (rf'(\[\[package\]\]\nname = "{PACKAGE}"\nversion = "{re.escape(VERSION)}"\n)'
                  r'source = "[^"\n]+"\nchecksum = "[a-f0-9]{64}"\n')
    lock, replacements = re.subn(lock_entry, r"\1", original_lock)
    if replacements != 1:
        raise ValueError("The binding's Cargo.lock must contain exactly one pinned registry parser entry")

    crates = sorted((cargo_home / "registry/src").glob(f"*/{PACKAGE}-{VERSION}"))
    if len(crates) != 1:
        raise ValueError(f"Expected one cached source for {PACKAGE} {VERSION}")
    checked_hash(crates[0] / PARSER, "kimi_k3.rs.upstream")
    patched = source.parent / PACKAGE
    shutil.copytree(crates[0], patched)
    subprocess.run(["patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i",
                    str(RECIPE / "kimi-xtml-recovery.patch")], cwd=patched, check=True)
    checked_hash(patched / PARSER, "kimi_k3.rs.recovery")
    manifest_path.write_text(manifest + f'\n[patch.crates-io]\n{PACKAGE} = {{ path = "../../../../{PACKAGE}" }}\n')
    lock_path.write_text(lock)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("source", type=Path, help="Disposable Dynamo build source copy")
    args.add_argument("cargo_home", type=Path)
    values = args.parse_args()
    prepare(values.source.resolve(), values.cargo_home.resolve())


if __name__ == "__main__":
    main()
