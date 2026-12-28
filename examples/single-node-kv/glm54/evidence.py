from pathlib import Path
import subprocess
import time
import json
import statistics as stats
import os
import urllib.request
import hashlib

def write(path,data):
    tmp=path.with_suffix('.new')
    tmp.write_text(json.dumps(data,indent=2,ensure_ascii=False))
    tmp.replace(path)


def sample():
    root = Path('results')
    output = dict(points={},active={},engine=False,pool=None,api=[],uploads={})
    try:
        with urllib.request.urlopen('http://127.0.0.1:18080/health',timeout=3) as resp:
            output['engine'] = resp.status == 200
    except OSError:
        pass
    for path in sorted(Path().glob('api-*/'),key=lambda p:p.stat().st_mtime)[-1:]:
        output['api']=[dict(name=f.stem,**{k:v for k,v in json.loads(f.read_text()).items() if k in ('http','ok','effort')}) for f in path.glob('*.json')]
    for meta in sorted(root.glob('*/summary.json')):
        output['points'][meta.parent.name]=json.loads(meta.read_text())
    for f in root.glob('*/requests.jsonl'):
        if (f.parent/'summary.json').exists() or f.stat().st_mtime < time.time()-300:
            continue
        rows=[]
        for line in f.read_text().splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        hits=[i for i in rows if i.get('ok')]
        out=dict(count=len(rows),success=len(hits))
        if hits:
            for k in ('ttft','tpot','hit'):
                out[k]=stats.mean(i[k] for i in hits)
        output['active'][f.parent.name]=out
    output['gpu']=subprocess.check_output(['nvidia-smi','--query-gpu=name,utilization.gpu,memory.used,power.draw','--format=csv,noheader,nounits'],text=True).splitlines()
    output['at']=time.strftime('%F %T')
    output['configs']={p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in ('serve.sh','gateway.py','fixed.py','kv.json','mooncake.json','deployment.json')}
    write(Path('evidence.json'),output)
    return output


if __name__ == '__main__':
    print(json.dumps(sample(),ensure_ascii=False))
