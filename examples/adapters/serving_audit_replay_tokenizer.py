"""在冻结的外部Transformers环境执行CPU审计；无模型/GPU推理。"""
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor,as_completed
import argparse
import hashlib
import json
import multiprocessing
from multiprocessing.util import Finalize
import os
import sys
import time
import zlib

# This adapter is delivered next to stdlib-only kseo modules in examples/adapters.
# During preparation --source supplies the exact workflow checkout.

def initialize(source,index,model,tokenizer_files):
    global db,tokenizer,convert,audit_one,db_finalizer
    os.environ['TOKENIZERS_PARALLELISM']='false'
    os.environ['CUDA_VISIBLE_DEVICES']=''
    sys.path.insert(0,str(Path(source)/'src'))
    from kseo.serving_replay_data_audit import read_only,file_sha,audit_tokens
    from kseo.serving_messages import native_messages_to_chat
    from transformers import AutoTokenizer
    for name,expected in tokenizer_files.items():
        if file_sha(Path(model)/name)!=expected:raise ValueError('实际tokenizer文件SHA不匹配')
    db=read_only(Path(index));db_finalizer=Finalize(None,db.close,exitpriority=10)
    try:tokenizer=AutoTokenizer.from_pretrained(model,local_files_only=True,trust_remote_code=False)
    except BaseException:
        db.close();db_finalizer.cancel();raise
    convert=native_messages_to_chat;audit_one=audit_tokens


def render(payload):
    chat=convert(payload)
    return tokenizer.apply_chat_template(chat['messages'],tokenize=True,add_generation_prompt=True,return_dict=False,**chat.get('chat_template_kwargs',{}))


def session(job):
    session_id,expected_rows=job;previous=[];previous_id=None;proof=[]
    for expected in expected_rows:
        ordinal=expected['source']['ordinal'];record=db.execute('SELECT body FROM requests WHERE ordinal=? AND session=?',(ordinal,session_id)).fetchone()
        if record is None:raise ValueError('session/ordinal未命中')
        row=json.loads(zlib.decompress(record[0]));payload=row['payload']
        tokens=render(payload)
        empty={**payload,'messages':[dict(role='user',content='')]};minimum=len(render(empty))
        proof.append(audit_one(row,expected,tokens,minimum,previous,previous_id))
        previous=tokens;previous_id=row['request_id']
    return proof


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--source',type=Path,required=True);parser.add_argument('--dataset-manifest',type=Path,required=True);parser.add_argument('--source-manifest',type=Path,required=True);parser.add_argument('--index-directory',type=Path,required=True);parser.add_argument('--model',type=Path,required=True);parser.add_argument('--workers',type=int,default=16);parser.add_argument('--out',type=Path,required=True);args=parser.parse_args()
    if not 1<=args.workers<=24:raise ValueError('workers必须1..24')
    os.environ['CUDA_VISIBLE_DEVICES']='';os.environ.setdefault('OMP_NUM_THREADS','1');os.environ.setdefault('MKL_NUM_THREADS','1')
    args.out.mkdir(parents=True,exist_ok=False);started=time.time()
    sys.path.insert(0,str(args.source.resolve()/'src'))
    from kseo.serving_replay_data_audit import verify_index,expectations,file_sha
    binding,rows=verify_index(args.dataset_manifest,args.source_manifest,args.index_directory)
    manifest=json.loads(args.dataset_manifest.read_text());expected=expectations(rows);groups={}
    for ordinal,row in enumerate(rows):groups.setdefault(row['session'],[]).append(expected[ordinal])
    del expected,rows
    code=Path(sys.modules['kseo.serving_replay_data_audit'].__file__)
    import kseo.serving_messages as conversion
    import transformers,tokenizers
    environment=dict(python=sys.version,transformers=transformers.__version__,tokenizers=tokenizers.__version__,cuda_visible_devices=os.environ.get('CUDA_VISIBLE_DEVICES'),workers=args.workers)
    model=args.model.resolve();files=manifest['tokenizer_files']
    for name,expected_hash in files.items():
        p=(model/name).resolve()
        if not p.is_relative_to(model) or file_sha(p)!=expected_hash:raise ValueError('tokenizer身份不符')
    provenance=dict(**binding,tokenizer_files=files,adapter_sha256=file_sha(__file__),independent_auditor_sha256=file_sha(code),messages_conversion_sha256=file_sha(conversion.__file__),environment=environment,kind='independent_full_cpu_tokenizer_audit_not_model_measurement')
    (args.out/'audit_start.json').write_text(json.dumps(provenance,ensure_ascii=False,indent=2)+'\n')
    proof=[];done=0
    with ProcessPoolExecutor(max_workers=args.workers,mp_context=multiprocessing.get_context('spawn'),initializer=initialize,initargs=(str(args.source.resolve()),str(args.index_directory.resolve()/'requests.sqlite'),str(model),files)) as pool:
        futures=[pool.submit(session,job) for job in groups.items()]
        for future in as_completed(futures):
            result=future.result();proof.extend(result);done+=len(result)
            if done%200<len(result):
                (args.out/'progress.json').write_text(json.dumps(dict(verified=done,planned=binding['requests'],updated_at=time.time()))+'\n')
                print(json.dumps(dict(verified=done,planned=binding['requests'])),flush=True)
    proof.sort(key=lambda row:row['ordinal'])
    if len(proof)!=binding['requests'] or [r['ordinal'] for r in proof]!=list(range(binding['requests'])) or len({r['request_id'] for r in proof})!=binding['requests']:raise ValueError('审计覆盖不完整')
    path=args.out/'per_request_token_audit.jsonl'
    with path.open('x') as stream:
        for row in proof:stream.write(json.dumps(row,sort_keys=True,separators=(',',':'))+'\n')
    # Re-read independently after CPU processing to detect changed rows/source.
    final_binding,_=verify_index(args.dataset_manifest,args.source_manifest,args.index_directory)
    if final_binding!=binding:raise ValueError('审计期间数据变更')
    if file_sha(code)!=provenance['independent_auditor_sha256'] or file_sha(__file__)!=provenance['adapter_sha256'] or file_sha(conversion.__file__)!=provenance['messages_conversion_sha256']:raise ValueError('审计期间代码变更')
    for name,expected_hash in files.items():
        if file_sha(model/name)!=expected_hash:raise ValueError('审计期间tokenizer变更')
    certificate={**provenance,'passed':True,'verified_requests':len(proof),'per_request_audit_file':path.name,'per_request_audit_sha256':file_sha(path),'elapsed_seconds':time.time()-started,'model_performance_or_api_credit':False}
    (args.out/'dataset_audit.json').write_text(json.dumps(certificate,ensure_ascii=False,indent=2)+'\n');print(json.dumps(certificate,ensure_ascii=False),flush=True)
    return 0

if __name__=='__main__':raise SystemExit(main())
