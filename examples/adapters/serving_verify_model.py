#!/usr/bin/env python3
"""Verify all files in an independently frozen model manifest, including same-size drift."""
import argparse,hashlib,json,importlib.util
from pathlib import Path


def verify(manifest):
    root=Path(manifest['resolved_path']);checks=[]
    for row in manifest['files']:
        path=root/row['path'];value=hashlib.sha256()
        if path.is_file():
            with path.open('rb') as stream:
                for chunk in iter(lambda:stream.read(8*1024*1024),b''):value.update(chunk)
        passed=path.is_file() and path.stat().st_size==row['bytes'] and value.hexdigest()==row['sha256']
        checks.append(dict(path=row['path'],passed=passed))
    return dict(passed=bool(checks) and all(c['passed'] for c in checks),checks=checks)


def verify_patch(manifest,root):
    checks=[]
    for row in manifest['changed_files']:
        path=root/row['path']
        checks.append(dict(path=row['path'],passed=path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest()==row['after_sha256']))
    return dict(passed=bool(checks) and all(row['passed'] for row in checks),checks=checks)


def main():
    p=argparse.ArgumentParser();p.add_argument('--manifest',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--runtime-patch-manifest',type=Path);p.add_argument('--runtime-inventory',type=Path);a=p.parse_args()
    result=verify(json.loads(a.manifest.read_text()))
    if a.runtime_patch_manifest:
        result['runtime_patch']=verify_patch(json.loads(a.runtime_patch_manifest.read_text()),Path(importlib.util.find_spec('vllm').origin).parent)
        result['passed']=result['passed'] and result['runtime_patch']['passed']
    if a.runtime_inventory:
        result['runtime_inventory']=verify(json.loads(a.runtime_inventory.read_text()))
        result['passed']=result['passed'] and result['runtime_inventory']['passed']
    a.out.write_text(json.dumps(result,indent=2));print(json.dumps(dict(passed=result['passed'],files=len(result['checks']))));return 0 if result['passed'] else 2
if __name__=='__main__':raise SystemExit(main())
