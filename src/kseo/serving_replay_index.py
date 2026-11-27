"""CPU数据索引：保留完整payload及源画像；tokenizer独立审计另行执行。"""
from __future__ import annotations
import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import time
import zlib


def sha(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):value.update(block)
    return value.hexdigest()


def canonical(value):return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()


def digest(value):return hashlib.sha256(canonical(value)).hexdigest()


def local(root,name):
    path=(root/name).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():raise ValueError('数据路径越界或不存在')
    return path


def source_rows(manifest_path):
    manifest=json.loads(manifest_path.read_text())
    path=local(manifest_path.parent,manifest['profile_file'])
    if sha(path)!=manifest['source_profile_sha256']:raise ValueError('源画像SHA不匹配')
    with gzip.open(path,'rt') as stream:rows=[json.loads(line) for line in stream]
    if len(rows)!=manifest['requests'] or len({r['id'] for r in rows})!=len(rows):raise ValueError('源画像请求数或唯一ID不匹配')
    previous=-1
    for row in rows:
        t=row['replay_offset_seconds']
        if type(t) not in (int,float) or not math.isfinite(t) or not 0<=t<10800 or t<previous:raise ValueError('源到达时间非法/非单调')
        previous=t
    return manifest,rows


def build(dataset_manifest,source_manifest,out):
    """新目录保留失败材料，拒绝覆盖；不声称验证目标token IDs。"""
    started=time.time();out.mkdir(exist_ok=False,parents=True)
    manifest=json.loads(dataset_manifest.read_text());source,rows=source_rows(source_manifest)
    if (manifest['schema']!='business_replay_target_payloads_v1'
            or manifest['source_profile_sha256']!=source['source_profile_sha256']
            or manifest['source_manifest_sha256']!=sha(source_manifest)
            or manifest['requests']!=len(rows) or manifest['source_requests']!=len(rows)):
        raise ValueError('目标与源画像绑定失败')
    if not manifest.get('shards') or len({s['file'] for s in manifest['shards']})!=len(manifest['shards']):raise ValueError('无shards或shard重复')
    index=out/'requests.sqlite';db=sqlite3.connect(index)
    db.execute('PRAGMA journal_mode=DELETE');db.execute('PRAGMA synchronous=FULL')
    db.execute('CREATE TABLE requests (ordinal INTEGER PRIMARY KEY,request_id TEXT NOT NULL UNIQUE,session TEXT NOT NULL,scheduled_seconds REAL NOT NULL,input_tokens INTEGER NOT NULL,output_budget INTEGER NOT NULL,payload_sha256 TEXT NOT NULL,prompt_sha256 TEXT NOT NULL,row_sha256 TEXT NOT NULL,body BLOB NOT NULL)')
    logical=hashlib.sha256();row_identity=hashlib.sha256();seen=set();n=rejects=0
    try:
        for part in manifest['shards']:
            path=local(dataset_manifest.parent,part['file'])
            if sha(path)!=part['sha256'] or path.stat().st_size!=part['bytes']:raise ValueError('shard摘要或长度不符')
            shard_n=0
            with gzip.open(path,'rb') as stream:
                for encoded in stream:
                    row=json.loads(encoded);expected={**rows[n],'ordinal':n} if n<len(rows) else None
                    if row.get('source_profile')!=expected or row.get('ordinal')!=n or row.get('request_id')!=rows[n]['id']:raise ValueError('源ID/顺序/完整画像不符')
                    key=row['request_id']
                    if key in seen:raise ValueError('重复ID')
                    seen.add(key)
                    payload=row['payload'];incoming=row['input_tokens'];budget=row['requested_output_budget']
                    if (type(incoming) is not int or incoming<=0 or type(budget) is not int or budget<=0
                            or payload.get('max_tokens')!=budget or digest(payload)!=row['payload_sha256']
                            or type(row.get('expected_context_rejection')) is not bool
                            or row['expected_context_rejection']!=(incoming+budget>262144)):
                        raise ValueError('payload/原预算/上下文声明不符')
                    # All bytes are preserved, not normalized or clipped for SQLite.
                    raw=encoded.rstrip(b'\n');raw_sha=hashlib.sha256(raw).hexdigest()
                    logical.update((key+':'+row['prompt_tokens_sha256']+':'+row['payload_sha256']+'\n').encode())
                    row_identity.update((str(n)+':'+raw_sha+'\n').encode())
                    db.execute('INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?)',(n,key,expected['session'],expected['replay_offset_seconds'],incoming,budget,row['payload_sha256'],row['prompt_tokens_sha256'],raw_sha,zlib.compress(raw,1)))
                    n+=1;shard_n+=1;rejects+=row['expected_context_rejection']
                    if n%200==0:db.commit()
            if shard_n!=part['requests']:raise ValueError('shard请求数不符')
        if (n!=len(rows) or logical.hexdigest()!=manifest['logical_identity_sha256']
                or rejects!=manifest['expected_context_rejections']):raise ValueError('完整数据覆盖/逻辑摘要不符')
        db.execute('CREATE INDEX session_order ON requests (session,ordinal)')
        metadata=dict(schema='replay_index_v1',kind='synthetic_payload_index_not_model_measurement',
            requests=n,sessions=len({r['session'] for r in rows}),native_context_length=262144,
            dataset_manifest_sha256=sha(dataset_manifest),source_manifest_sha256=sha(source_manifest),
            source_profile_sha256=source['source_profile_sha256'],logical_identity_sha256=logical.hexdigest(),
            complete_rows_sha256=row_identity.hexdigest(),expected_context_rejections=rejects,
            tokenizer_audit_status='pending_independent_full_audit',builder_sha256=sha(__file__))
        db.execute('CREATE TABLE metadata (value TEXT NOT NULL)');db.execute('INSERT INTO metadata VALUES (?)',(json.dumps(metadata,sort_keys=True),));db.commit()
    finally:db.close()
    receipt={**metadata,'index_sha256':sha(index),'index_file':index.name,'elapsed_seconds':time.time()-started,'structural_integrity_passed':True}
    (out/'index_receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n')
    return receipt


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--dataset-manifest',type=Path,required=True);parser.add_argument('--source-manifest',type=Path,required=True);parser.add_argument('--out',type=Path,required=True);args=parser.parse_args()
    print(json.dumps(build(args.dataset_manifest,args.source_manifest,args.out),ensure_ascii=False))
    return 0

if __name__=='__main__':raise SystemExit(main())
