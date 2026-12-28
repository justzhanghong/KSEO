import json, hashlib, subprocess, pathlib, concurrent.futures, time
root = pathlib.Path('/data/b300/models/GLM-5.4')
root.mkdir(exist_ok=True)
files = json.load(open('files.json'))['Data']['Files']
def fetch(f):
    path = root / f['Name']
    tmp = path.with_suffix(path.suffix+'.part')
    for attempt in range(6):
        src = path if path.exists() else tmp
        if not path.exists() and (not tmp.exists() or tmp.stat().st_size < f['Size']):
            url = 'https://www.modelscope.cn/models/ZhipuAI/GLM-5.4/resolve/master/'+path.name
            subprocess.run(['curl','-fsSL','--connect-timeout','20','--speed-limit','1024','--speed-time','60','-C','-','-o',str(tmp),url])
        if src.exists() and src.stat().st_size == f['Size']:
            with src.open('rb') as stream:
                if hashlib.file_digest(stream,'sha256').hexdigest() == f['Sha256']:
                    src.replace(path)
                    print(time.ctime(), 'verified', path.name, flush=True)
                    return True
            if src == path:
                raise ValueError(path)
            tmp.unlink()
        time.sleep(2**attempt)
    return False
with concurrent.futures.ThreadPoolExecutor(16) as pool:
    results = list(pool.map(fetch, files))
print('verified',sum(results),len(files))
if not all(results):
    raise SystemExit(1)
