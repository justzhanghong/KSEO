"""Read-only PID/start-ticks and GPU-compute ownership snapshot for one backend."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import subprocess
import time


def process(pid):
    root = Path('/proc')/str(pid)
    raw = (root/'stat').read_text()
    command = (root/'cmdline').read_bytes()
    tail = raw.rsplit(')',1)[1].split()
    argv = [x.decode() for x in command.split(b'\0') if x]
    digest = hashlib.sha256(json.dumps(argv,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return dict(pid=int(pid),parent_pid=int(tail[1]),process_group=int(tail[2]),start_ticks=tail[19],
                state=tail[0],comm=raw.split('(',1)[1].rsplit(')',1)[0],argv=argv,
                argv_sha256=digest,raw_stat=raw)


def snapshot(pid, start_ticks, gpu_uuids, *, mode='measured', compute_output=None):
    parent = process(pid)
    assert parent['start_ticks'] == str(start_ticks) and parent['state'] not in ('Z','X')
    assert mode in ('measured','synthetic')
    if mode == 'measured':
        assert gpu_uuids and len(set(gpu_uuids)) == len(gpu_uuids)
        assert compute_output is None
        command = subprocess.run(['nvidia-smi','--query-compute-apps=gpu_uuid,pid','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=30)
        assert command.returncode == 0, command.stderr
        compute_output = command.stdout
    else:
        assert compute_output is not None
    all_processes = {}
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            row = process(int(entry.name))
        except (FileNotFoundError,ProcessLookupError,PermissionError):
            continue
        all_processes[row['pid']] = row
    owned = {pid}
    while True:
        more = {key for key,row in all_processes.items() if row['parent_pid'] in owned}
        if more <= owned:
            break
        owned |= more
    gpu_pids = set()
    for line in compute_output.splitlines():
        if not line.strip():
            continue
        gpu, value = [x.strip() for x in line.split(',')]
        if gpu in gpu_uuids:
            gpu_pids.add(int(value))
    assert gpu_pids <= owned, 'A measured GPU has compute processes outside this owned backend'
    critical = {key for key in owned if key in all_processes and (
        'vllm' in (all_processes[key]['comm']+' '+json.dumps(all_processes[key]['argv'])).lower()
        or key in gpu_pids)}
    critical.add(pid)
    end_parent = process(pid)
    assert end_parent['start_ticks'] == str(start_ticks) and end_parent['state'] not in ('Z','X')
    return dict(kind=mode,pid=pid,start_ticks=str(start_ticks),gpu_uuids=gpu_uuids,
                observed_wall_time=time.time(),observed_monotonic=time.monotonic(),
                host=os.uname().nodename,compute_apps_raw=compute_output,
                owned_processes=[all_processes[key] for key in sorted(owned) if key in all_processes],
                critical_processes=[all_processes[key] for key in sorted(critical)])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--pid',type=int,required=True)
    p.add_argument('--start-ticks',required=True)
    p.add_argument('--gpu-uuids',required=True)
    p.add_argument('--out',type=Path,required=True)
    a = p.parse_args()
    assert not a.out.exists()
    result = snapshot(a.pid,a.start_ticks,a.gpu_uuids.split(','))
    a.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')


if __name__ == '__main__':
    main()
