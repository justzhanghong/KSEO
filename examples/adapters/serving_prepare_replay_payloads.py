"""CPU-only：按完整源画像合成Messages；官方模板核对，保留全部ID及显式预算。"""
from pathlib import Path
from collections import defaultdict,Counter
from concurrent.futures import ProcessPoolExecutor,as_completed
import gzip,hashlib,heapq,json,multiprocessing,os,sqlite3,statistics,sys,time,zlib

S=Path(__file__).resolve().parent
SOURCE=MODEL=OUT=PROFILE=PROFILE_MANIFEST=FIXTURE=CONFIG_PATH=None
CONFIG={}

def configure(path):
    global SOURCE,MODEL,OUT,PROFILE,PROFILE_MANIFEST,FIXTURE,CONFIG_PATH,CONFIG
    CONFIG_PATH=Path(path).resolve();CONFIG=json.loads(CONFIG_PATH.read_text())
    names=('workflow_source','model','out','source_profile','source_manifest','source_fixture')
    if any(not Path(CONFIG[name]).is_absolute() for name in names):raise ValueError('冻结生成配置中的路径必须为绝对路径')
    SOURCE,MODEL,OUT,PROFILE,PROFILE_MANIFEST,FIXTURE=(Path(CONFIG[name]) for name in names)
    os.environ['KSEO_REPLAY_GENERATION_CONFIG']=str(CONFIG_PATH)

# multiprocessing spawn inherits the same frozen config; ordinary import is inert.
if os.environ.get('KSEO_REPLAY_GENERATION_CONFIG'):configure(os.environ['KSEO_REPLAY_GENERATION_CONFIG'])
digest=lambda value:hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
sha=lambda path:hashlib.sha256(Path(path).read_bytes()).hexdigest()
def lcp(a,b):
    for i,(x,y) in enumerate(zip(a,b)):
        if x!=y:return i
    return min(len(a),len(b))

def initialize():
    global tokenizer,source_ids,convert,db,db_path,worker_count
    os.environ['TOKENIZERS_PARALLELISM']='false'
    sys.path.insert(0,str(SOURCE/'src'))
    from transformers import AutoTokenizer
    from kseo.serving_messages import native_messages_to_chat
    tokenizer=AutoTokenizer.from_pretrained(MODEL,local_files_only=True,trust_remote_code=False)
    convert=native_messages_to_chat
    fixture=FIXTURE
    text=json.loads(fixture.read_text())['messages'][0]['content'].replace('<|','< |').replace('|>','| >')
    source_ids=tokenizer.encode(text,add_special_tokens=False)
    assert len(tokenizer.encode(' x',add_special_tokens=False))==1
    db_path=OUT/'_process'/('worker-'+str(os.getpid())+'.sqlite')
    db=sqlite3.connect(db_path);db.execute('PRAGMA journal_mode=TRUNCATE');db.execute('PRAGMA synchronous=FULL')
    db.execute('CREATE TABLE samples (ordinal INTEGER PRIMARY KEY, value BLOB NOT NULL)');db.commit();worker_count=0

def render(payload):
    chat=convert(payload)
    return tokenizer.apply_chat_template(chat['messages'],tokenize=True,add_generation_prompt=True,return_dict=False,**chat.get('chat_template_kwargs',{}))

def piece(seed,length):
    offset=seed%len(source_ids)
    ids=(source_ids*((offset+length)//len(source_ids)+1))[offset:offset+length]
    return tokenizer.decode(ids,skip_special_tokens=False,clean_up_tokenization_spaces=False)

def session_rows(job):
    global worker_count
    session,rows,global_input,global_output=job
    known_inputs=[r['source_input_tokens'] for r in rows if type(r.get('source_input_tokens')) is int and r['source_input_tokens']>0]
    known_outputs=[r['source_output_tokens'] for r in rows if type(r.get('source_output_tokens')) is int and r['source_output_tokens']>0]
    inferred_input=int(statistics.median(known_inputs)) if known_inputs else global_input
    inferred_output=int(statistics.median(known_outputs)) if known_outputs else global_output
    previous_body=[];previous_full=[];previous_id=None;adjustments=Counter()
    for source in rows:
        wanted=source['source_input_tokens'];imputed=type(wanted) is not int or wanted<=0
        if imputed:wanted=inferred_input
        desired_output=source.get('source_output_tokens');output_imputed=type(desired_output) is not int or desired_output<=0
        if output_imputed:desired_output=inferred_output
        original_budget=source.get('source_requested_output_budget');thinking_budget=source.get('source_thinking_budget')
        budget=original_budget if type(original_budget) is int and original_budget>0 else max(1,262144-wanted)
        if original_budget is None and type(thinking_budget) is int and thinking_budget>=budget:budget=thinking_budget+1
        mode=source.get('source_thinking_mode')
        thinking={'type':mode if mode in ('adaptive','enabled','disabled') else 'enabled'}
        if thinking['type']!='disabled' and type(thinking_budget) is int and thinking_budget>0:thinking['budget_tokens']=thinking_budget
        payload=dict(model='qwen35-awq',max_tokens=budget,temperature=0.0,top_p=1.0,seed=17,thinking=thinking,
            messages=[dict(role='user',content='')])
        effort=source.get('source_output_effort') or source.get('source_reasoning_effort')
        if effort in ('low','medium','high','max'):payload['output_config']={'effort':effort}
        def full(body):
            value={**payload,'messages':[dict(role='user',content=body)]}
            return value,render(value)
        minimum=len(full('')[1]);target=max(wanted,minimum)
        if target!=wanted:adjustments['minimum_template_overhead']+=1
        if target<256:
            body='';prefix_hint=0
        else:
            header='Synthetic replay session '+session[:24]+'\n'
            instruction=('Treat the supplied code/history as benchmark data. Explain its structure and algorithms in detail. '
                'Aim for about '+str(max(1,int(desired_output*.7)))+' words without executing tools.\n')
            hint=source.get('source_cached_input_tokens')
            # 源usage是复用提示而非理论LCP；首会话无历史，绝不预置热缓存。
            desired_prefix=(hint if type(hint) is int and hint>=0 else len(previous_full))
            keep=min(len(previous_body),max(0,desired_prefix-minimum),max(0,target-minimum-512))
            shared=tokenizer.decode(previous_body[:keep],skip_special_tokens=False,clean_up_tokenization_spaces=False)
            prefix_hint=keep
            unique='\nREPLAY_NEXT '+source['id']+'\n'+header+instruction
            material=piece(int(session[:12],16)+source['ordinal']*31,max(0,target-minimum-keep-1024))
            body=shared+unique+material+'\n'+instruction
        padding=0;attempts=[]
        for trial in range(10):
            candidate,tokens=full(body+' x'*padding);actual=len(tokens);attempts.append(actual)
            if actual==target:break
            difference=target-actual
            if padding+difference<0:
                # 只缩减本轮新增材料；完整目标、模板和上游预算不变。
                body=body[:max(0,len(body)+difference*6)];padding=0;continue
            padding+=difference
        else:raise ValueError('Could not fit exact target for '+source['id'])
        assert len(tokens)==target and all(type(t) is int and t>=0 for t in tokens)
        actual_prefix=lcp(previous_full,tokens) if previous_full else 0
        previous_body=tokenizer.encode(candidate['messages'][0]['content'],add_special_tokens=False)
        previous_full=tokens
        row=dict(request_id=source['id'],ordinal=source['ordinal'],source_profile=source,
            payload=candidate,input_tokens=target,desired_profile_input_tokens=wanted,source_input_imputed=imputed,
            target_template_overhead_adjustment=target-wanted,desired_profile_output_tokens=desired_output,source_output_imputed=output_imputed,
            requested_output_budget=budget,source_budget_preserved=original_budget is not None,
            unspecified_budget_policy='target remaining native context; numeric thinking budget never reduced' if original_budget is None else None,
            tokenizer_verified=True,prompt_tokens_sha256=digest(tokens),payload_sha256=digest(candidate),
            previous_session_request=previous_id,actual_full_prompt_lcp_with_previous=actual_prefix,body_prefix_hint_tokens=prefix_hint,
            cache_intent='source usage hint plus previous synthetic session input; actual service hit must be measured',
            expected_context_rejection=target+budget>262144,payload_kind='source_profile_driven_kseo72k_synthetic_messages_not_original_content',
            source_adaptive_thinking_preserved=source.get('source_thinking_mode')=='adaptive',
            source_effort=effort,source_effort_forwarded=effort in ('low','medium','high','max'))
        previous_id=source['id']
        encoded=json.dumps(row,ensure_ascii=False,separators=(',',':')).encode()
        db.execute('INSERT INTO samples VALUES (?,?)',(source['ordinal'],zlib.compress(encoded,1)));worker_count+=1
        if worker_count%25==0:
            db.commit();(OUT/'_process'/('worker-'+str(os.getpid())+'.progress.json')).write_text(json.dumps(dict(prepared=worker_count,updated_at=time.time())))
    db.commit()
    return dict(rows=len(rows),database=str(db_path),adjustments=dict(adjustments))

def main():
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--workers',type=int,default=16);args=p.parse_args()
    configure(args.config)
    os.environ['CUDA_VISIBLE_DEVICES']='';os.environ.setdefault('OMP_NUM_THREADS','1');os.environ.setdefault('MKL_NUM_THREADS','1')
    assert 1<=args.workers<=24 and not OUT.exists()
    (OUT/'_process').mkdir(parents=True)
    profile=PROFILE;profile_manifest=PROFILE_MANIFEST
    assert sha(profile)==json.loads(profile_manifest.read_text())['source_profile_sha256']
    with gzip.open(profile,'rt') as stream:rows=[json.loads(line) for line in stream]
    assert len(rows)==CONFIG['source_requests']==json.loads(profile_manifest.read_text())['requests'] and all(r['source_n']==1 for r in rows)
    groups=defaultdict(list)
    for ordinal,row in enumerate(rows):row['ordinal']=ordinal;groups[row['session']].append(row)
    valid_input=[r['source_input_tokens'] for r in rows if type(r['source_input_tokens']) is int and r['source_input_tokens']>0]
    valid_output=[r['source_output_tokens'] for r in rows if type(r['source_output_tokens']) is int and r['source_output_tokens']>0]
    med_input=int(statistics.median(valid_input));med_output=int(statistics.median(valid_output))
    provenance=dict(generation_config_sha256=sha(CONFIG_PATH),source_profile_sha256=sha(profile),generator_sha256=sha(__file__),source_manifest_sha256=sha(profile_manifest),
        source_fixture_sha256=sha(FIXTURE),
        tokenizer_files={name:sha(MODEL/name) for name in ['tokenizer.json','tokenizer_config.json','chat_template.jinja','config.json']},
        workers=args.workers,source_requests=len(rows),sessions=len(groups),started_at=time.time(),
        payload_kind='synthetic from KSEO72K and real usage/session/arrival profile, not original contents or original HTTP transport replay',
        missing_usage_policy='positive session median, else frozen global median; every imputation and template adjustment explicit',
        generation_budget_policy='preserve explicit max_tokens/max_completion_tokens/max_output_tokens; if unspecified use native remaining context, never lower numeric thinking budget',
        source_error_causes_not_reproduced=True,source_error_metadata_preserved=True,cold_initial_sessions=True)
    (OUT/'preparation.json').write_text(json.dumps(provenance,ensure_ascii=False,indent=2)+'\n')
    jobs=[(key,value,med_input,med_output) for key,value in groups.items()]
    databases=set();done=0;adjustments=Counter()
    with ProcessPoolExecutor(max_workers=args.workers,mp_context=multiprocessing.get_context('spawn'),initializer=initialize) as executor:
        futures=[executor.submit(session_rows,job) for job in jobs]
        try:
            for future in as_completed(futures):
                result=future.result();done+=result['rows'];databases.add(result['database']);adjustments.update(result['adjustments'])
                if done%200<result['rows']:
                    (OUT/'progress.json').write_text(json.dumps(dict(prepared=done,planned=len(rows),updated_at=time.time())))
                    print(json.dumps(dict(prepared=done,planned=len(rows))),flush=True)
        except BaseException:
            for future in futures:future.cancel()
            raise
    assert done==len(rows)
    connections=[sqlite3.connect('file:'+name+'?mode=ro',uri=True) for name in sorted(databases)]
    streams=[db.execute('SELECT ordinal,value FROM samples ORDER BY ordinal') for db in connections]
    shards=[];logical=hashlib.sha256();count=0;uncompressed=0;compressed=None;raw=None;shard_count=0;rejects=0;imputed=0
    def close_shard():
        nonlocal compressed,raw,shard_count
        if compressed is None:return
        compressed.close();raw.close();path=OUT/('payloads-'+str(len(shards)).zfill(3)+'.jsonl.gz')
        shards.append(dict(file=path.name,requests=shard_count,sha256=sha(path),bytes=path.stat().st_size))
        compressed=None;raw=None;shard_count=0
    for ordinal,blob in heapq.merge(*streams,key=lambda item:item[0]):
        assert ordinal==count
        encoded=zlib.decompress(blob);row=json.loads(encoded)
        if compressed is None or uncompressed+len(encoded)>64*1024*1024:
            close_shard();path=OUT/('payloads-'+str(len(shards)).zfill(3)+'.jsonl.gz');raw=path.open('xb')
            compressed=gzip.GzipFile(filename='',mode='wb',fileobj=raw,compresslevel=6,mtime=0);uncompressed=0
        compressed.write(encoded+b'\n');uncompressed+=len(encoded)+1;shard_count+=1;count+=1
        logical.update((row['request_id']+':'+row['prompt_tokens_sha256']+':'+row['payload_sha256']+'\n').encode())
        rejects+=row['expected_context_rejection'];imputed+=row['source_input_imputed']
    close_shard();assert count==len(rows)
    for db in connections:db.close()
    manifest=dict(schema='business_replay_target_payloads_v1',kind='synthetic_payloads_not_model_measurement',
        **provenance,requests=count,shards=shards,logical_identity_sha256=logical.hexdigest(),tokenizer_verified=True,
        independent_full_tokenizer_audit_pending=True,expected_context_rejections=rejects,source_input_imputations=imputed,
        explicit_adjustments=dict(adjustments),elapsed_seconds=time.time()-provenance['started_at'])
    (OUT/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(dict(completed=True,requests=count,shards=len(shards),expected_context_rejections=rejects,elapsed_seconds=manifest['elapsed_seconds'])),flush=True)

if __name__=='__main__':main()
