"""CPU synthetic HTTP fixtures：只验证oracle分配/证据与拒绝路径，不启动模型或GPU。"""
import copy
import gzip
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('pair_oracle_adapter', ROOT / 'examples/adapters/serving_pair_oracle.py')
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


class PairOracleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run = self.root / 'run'
        self.trial = self.run / 'steps/search/group-0-baseline'
        self.out = self.trial / 'oracle'
        self.out.mkdir(parents=True)
        (self.trial/'deploy').mkdir()
        self.calls = [[], []]
        self.cached = [set(), set()]
        self.fail_at = None
        self.urls = []
        owner = self
        for number in range(2):
            class Handler(BaseHTTPRequestHandler):
                backend = number
                def do_POST(self):
                    payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    key = adapter.digest(payload)
                    owner.calls[self.backend].append((self.headers['X-Request-Id'], key))
                    if owner.fail_at == len(owner.calls[self.backend]):
                        self.send_response(500); self.end_headers(); self.wfile.write(b'{"fixture":"failed"}'); return
                    hit = max(0, len(payload['prompt'])-10) if key in owner.cached[self.backend] else 0
                    owner.cached[self.backend].add(key)
                    token = ' red' if payload['prompt'][0] % 2 == 0 else ' blue'
                    response = owner.response(payload, token, hit)
                    body = json.dumps(response).encode()
                    self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
                def log_message(self, *args):
                    pass
            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            thread = threading.Thread(target=lambda s=server: s.serve_forever(poll_interval=.01), daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            self.urls.append('http://127.0.0.1:' + str(server.server_port))
        self.rows = [dict(request_id='fixture-' + str(i), expected_first_token=' red' if i % 2 == 0 else ' blue',
            payload=dict(model='fixture-model', prompt=[i] * (10 if i < 4 else 8200), max_tokens=1)) for i in range(8)]
        self.dataset = self.root / 'data.jsonl.gz'
        with gzip.open(self.dataset, 'wt') as stream:
            stream.write(''.join(json.dumps(row) + '\n' for row in self.rows))
        self.control = self.root / 'control/result.json'
        self.control.parent.mkdir()
        records, evidence, samples = [], [], {}
        for item in self.rows:
            for phase in ['cold', 'warm']:
                key = item['request_id'] + '-' + phase
                response = self.response(item['payload'], item['expected_first_token'],
                    0 if phase=='cold' else max(0, len(item['payload']['prompt'])-10))
                rp, mp = self.control.parent / (key+'.json'), self.control.parent / (key+'.meta.json')
                adapter.save(rp, response)
                adapter.save(mp, dict(request_id=key, http_status=200, payload_sha256=adapter.digest(item['payload']), start_monotonic=0, end_monotonic=1))
                records.append(dict(request_id=key, response=rp.name, metadata=mp.name, input_tokens=len(item['payload']['prompt']), phase=phase))
                evidence.extend(dict(path=p.name, sha256=adapter.sha(p)) for p in [rp, mp])
                samples[key]=dict(token=item['expected_first_token'], logprob=-.1, top={item['expected_first_token']:-.1})
        adapter.save(self.control, dict(protocol='next-token-distribution-v1', kind='measured', records=records, raw_evidence=evidence, samples=samples))
        self.oracle = self.root / 'oracle.json'
        adapter.save(self.oracle, dict(dataset=str(self.dataset), dataset_sha256=adapter.sha(self.dataset), control=str(self.control),
            control_sha256=adapter.sha(self.control), max_abs_logprob_delta=.2, mean_abs_logprob_delta=.1,
            max_top1_mismatch_fraction=0, min_expected_fraction=1, min_unique_control_tokens=2))
        self.profile = self.root / 'platform.json'
        profile = dict(resources=dict(gpu_count=2, keys=['fixture-gpu-a','fixture-gpu-b']), backend=dict(argv=['fixture-only']),
            frontend=dict(base_url='http://127.0.0.1:9', gateway_config=dict(backends=dict(backends=[dict(id='instance-'+str(i), root_url=url) for i,url in enumerate(self.urls)]))))
        adapter.save(self.profile, profile)
        self.config = self.root / 'pair.json'
        adapter.save(self.config, dict(platform_config=str(self.profile), platform_sha256=adapter.sha(self.profile),
            oracle_contract=str(self.oracle), oracle_contract_sha256=adapter.sha(self.oracle),
            policy='frozen_sample_pair_assignment_v1', assignments={row['request_id']:'instance-'+str(i%2) for i,row in enumerate(self.rows)}))
        self.search = self.root / 'search.json'
        adapter.save(self.search, dict(candidates=[dict(id='baseline', platform_config=str(self.profile), platform_sha256=adapter.sha(self.profile),
            oracle_contract=str(self.oracle), oracle_contract_sha256=adapter.sha(self.oracle))]))
        self.task = dict(mode='measured', workflow='best', purpose='formal', acceptance_profile='serving_v1',
            inputs=dict(source_sha256='f'*64, image='fixture-image', model_revision='fixture-model-revision', workload_sha256='e'*64),
            resources=dict(keys=['fixture-gpu-a','fixture-gpu-b']), search_contract=str(self.search), assets={})
        self.refresh_assets()
        self.runtime = dict(deployment_id='fixture-deploy', endpoint='http://127.0.0.1:9/v1/completions', image='fixture-image',
            gpu_uuids=['fixture-gpu-a','fixture-gpu-b'], active_gpu_count=2,
            effective_config_sha256=adapter.digest(dict(backend=profile['backend'], frontend=profile['frontend'], runtime_patch_sha256=None, runtime_overlay_sha256=None)))
        self.refresh_identity()
        self.env = patch.dict(os.environ, {'KSEO_TASK_ROOT':str(self.root), 'KSEO_IDENTITY_PATH':str(self.out/'identity.json')})
        self.env.start()
        self.addCleanup(self.env.stop)

    def response(self, payload, token, hit):
        return dict(model='fixture-model', usage=dict(prompt_tokens=len(payload['prompt']), completion_tokens=1,
            prompt_tokens_details=dict(cached_tokens=hit)), choices=[dict(finish_reason='length', logprobs=dict(tokens=[token], token_logprobs=[-.1], top_logprobs=[{token:-.1}]))])

    def refresh_assets(self):
        self.task['assets']={p.name:dict(path=str(p), sha256=adapter.sha(p)) for p in [self.config,self.profile,self.oracle,self.dataset,self.control,self.search]}
        adapter.save(self.run/'task.json', self.task)

    def refresh_identity(self):
        self.identity = dict(run_id='fixture-run', workflow='best', contract_sha256=adapter.digest(self.task), **self.task['inputs'])
        adapter.save(self.run/'state.json', dict(run_id='fixture-run', workflow='best', contract_sha256=self.identity['contract_sha256']))
        adapter.save(self.trial/'deploy/result.json', dict(kind='measured', passed=True, identity=self.identity, runtime=self.runtime))
        adapter.save(self.run/'search_state.json', dict(trials=[dict(candidate_id='baseline', directory='steps/search/group-0-baseline', deployment=self.runtime)]))
        self.identity={**self.identity, 'role':'local-evaluator', 'trial_id':'group-0-baseline', 'deployment_id':self.runtime['deployment_id']}
        adapter.save(self.out/'identity.json',self.identity)

    def context(self):
        return adapter.prepare(self.config,self.run,self.out,self.identity,self.runtime['endpoint'])

    def capture(self):
        context=self.context()
        result=adapter.capture(context,self.out/'result.json')
        return context,result

    def change_result(self, mutate):
        path=self.out/'result.json';j=adapter.read(path);mutate(j);adapter.save(path,j)

    def test_original_raw_audit_and_both_instances_all_lengths_pass(self):
        context,result=self.capture()
        self.assertTrue(result['passed'])
        self.assertEqual((result['sample_pairs'],result['responses']),(8,16))
        self.assertEqual([len(c) for c in self.calls],[8,8])
        for backend,calls in enumerate(self.calls):
            for i in range(0,len(calls),2):self.assertEqual(calls[i][1],calls[i+1][1])
        self.assertTrue(adapter.audit(context,self.out/'result.json')['passed'])

    def test_original_raw_cannot_be_overwritten_or_retried(self):
        context,_=self.capture();counts=[len(c) for c in self.calls]
        with self.assertRaisesRegex(ValueError,'禁止覆盖'):
            adapter.capture(context,self.out/'result.json')
        self.assertEqual(counts,[len(c) for c in self.calls])

    def test_http_failure_keeps_raw_without_backend_fallback(self):
        self.fail_at=2
        with self.assertRaisesRegex(ValueError,'HTTP failed'):
            self.capture()
        self.assertEqual([len(c) for c in self.calls],[2,0])
        self.assertTrue((self.out/'pairs/000/fixture-0-warm.json').exists())
        self.assertFalse((self.out/'result.json').exists())

    def test_changed_frozen_config_is_rejected_before_http(self):
        self.config.write_text(self.config.read_text()+' ')
        with self.assertRaisesRegex(ValueError,'asset摘要'):
            self.context()
        self.assertEqual(self.calls,[[],[]])

    def test_synthetic_and_replay_task_are_rejected(self):
        for mode in ['synthetic','replay']:
            self.task['mode']=mode;adapter.save(self.run/'task.json',self.task)
            with self.assertRaisesRegex(ValueError,'measured'):
                self.context()

    def test_wrong_state_contract_or_run_identity_is_rejected(self):
        j=adapter.read(self.run/'state.json');j['contract_sha256']='forged';adapter.save(self.run/'state.json',j)
        with self.assertRaisesRegex(ValueError,'身份'):
            self.context()

    def test_wrong_oracle_role_or_trial_is_rejected(self):
        for field,value in [('role','candidate'),('trial_id','other-trial'),('source_sha256','forged')]:
            original=self.identity[field];self.identity[field]=value
            with self.assertRaisesRegex(ValueError,'身份|角色'):
                self.context()
            self.identity[field]=original

    def test_foreign_deployment_receipt_cannot_be_inherited(self):
        j=adapter.read(self.trial/'deploy/result.json');j['runtime']['deployment_id']='foreign';adapter.save(self.trial/'deploy/result.json',j)
        with self.assertRaisesRegex(ValueError,'部署'):
            self.context()

    def test_foreign_gpu_or_image_is_rejected(self):
        for field,value in [('gpu_uuids',['foreign-a','foreign-b']),('image','foreign-image')]:
            original=self.runtime[field];self.runtime[field]=value;self.refresh_identity()
            with self.assertRaisesRegex(ValueError,'GPU/镜像'):
                self.context()
            self.runtime[field]=original

    def test_effective_config_mismatch_is_rejected(self):
        self.runtime['effective_config_sha256']='a'*64;self.refresh_identity()
        with self.assertRaisesRegex(ValueError,'有效配置'):
            self.context()

    def test_missing_sample_assignment_is_rejected_before_http(self):
        j=adapter.read(self.config);j['assignments'].pop('fixture-7');adapter.save(self.config,j);self.refresh_assets();self.refresh_identity()
        with self.assertRaisesRegex(ValueError,'完整覆盖'):
            self.context()
        self.assertEqual(self.calls,[[],[]])

    def test_each_length_must_cover_all_instances(self):
        j=adapter.read(self.config)
        for i in range(4):j['assignments']['fixture-'+str(i)]='instance-0'
        adapter.save(self.config,j);self.refresh_assets();self.refresh_identity()
        with self.assertRaisesRegex(ValueError,'均衡覆盖'):
            self.context()

    def test_forged_capture_endpoint_is_rejected_even_with_new_hash(self):
        context,_=self.capture();j=adapter.read(self.out/'result.json');p=self.out/j['pair_bindings'][0]['capture_target_path'];t=adapter.read(p);t['endpoint']='http://127.0.0.1:1/v1/completions';adapter.save(p,t);j['pair_bindings'][0]['capture_target_sha256']=adapter.sha(p);adapter.save(self.out/'result.json',j)
        with self.assertRaisesRegex(ValueError,'实际采集目标'):
            adapter.audit(context,self.out/'result.json')

    def test_missing_or_duplicate_pair_cannot_preserve_pass(self):
        context,_=self.capture();j=adapter.read(self.out/'result.json');j['pair_bindings'][1]=j['pair_bindings'][0];adapter.save(self.out/'result.json',j)
        with self.assertRaisesRegex(ValueError,'分母'):
            adapter.audit(context,self.out/'result.json')

    def test_raw_digest_drift_is_rejected(self):
        context,_=self.capture();j=adapter.read(self.out/'result.json');p=self.out/j['records'][0]['response'];p.write_text(p.read_text()+' ')
        with self.assertRaisesRegex(ValueError,'raw integrity'):
            adapter.audit(context,self.out/'result.json')

    def test_wrong_response_model_is_rejected_after_original_schema_audit(self):
        context,_=self.capture();j=adapter.read(self.out/'result.json');name=j['records'][0]['response'];p=self.out/name;body=adapter.read(p);body['model']='foreign-model';adapter.save(p,body)
        next(x for x in j['raw_evidence'] if x['path']==name)['sha256']=adapter.sha(p);adapter.save(self.out/'result.json',j)
        with self.assertRaisesRegex(ValueError,'响应模型'):
            adapter.audit(context,self.out/'result.json')

    def test_green_aggregate_flag_cannot_override_raw_distribution_regression(self):
        context,_=self.capture();j=adapter.read(self.out/'result.json')
        for record in j['records']:
            name=record['response'];p=self.out/name;body=adapter.read(p);probs=body['choices'][0]['logprobs'];probs['token_logprobs']=[-.9];probs['top_logprobs']=[{probs['tokens'][0]:-.9}];adapter.save(p,body);next(x for x in j['raw_evidence'] if x['path']==name)['sha256']=adapter.sha(p)
        j['passed']=True;adapter.save(self.out/'result.json',j)
        result=adapter.audit(context,self.out/'result.json');self.assertFalse(result['passed']);self.assertIn('oracle_distribution_regression',result['original_oracle_audit']['issues'])

    def test_validation_deployment_can_be_reaudited_after_timing_redeploy(self):
        context,_=self.capture();j=adapter.read(self.run/'search_state.json');j['trials'][0]['validation_deployment']=self.runtime;j['trials'][0]['deployment']={**self.runtime,'deployment_id':'new-timing'};adapter.save(self.run/'search_state.json',j)
        self.assertTrue(adapter.audit(self.context(),self.out/'result.json')['passed'])

    def test_target_file_cannot_escape_oracle_directory(self):
        context,_=self.capture();j=adapter.read(self.out/'result.json');j['pair_bindings'][0]['capture_target_path']=str(self.config);adapter.save(self.out/'result.json',j)
        with self.assertRaisesRegex(ValueError,'越出'):
            adapter.audit(context,self.out/'result.json')


if __name__=='__main__':
    unittest.main()
