"""只读查询GPU释放；不导入Torch或创建CUDA上下文。"""
import argparse,datetime,json,socket,subprocess
from pathlib import Path

def query(arguments):
    process=subprocess.run(arguments,capture_output=True,text=True,timeout=30)
    return dict(argv=arguments,returncode=process.returncode,stdout=process.stdout,stderr=process.stderr)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--out',type=Path,required=True);args=parser.parse_args()
    result=dict(time=datetime.datetime.now(datetime.timezone.utc).isoformat(),hostname=socket.gethostname(),nvidia_smi=query(['nvidia-smi','--query-gpu=index,name,uuid,driver_version,memory.total,memory.used','--format=csv,noheader']),compute_apps=query(['nvidia-smi','--query-compute-apps=gpu_uuid,pid,process_name,used_memory','--format=csv,noheader']))
    args.out.write_text(json.dumps(result,indent=2)+'\n')
    if result['nvidia_smi']['returncode'] or result['compute_apps']['returncode']:raise SystemExit(2)

if __name__=='__main__':main()
