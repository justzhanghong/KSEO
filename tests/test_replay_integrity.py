"""手写CPU synthetic fixtures；token IDs是假数据，禁止作为Qwen验收结果。"""
from contextlib import closing
import copy
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from kseo import serving_replay_index as builder
from kseo import serving_replay_data_audit as audit


def fixture(root):
    source=[]
    for n,(session,incoming,output,budget,mode,thinking,effort) in enumerate([
            ('s1',6,2,4,'disabled',None,None),('s1',7,3,4,'adaptive',2,'max'),
            ('s1',None,None,None,'enabled',300000,None),('s2',1,None,4,'disabled',None,None)]):
        source.append(dict(id='r'+str(n),session=session,replay_offset_seconds=n*.5,source_input_tokens=incoming,
            source_output_tokens=output,source_requested_output_budget=budget,source_thinking_mode=mode,
            source_thinking_budget=thinking,source_output_effort=effort,source_reasoning_effort=None,source_error=n==2))
    profile=root/'source.jsonl.gz'
    with gzip.open(profile,'wt') as f:
        for r in source:f.write(json.dumps(r)+'\n')
    src_manifest=root/'source-manifest.json';src_manifest.write_text(json.dumps(dict(profile_file=profile.name,source_profile_sha256=audit.file_sha(profile),requests=4)))
    ids=[[10,11,12,13,14,15],[10,11,99,98,97,96,95],[10,21,22,23,24,25],[7,8,9]]
    rows=[]
    for n,(incoming,budget,wanted,output,imputed_input,imputed_output,adjustment,lcp,prev) in enumerate([
            (6,4,6,2,False,False,0,0,None),(7,4,7,3,False,False,0,2,'r0'),
            (6,300001,6,2,True,True,0,1,'r1'),(3,4,1,2,False,True,2,0,None)]):
        thinking=[dict(type='disabled'),dict(type='adaptive',budget_tokens=2),dict(type='enabled',budget_tokens=300000),dict(type='disabled')][n]
        payload=dict(model='qwen35-awq',max_tokens=budget,temperature=0.0,top_p=1.0,seed=17,thinking=thinking,messages=[dict(role='user',content='fixture '+str(n))])
        if n==1:payload['output_config']=dict(effort='max')
        rows.append(dict(request_id=source[n]['id'],ordinal=n,source_profile={**source[n],'ordinal':n},payload=payload,input_tokens=incoming,
            desired_profile_input_tokens=wanted,desired_profile_output_tokens=output,source_input_imputed=imputed_input,
            source_output_imputed=imputed_output,target_template_overhead_adjustment=adjustment,requested_output_budget=budget,
            source_budget_preserved=n!=2,previous_session_request=prev,actual_full_prompt_lcp_with_previous=lcp,
            expected_context_rejection=n==2,source_adaptive_thinking_preserved=n==1,source_effort='max' if n==1 else None,
            source_effort_forwarded=n==1,payload_sha256=audit.value_sha(payload),prompt_tokens_sha256=audit.value_sha(ids[n])))
    shard=root/'payloads-000.jsonl.gz'
    with gzip.open(shard,'wt') as f:
        for r in rows:f.write(json.dumps(r,separators=(',',':'))+'\n')
    logical=hashlib.sha256(''.join(r['request_id']+':'+r['prompt_tokens_sha256']+':'+r['payload_sha256']+'\n' for r in rows).encode()).hexdigest()
    manifest=root/'manifest.json';manifest.write_text(json.dumps(dict(schema='business_replay_target_payloads_v1',source_profile_sha256=audit.file_sha(profile),
        source_manifest_sha256=audit.file_sha(src_manifest),requests=4,source_requests=4,expected_context_rejections=1,
        logical_identity_sha256=logical,shards=[dict(file=shard.name,bytes=shard.stat().st_size,sha256=audit.file_sha(shard),requests=4)])))
    return manifest,src_manifest,rows,ids,source


class IntegrityTests(unittest.TestCase):
    def test_complete_index_preserves_all_shard_bytes_and_exposes_pending_tokenizer(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);manifest,source,rows,_,_=fixture(root);out=root/'index';receipt=builder.build(manifest,source,out)
            self.assertEqual(receipt['tokenizer_audit_status'],'pending_independent_full_audit')
            proof,original=audit.verify_index(manifest,source,out)
            self.assertEqual((proof['requests'],proof['sessions']),(4,2));self.assertEqual(len(original),4)
            self.assertEqual(proof['index_sha256'],receipt['index_sha256'])
            with self.assertRaises(FileExistsError):builder.build(manifest,source,out)

    def test_independent_source_medians_and_template_adjustment_and_thinking_preserved(self):
        with tempfile.TemporaryDirectory() as t:
            _,_,rows,ids,source=fixture(Path(t));expected=audit.expectations(source)
            for n,row in enumerate(rows):
                old=ids[n-1] if n in (1,2) else []
                proof=audit.audit_tokens(row,expected[n],ids[n],3,old,row['previous_session_request'])
                self.assertEqual(proof['request_id'],'r'+str(n))
            self.assertEqual(expected[2]['input_median'],6);self.assertEqual(expected[3]['output_median'],2)

    def test_independent_token_audit_rejects_forged_lengths_budgets_and_session_state(self):
        with tempfile.TemporaryDirectory() as t:
            _,_,rows,ids,source=fixture(Path(t));expected=audit.expectations(source)
            for mutation in ('budget','thinking','hash','lcp','previous','source','input','effort'):
                with self.subTest(mutation=mutation):
                    row=copy.deepcopy(rows[1])
                    if mutation=='budget':row['payload']['max_tokens']=2;row['payload_sha256']=audit.value_sha(row['payload'])
                    elif mutation=='thinking':row['payload']['thinking']['budget_tokens']=1;row['payload_sha256']=audit.value_sha(row['payload'])
                    elif mutation=='hash':row['prompt_tokens_sha256']='0'*64
                    elif mutation=='lcp':row['actual_full_prompt_lcp_with_previous']=3
                    elif mutation=='previous':row['previous_session_request']=None
                    elif mutation=='source':row['source_profile']['source_error']=True
                    elif mutation=='input':row['input_tokens']=6
                    else:row['payload']['output_config']['effort']='low';row['payload_sha256']=audit.value_sha(row['payload'])
                    with self.assertRaises(ValueError):audit.audit_tokens(row,expected[1],ids[1],3,ids[0],'r0')

    def test_builder_rejects_shard_corruption_or_source_binding(self):
        for mutation in ('shard','source','count','escape'):
            with self.subTest(mutation=mutation),tempfile.TemporaryDirectory() as t:
                root=Path(t);manifest,source,*_=fixture(root);m=json.loads(manifest.read_text())
                if mutation=='shard':(root/m['shards'][0]['file']).write_bytes(b'bad')
                elif mutation=='source':m['source_profile_sha256']='0'*64
                elif mutation=='count':m['requests']=3
                else:m['shards'][0]['file']='../outside.gz'
                manifest.write_text(json.dumps(m))
                with self.assertRaises(ValueError):builder.build(manifest,source,root/'index')
                self.assertFalse((root/'index/index_receipt.json').exists())

    def test_evaluator_rejects_changed_index_even_with_builder_pass_flag(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);manifest,source,*_=fixture(root);out=root/'index';builder.build(manifest,source,out)
            with closing(sqlite3.connect(out/'requests.sqlite')) as db:db.execute('UPDATE requests SET output_budget=1 WHERE ordinal=0');db.commit()
            with self.assertRaises(ValueError):audit.verify_index(manifest,source,out)

    def test_auditor_releases_read_only_handle_on_success_and_metadata_failure(self):
        from unittest.mock import patch
        for broken in (False,True):
            with self.subTest(broken=broken),tempfile.TemporaryDirectory() as t:
                root=Path(t);manifest,source,*_=fixture(root);out=root/'index';builder.build(manifest,source,out)
                if broken:
                    p=out/'index_receipt.json';value=json.loads(p.read_text());value['sessions']+=1;p.write_text(json.dumps(value))
                opened=[];original=audit.read_only
                def connect(path):
                    db=original(path);opened.append(db);return db
                try:
                    with patch.object(audit,'read_only',side_effect=connect):
                        if broken:
                            with self.assertRaises(ValueError):audit.verify_index(manifest,source,out)
                        else:audit.verify_index(manifest,source,out)
                    self.assertTrue(opened)
                    for db in opened:
                        with self.assertRaises(sqlite3.ProgrammingError):db.execute('SELECT 1')
                finally:
                    for db in opened:db.close()

    def test_cpu_tokenizer_worker_releases_index_when_initializer_fails(self):
        import importlib.util,sys
        from types import SimpleNamespace
        from unittest.mock import Mock,patch
        repo=Path(__file__).resolve().parents[1]
        spec=importlib.util.spec_from_file_location('cpu_audit_fixture',repo/'examples/adapters/serving_audit_replay_tokenizer.py')
        adapter=importlib.util.module_from_spec(spec);spec.loader.exec_module(adapter)
        fake=SimpleNamespace(AutoTokenizer=SimpleNamespace(from_pretrained=Mock(side_effect=RuntimeError('synthetic tokenizer init failure'))))
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);manifest,source,*_=fixture(root);out=root/'index';builder.build(manifest,source,out)
            before=list(sys.path)
            try:
                with patch.dict(sys.modules,transformers=fake):
                    with self.assertRaisesRegex(RuntimeError,'synthetic tokenizer'):adapter.initialize(str(repo),str(out/'requests.sqlite'),'unused',{})
                with self.assertRaises(sqlite3.ProgrammingError):adapter.db.execute('SELECT 1')
                self.assertFalse(adapter.db_finalizer.still_active())
            finally:
                sys.path[:]=before
                if hasattr(adapter,'db'):adapter.db.close()

if __name__=='__main__':unittest.main()
