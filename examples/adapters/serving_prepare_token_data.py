#!/usr/bin/env python3
"""模型运行时预处理：实际 Qwen tokenizer + 完整 chat template，显式 token prompt。

输入长度按正文 token 计；完整模板与默认 thinking 前缀不变。性能使用
OpenAI Completions 的 token-ID prompt，避免 decode/re-encode 引入边界或长度变化。
"""
import argparse,gzip,hashlib,itertools,json,re,time
from pathlib import Path


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def save(path,data):
    temp=path.with_suffix('.tmp');temp.write_text(json.dumps(data,ensure_ascii=False,indent=2));temp.replace(path)


def main():
    p=argparse.ArgumentParser();p.add_argument('--model',required=True);p.add_argument('--model-name',required=True);p.add_argument('--source',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--context',type=int,required=True);p.add_argument('--workflow',choices=('day0','best'),default='day0',help='Day0单轮固定3×并发；Best保留原10×矩阵');a=p.parse_args()
    multiplier=3 if a.workflow=='day0' else 10
    if (a.out/'manifest.json').exists():raise RuntimeError('保留已完成冻结数据；新样本规则请使用新输出目录')
    from transformers import AutoTokenizer
    tokenizer=AutoTokenizer.from_pretrained(a.model,trust_remote_code=False);a.out.mkdir(exist_ok=True,parents=True)
    source=json.loads(a.source.read_text());source_hash=sha(a.source);base=tokenizer.encode(source['messages'][0]['content'],add_special_tokens=False)
    sentinel='KSEO_CONTENT_SLOT_d983eed7'
    rendered=tokenizer.apply_chat_template([dict(role='user',content=sentinel)],tokenize=False,add_generation_prompt=True)
    if rendered.count(sentinel)!=1:raise RuntimeError('ambiguous chat template slot')
    left,right=rendered.split(sentinel);prefix=tokenizer.encode(left,add_special_tokens=False);suffix=tokenizer.encode(right,add_special_tokens=False)
    probe=tokenizer.encode(sentinel,add_special_tokens=False)
    actual=tokenizer.apply_chat_template([dict(role='user',content=sentinel)],tokenize=True,add_generation_prompt=True)
    if hasattr(actual,'keys'):actual=actual['input_ids']
    if actual!=prefix+probe+suffix:raise RuntimeError('template token boundary differs; model adapter needed')
    seed=20261125
    identities=[]
    for number in range(1000):
        encoded=tokenizer.encode(f'{number:03d}',add_special_tokens=False)
        if len(encoded)==1 and encoded[0] not in identities:identities.append(encoded[0])
    if len(identities)<480:
        special=set(tokenizer.all_special_ids)
        for token in sorted(set(tokenizer.get_vocab().values())-special):
            if token not in identities and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ]{0,24}',tokenizer.decode([token])):identities.append(token)
            if len(identities)>=1200:break
    if len(identities)<480:raise RuntimeError('cannot construct distinct ordinary first-token identities')
    def marker(key,first):return [first]+tokenizer.encode(' identity '+hashlib.sha256((str(seed)+key).encode()).hexdigest()[:16]+'\n',add_special_tokens=False)
    def fill(head,n):
        if len(head)>n:raise RuntimeError('body too short for identity')
        rest=n-len(head);return head+(base*((rest+len(base)-1)//len(base)))[:rest]
    def payload(cid,j,length,shared=0,stable=False,case_number=0):
        key=cid+':'+str(j)
        common=fill(marker(cid,identities[case_number%len(identities)]),shared) if shared else []
        body=common+fill(marker(key,identities[j%len(identities)]),length-shared)
        prompt=prefix+body+suffix
        row=dict(request_id=key,body_tokens=len(body),input_tokens=len(prompt),source_sha256=source_hash,seed=seed,
                 source_transform='Qwen-tokenized source repeat/crop, unique identity prefix/suffix, frozen actual chat template token envelope',
                 body_sha256=hashlib.sha256(json.dumps(body,separators=(',',':')).encode()).hexdigest(),
                 payload=dict(model=a.model_name,prompt=prompt,max_tokens=256,temperature=0))
        if not stable:row['payload'].update(ignore_eos=True,min_tokens=256,skip_special_tokens=False)
        return row,body
    cases=[];start=time.time()
    for length,ratio,c in itertools.product([65536,131072,1024,8192,32768,98304,262144],[0,.8,.95],[1,2,4,8,16,32,48]):
        cid=f'i{length}-p{int(ratio*100)}-c{c}';case=dict(id=cid,body_tokens=length,output_tokens=256,shared_prefix_ratio=ratio,shared_prefix_tokens=int(length*ratio),concurrency=c,requests=multiplier*c,capability='SUPPORTED',file=cid+'.jsonl.gz',input_tokens=length+len(prefix)+len(suffix))
        if case['input_tokens']+256>a.context:
            case.update(capability='UNSUPPORTED',evidence=dict(reason='complete native chat prompt plus fixed output exceeds context',native_context=a.context,required=case['input_tokens']+256));cases.append(case);continue
        target=a.out/case['file'];metadata=a.out/(cid+'.metadata.json')
        if target.exists() and metadata.exists():
            frozen=json.loads(metadata.read_text())
            if sha(target)!=frozen['sha256']:raise RuntimeError('existing payload changed')
            if any(frozen.get(key)!=case[key] for key in ('requests','concurrency','body_tokens','input_tokens','output_tokens','shared_prefix_ratio')):raise RuntimeError('已有数据采用不同规则；使用新输出目录，不覆盖历史样本')
            cases.append(frozen);continue
        hashes=[];first=None;shared_lengths=[]
        temp=target.with_suffix('.part')
        with temp.open('wb') as raw:
            with gzip.GzipFile(filename='',mode='wb',fileobj=raw,compresslevel=1,mtime=0) as zipped:
                for j in range(case['requests']):
                    row,body=payload(cid,j,length,case['shared_prefix_tokens'],case_number=len(cases));hashes.append(row['body_sha256'])
                    if first is None:first=body
                    else:shared_lengths.append(next((n for n,(x,y) in enumerate(zip(first,body)) if x!=y),length))
                    zipped.write((json.dumps(row,ensure_ascii=False,separators=(',',':'))+'\n').encode())
        temp.replace(target)
        if len(set(hashes))!=case['requests']:raise RuntimeError('duplicate content')
        if set(shared_lengths)!={case['shared_prefix_tokens']}:raise RuntimeError('actual shared prefix does not equal frozen target')
        case.update(sha256=sha(target),distinct_contents=len(set(hashes)),actual_shared_prefix_min=min(shared_lengths),actual_shared_prefix_max=max(shared_lengths))
        save(metadata,case);cases.append(case);save(a.out/'preparation_progress.json',dict(completed_cases=len(cases),total_design_cases=147,elapsed_seconds=time.time()-start,current=cid));print('prepared',cid,flush=True)
    stability=dict(id='stability-1200',file='stability-1200.jsonl.gz',requests=1200,concurrency=8,output_tokens=256)
    target=a.out/stability['file'];hashes=[]
    with target.open('wb') as raw:
        with gzip.GzipFile(filename='',mode='wb',fileobj=raw,compresslevel=1,mtime=0) as zipped:
            for j in range(1200):
                length=1024 if j<800 else 8192 if j<1100 else 65536 if j<1150 else 131072
                row,_=payload('stability',j,length,stable=True);hashes.append(row['body_sha256']);zipped.write((json.dumps(row,ensure_ascii=False,separators=(',',':'))+'\n').encode())
    if len(set(hashes))!=1200:raise RuntimeError('stability duplicates')
    stability.update(sha256=sha(target),distinct_contents=1200,length_distribution={'1024':800,'8192':300,'65536':50,'131072':50})
    manifest=dict(schema_version=1,kind='generated_input_fixture',description='基于KSEO 72K基础数据的合成负载；非业务回放',source=dict(path=str(a.source),sha256=source_hash,historical_length_not_reused=True,current_tokenizer_body_tokens=len(base)),generator_sha256=sha(Path(__file__)),tokenizer=dict(path=a.model,chat_template_sha256=hashlib.sha256(tokenizer.chat_template.encode()).hexdigest(),template_prefix_ids=prefix,template_suffix_ids=suffix,template_boundary_verified=True),seed=seed,ordinary_identity_tokens=len(identities),shared_prefix_validation='exact body-token LCP equals floor(length*ratio) in every performance case',native_context=a.context,protocol='OpenAI Completions, explicit actual chat-template token prompt',performance_policy=dict(temperature=0,fixed_output_tokens=256,min_tokens=256,ignore_eos=True,skip_special_tokens=False,thinking='model_default',warmup=False,flush_between_cases=False,closed_loop=True),cases=cases,stability=stability)
    manifest['performance_policy']['requests_per_concurrency']=multiplier
    manifest['performance_policy']['workflow']=a.workflow
    save(a.out/'manifest.json',manifest);print('complete',sha(a.out/'manifest.json'),flush=True)

if __name__=='__main__':main()
