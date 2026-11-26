#!/usr/bin/env python3
"""Owned-GPU NVML sampling and model-log checks; no profiler or inference work."""
import argparse,csv,datetime,hashlib,json,re,subprocess,time
from pathlib import Path


def main():
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);p.add_argument('--stop-file',type=Path,required=True);p.add_argument('--devices',required=True);p.add_argument('--model-log',type=Path,required=True);p.add_argument('--interval',type=float,default=1);a=p.parse_args()
    wanted=set(a.devices.split(','));a.out.mkdir(parents=True,exist_ok=True);offset=a.model_log.stat().st_size if a.model_log.exists() else 0
    started=time.time();samples=0;errors=0;peak={};raw=a.out/'gpu.jsonl'
    with raw.open('a') as stream:
        while not a.stop_file.exists():
            result=subprocess.run(['nvidia-smi','--query-gpu=uuid,memory.used,utilization.gpu,power.draw','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=15)
            row=dict(wall_time=time.time(),monotonic=time.monotonic(),returncode=result.returncode,devices=[])
            if result.returncode:errors+=1;row['error_type']='nvidia_smi_failed'
            else:
                for values in csv.reader(result.stdout.splitlines(),skipinitialspace=True):
                    if values[0] not in wanted:continue
                    device=dict(uuid=values[0],memory_used_mib=float(values[1]),gpu_utilization_percent=values[2],power_watts=values[3]);row['devices'].append(device);peak[values[0]]=max(peak.get(values[0],0),device['memory_used_mib'])
                if {x['uuid'] for x in row['devices']}!=wanted:errors+=1;row['error_type']='missing_gpu_identity'
            stream.write(json.dumps(row)+'\n');stream.flush();samples+=1
            if samples==1:(a.out/'ready.json').write_text(json.dumps(dict(ready=True,wall_time=time.time())))
            time.sleep(a.interval)
    tail=a.model_log.read_bytes()[offset:].decode(errors='replace') if a.model_log.exists() else ''
    (a.out/'model_log_fragment.txt').write_text(tail)
    pattern=r'OutOfMemoryError|CUDA out of memory|EngineCore[^\n]*(?:died|failed)|illegal memory access|Xid\s+\d+'
    failures=re.findall(pattern,tail,flags=re.I)
    summary=dict(passed=bool(samples) and not errors and not failures,samples=samples,sampling_interval_seconds=a.interval,sampled_peak_memory_mib=peak,nvidia_smi_failures=errors,model_error_patterns=failures,gpu_raw_sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),model_log_fragment_sha256=hashlib.sha256((a.out/'model_log_fragment.txt').read_bytes()).hexdigest(),model_log_start_offset=offset,model_log_end_offset=a.model_log.stat().st_size if a.model_log.exists() else None,started_at=started,finished_at=time.time(),mfu_status='not_measured',basis='NVML sampled memory/utilization/power; utilization is not MFU')
    (a.out/'summary.json').write_text(json.dumps(summary,indent=2));print(json.dumps(summary))
    return 0 if summary['passed'] else 2

if __name__=='__main__':raise SystemExit(main())
