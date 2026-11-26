"""Run inside an owned AIHub allocation; never stops external processes."""
from pathlib import Path
import argparse
import datetime
import importlib.metadata
import json
import os
import socket
import subprocess


def command(argv):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=45)
    return {'argv': argv, 'returncode': result.returncode,
            'stdout': result.stdout, 'stderr': result.stderr}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    result = {'time': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'hostname': socket.gethostname(), 'uid': os.getuid(),
              'nvidia_smi': command(['nvidia-smi', '--query-gpu=index,name,uuid,driver_version,memory.total,memory.used', '--format=csv,noheader']),
              'topology': command(['nvidia-smi', 'topo', '-m']),
              'compute_apps': command(['nvidia-smi','--query-compute-apps=gpu_uuid,pid,process_name,used_memory','--format=csv,noheader']),
              'packages': {}, 'cuda': {}}
    for package in ['vllm', 'torch', 'transformers', 'compressed-tensors', 'lmcache', 'mooncake-transfer-engine']:
        try:
            result['packages'][package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            result['packages'][package] = None
    try:
        import torch
        result['cuda'] = {'torch_cuda': torch.version.cuda,
                          'available': torch.cuda.is_available(),
                          'device_count': torch.cuda.device_count()}
        if result['cuda']['available']:
            result['cuda']['devices'] = [dict(name=torch.cuda.get_device_name(i),
                                            capability=torch.cuda.get_device_capability(i))
                                          for i in range(torch.cuda.device_count())]
    except Exception as error:
        result['cuda']['error'] = type(error).__name__ + ': ' + str(error)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
