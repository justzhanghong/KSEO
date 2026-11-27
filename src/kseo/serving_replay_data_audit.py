"""独立CPU全量审计：读取源画像、shards和SQLite，不导入生成/索引器。"""
from __future__ import annotations
from collections import defaultdict
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import statistics
import zlib


def file_sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def value_sha(value):return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def confined(root,name):
    p=(root/name).resolve()
    if not p.is_relative_to(root.resolve()) or not p.is_file():raise ValueError('数据路径必须在冻结目录内')
    return p


def read_only(path):return sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1',uri=True)


def verify_index(dataset_manifest,source_manifest,index_directory):
    """逐行比较真实shard字节与索引，不信任builder的通过状态。"""
    manifest=json.loads(dataset_manifest.read_text());source=json.loads(source_manifest.read_text())
    source_path=confined(source_manifest.parent,source['profile_file'])
    if file_sha(source_path)!=source['source_profile_sha256']:raise ValueError('源画像SHA')
    with gzip.open(source_path,'rt') as stream:source_rows=[json.loads(line) for line in stream]
    receipt=json.loads((index_directory/'index_receipt.json').read_text());index=confined(index_directory,receipt['index_file']);before=file_sha(index)
    if (receipt['index_sha256']!=before or receipt['dataset_manifest_sha256']!=file_sha(dataset_manifest)
            or receipt['source_manifest_sha256']!=file_sha(source_manifest)
            or manifest['source_manifest_sha256']!=file_sha(source_manifest)
            or manifest['source_profile_sha256']!=source['source_profile_sha256']
            or len(source_rows)!=source['requests'] or len(source_rows)!=manifest['requests']):raise ValueError('index/manifest/source绑定')
    expected_sessions={r['session'] for r in source_rows};logical=hashlib.sha256();whole_rows=hashlib.sha256();seen=set();n=0
    with closing(read_only(index)) as db:
        if db.execute('PRAGMA quick_check').fetchone()!=('ok',):raise ValueError('SQLite完整性')
        metadata=json.loads(db.execute('SELECT value FROM metadata').fetchone()[0])
        if any(metadata.get(k)!=receipt.get(k) for k in metadata):raise ValueError('SQLite metadata与收据不符')
        cursor=db.execute('SELECT ordinal,request_id,session,scheduled_seconds,input_tokens,output_budget,payload_sha256,prompt_sha256,row_sha256,body FROM requests ORDER BY ordinal')
        if not manifest.get('shards') or len({s['file'] for s in manifest['shards']})!=len(manifest['shards']):raise ValueError('shard覆盖')
        for part in manifest['shards']:
            path=confined(dataset_manifest.parent,part['file'])
            if file_sha(path)!=part['sha256'] or path.stat().st_size!=part['bytes']:raise ValueError('shard SHA/bytes')
            count=0
            with gzip.open(path,'rb') as stream:
                for line in stream:
                    raw=line.rstrip(b'\n');row=json.loads(raw);record=cursor.fetchone()
                    source_row={**source_rows[n],'ordinal':n} if n<len(source_rows) else None
                    if record is None or source_row is None or row.get('source_profile')!=source_row or row.get('ordinal')!=n or row.get('request_id')!=source_row['id']:raise ValueError('逐行源覆盖')
                    key=row['request_id'];payload=row['payload'];incoming=row['input_tokens'];budget=row['requested_output_budget']
                    row_hash=hashlib.sha256(raw).hexdigest()
                    expected=(n,key,source_row['session'],source_row['replay_offset_seconds'],incoming,budget,row['payload_sha256'],row['prompt_tokens_sha256'],row_hash)
                    if record[:9]!=expected or zlib.decompress(record[9])!=raw or key in seen:raise ValueError('SQLite字节/列/唯一ID')
                    if (type(incoming) is not int or incoming<=0 or type(budget) is not int or budget<=0
                            or type(payload.get('max_tokens')) is not int or payload.get('max_tokens')!=budget or value_sha(payload)!=row['payload_sha256']):raise ValueError('payload原预算/SHA')
                    seen.add(key);logical.update((key+':'+row['prompt_tokens_sha256']+':'+row['payload_sha256']+'\n').encode());whole_rows.update((str(n)+':'+row_hash+'\n').encode());n+=1;count+=1
            if count!=part['requests']:raise ValueError('shard行数')
        if cursor.fetchone() is not None:raise ValueError('SQLite多余行')
    if (n!=len(source_rows) or logical.hexdigest()!=manifest['logical_identity_sha256']
            or receipt['logical_identity_sha256']!=logical.hexdigest()
            or receipt['complete_rows_sha256']!=whole_rows.hexdigest()
            or receipt['requests']!=n or receipt['sessions']!=len(expected_sessions)
            or before!=file_sha(index)):raise ValueError('全量逻辑/索引变更')
    return dict(requests=n,sessions=len(expected_sessions),index_sha256=before,
        dataset_manifest_sha256=file_sha(dataset_manifest),source_manifest_sha256=file_sha(source_manifest),
        source_profile_sha256=source['source_profile_sha256'],logical_identity_sha256=logical.hexdigest(),
        complete_rows_sha256=whole_rows.hexdigest()),source_rows


def expectations(rows):
    """独立计算正数session/global中位数，不使用生成器计算结果。"""
    groups=defaultdict(list)
    for n,row in enumerate(rows):groups[row['session']].append({**row,'ordinal':n})
    global_medians={key:int(statistics.median([r[key] for r in rows if type(r.get(key)) is int and r[key]>0])) for key in ('source_input_tokens','source_output_tokens')}
    result={}
    for session,group in groups.items():
        medians={}
        for key in global_medians:
            values=sorted(r[key] for r in group if type(r.get(key)) is int and r[key]>0)
            medians[key]=int(statistics.median(values)) if values else global_medians[key]
        for row in group:
            result[row['ordinal']]=dict(source=row,input_median=medians['source_input_tokens'],output_median=medians['source_output_tokens'])
    return result


def audit_tokens(row,expected,tokens,minimum_tokens,previous_tokens,previous_id):
    """每行完整目标token IDs、预算及会话LCP，函数不调用生成器。"""
    source=expected['source'];payload=row['payload']
    if row['source_profile']!=source or row['ordinal']!=source['ordinal'] or row['request_id']!=source['id']:raise ValueError('源画像身份')
    if not isinstance(tokens,list) or not tokens or any(type(t) is not int or t<0 for t in tokens):raise ValueError('实际完整token IDs')
    def imputed(key):return type(source.get(key)) is not int or source[key]<=0
    wanted=expected['input_median'] if imputed('source_input_tokens') else source['source_input_tokens']
    output=expected['output_median'] if imputed('source_output_tokens') else source['source_output_tokens']
    original=source.get('source_requested_output_budget');thinking_budget=source.get('source_thinking_budget')
    budget=original if type(original) is int and original>0 else max(1,262144-wanted)
    if original is None and type(thinking_budget) is int and thinking_budget>=budget:budget=thinking_budget+1
    mode=source.get('source_thinking_mode');thinking={'type':mode if mode in ('enabled','disabled','adaptive') else 'enabled'}
    if thinking['type']!='disabled' and type(thinking_budget) is int and thinking_budget>0:thinking['budget_tokens']=thinking_budget
    effort=source.get('source_output_effort') or source.get('source_reasoning_effort');forwarded=effort in ('low','medium','high','max')
    expected_effort={'effort':effort} if forwarded else None
    common=0
    for left,right in zip(previous_tokens,tokens):
        if left!=right:break
        common+=1
    if type(minimum_tokens) is not int or minimum_tokens<=0:raise ValueError('模板最小输入必须为正整数')
    required=dict(input_tokens=max(wanted,minimum_tokens),desired_profile_input_tokens=wanted,
        source_input_imputed=imputed('source_input_tokens'),target_template_overhead_adjustment=max(0,minimum_tokens-wanted),
        desired_profile_output_tokens=output,source_output_imputed=imputed('source_output_tokens'),requested_output_budget=budget,
        source_budget_preserved=original is not None,previous_session_request=previous_id,
        actual_full_prompt_lcp_with_previous=common,expected_context_rejection=len(tokens)+budget>262144,
        source_adaptive_thinking_preserved=mode=='adaptive',source_effort=effort,source_effort_forwarded=forwarded)
    for key in ('input_tokens','desired_profile_input_tokens','target_template_overhead_adjustment','desired_profile_output_tokens','requested_output_budget','actual_full_prompt_lcp_with_previous'):
        if type(row.get(key)) is not int:raise ValueError('计数必须为整数: '+key)
    for key in ('source_input_imputed','source_output_imputed','source_budget_preserved','expected_context_rejection','source_adaptive_thinking_preserved','source_effort_forwarded'):
        if type(row.get(key)) is not bool:raise ValueError('状态必须为布尔值: '+key)
    mismatches={key:dict(observed=row.get(key),expected=value) for key,value in required.items() if row.get(key)!=value}
    if mismatches:raise ValueError('输入/预算/imputation/会话LCP声明不符: '+row['request_id']+' '+json.dumps(mismatches,sort_keys=True))
    if (type(minimum_tokens) is not int or minimum_tokens<=0 or len(tokens)!=row['input_tokens']
            or value_sha(tokens)!=row['prompt_tokens_sha256'] or value_sha(payload)!=row['payload_sha256']
            or type(payload.get('max_tokens')) is not int or payload.get('max_tokens')!=budget or payload.get('thinking')!=thinking
            or payload.get('output_config')!=expected_effort or payload.get('model')!='qwen35-awq'
            or payload.get('temperature')!=0.0 or payload.get('top_p')!=1.0 or payload.get('seed')!=17
            or not isinstance(payload.get('messages'),list) or len(payload['messages'])!=1
            or payload['messages'][0].get('role')!='user' or not isinstance(payload['messages'][0].get('content'),str)):
        raise ValueError('实际token/完整payload与冻结合成策略不符')
    if type(payload.get('thinking',{}).get('budget_tokens',1)) is not int:raise ValueError('thinking预算必须为整数')
    if len(tokens)+budget>262144 and row['expected_context_rejection'] is not True:raise ValueError('超限未标注')
    return dict(request_id=row['request_id'],ordinal=row['ordinal'],input_tokens=len(tokens),output_budget=budget,
                payload_sha256=row['payload_sha256'],prompt_tokens_sha256=row['prompt_tokens_sha256'],lcp=common)
