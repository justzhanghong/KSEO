#!/usr/bin/env python3
"""仅修正 vLLM 已知零命中被 truthiness 条件省略的序列化问题。

不把 None 变成0；0来自引擎真实 num_cached_tokens。补丁进入运行时身份，
必须在服务进程导入vLLM前执行，不改权重、采样或任何计算路径。
"""
import argparse,hashlib,importlib.util,json,re
from pathlib import Path


def patch(text):
    pattern=r'(if self\.enable_prompt_tokens_details and )((?:[a-zA-Z_]\w*\.)*num_cached_tokens)(:)'
    changed,count=re.subn(pattern,r'\1\2 is not None\3',text)
    # Non-streaming Completions uses a parenthesized multi-line guard.
    changed,multiline=re.subn(r'(\band )((?:[a-zA-Z_]\w*\.)*num_cached_tokens)([ \t]*\n)',r'\1\2 is not None\3',changed)
    return changed,count+multiline


def main():
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);a=p.parse_args();a.out.mkdir(exist_ok=True,parents=True)
    root=Path(importlib.util.find_spec('vllm').origin).parent;records=[]
    for f in sorted(root.glob('entrypoints/openai/**/*.py')):
        text=f.read_text();changed,count=patch(text)
        if count:
            original=a.out/'original'/f.relative_to(root);original.parent.mkdir(exist_ok=True,parents=True);original.write_text(text)
            before=hashlib.sha256(text.encode()).hexdigest();f.write_text(changed)
            records.append(dict(path=str(f.relative_to(root)),before_sha256=before,after_sha256=hashlib.sha256(changed.encode()).hexdigest(),replacements=count))
    result=dict(profile='actual-zero-cache-serialization-v1',changed_files=records,semantics='Known engine zero is returned; None remains unknown; no inference computation/precision changes')
    (a.out/'manifest.json').write_text(json.dumps(result,indent=2));print(json.dumps(result))

if __name__=='__main__':main()
