"""Synthetic CPU-only HTTP oracle: independent DP caches and no gate dilution."""
import copy,json,http.server,os,threading,unittest
from pathlib import Path
import test_serving_pair_oracle as baseline_fixture
from kseo.serving_oracle import capture,compare,functional_check
from kseo.serving_evaluator import audit_next_token_oracle
from kseo.serving_cache_probe import validate_response_counts

class NativeOracleTopologyTests(unittest.TestCase):
 def fixture(self):
  helper=baseline_fixture.PairOracleTests();helper.setUp();self.addCleanup(helper.doCleanups);self.fixture_helper=helper;self.calls=[];self.cached=[set(),set()];owner=self
  class Handler(http.server.BaseHTTPRequestHandler):
   def log_message(self,*args):pass
   def do_POST(self):
    payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])));index=len(owner.calls)%2;key=baseline_fixture.adapter.digest(payload);hit=max(0,len(payload['prompt'])-10) if key in owner.cached[index] else 0;owner.cached[index].add(key);owner.calls.append((copy.deepcopy(payload),index,hit));token=' red'if payload['prompt'][0]%2==0 else' blue';body=json.dumps(helper.response(payload,token,hit)).encode();self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
  server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();self.addCleanup(thread.join);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
  contract=baseline_fixture.adapter.read(helper.oracle);contract.update(cache_engine_count=2,samples=len(helper.rows),cold_warm_responses=2*len(helper.rows),priming_responses=len(helper.rows),total_responses=3*len(helper.rows));baseline_fixture.adapter.save(helper.oracle,contract)
  samples,records,evidence=capture(helper.dataset,helper.out,'http://127.0.0.1:'+str(server.server_port)+'/v1/completions',engine_count=2)
  result=dict(protocol='next-token-distribution-v1',kind='synthetic',passed=True,identity=helper.identity,records=records,raw_evidence=evidence)
  path=helper.out/'native-result.json';baseline_fixture.adapter.save(path,result);self.path=path;self.contract=contract;self.samples=samples
  return helper,contract
 def audit(self):return audit_next_token_oracle(self.path,self.fixture_helper.oracle,self.fixture_helper.identity)
 def mutate_responses(self,selector,delta):
  result=baseline_fixture.adapter.read(self.path)
  for record in result['records']:
   if selector(record):
    path=self.path.parent/record['response'];value=baseline_fixture.adapter.read(path);entry=value['choices'][0]['logprobs'];token=entry['tokens'][0];entry['token_logprobs'][0]+=delta;entry['top_logprobs'][0][token]+=delta;baseline_fixture.adapter.save(path,value)
    for evidence in result['raw_evidence']:
     if evidence['path']==record['response']:evidence['sha256']=baseline_fixture.adapter.sha(path)
  baseline_fixture.adapter.save(self.path,result)
 def test_real_http_round_robin_miss_then_hit_and_all_responses_independently_audited(self):
  helper,contract=self.fixture();self.assertEqual(len(self.calls),3*len(helper.rows));self.assertTrue(self.audit()['passed']);self.assertEqual(self.audit()['primary_samples'],2*len(helper.rows));self.assertEqual(self.audit()['priming_samples'],len(helper.rows))
  long=[entry for entry in self.calls if len(entry[0]['prompt'])>8192];self.assertTrue(long);self.assertEqual([entry[2] for entry in long[:3]],[0,0,8190]);self.assertTrue(all(entry[0]['max_tokens']==1 for entry in self.calls));self.assertTrue(compare(self.samples,baseline_fixture.adapter.read(helper.control)['samples'],contract)['passed'])
 def test_primary_mean_regression_not_diluted_by_good_priming_responses(self):
  self.fixture();self.mutate_responses(lambda r:r['phase']in('cold','warm'),.11);result=self.audit();self.assertFalse(result['passed']);self.assertIn('oracle_distribution_regression',result['issues']);self.assertNotIn('oracle_priming_distribution_regression',result['issues'])
 def test_bad_priming_mean_not_diluted_by_good_primary_responses(self):
  self.fixture();self.mutate_responses(lambda r:r['phase']=='warm-prime-1',.15);result=self.audit();self.assertFalse(result['passed']);self.assertIn('oracle_priming_distribution_regression',result['issues']);self.assertNotIn('oracle_distribution_regression',result['issues'])
 def test_unplanned_priming_or_missing_response_count_contract_cannot_pass(self):
  helper,contract=self.fixture();del contract['total_responses'];baseline_fixture.adapter.save(helper.oracle,contract)
  with self.assertRaises(ValueError):self.audit()
 def test_collector_primary_gate_and_functional_gate_are_not_diluted(self):
  helper,contract=self.fixture();controls=baseline_fixture.adapter.read(helper.control)['samples'];samples=copy.deepcopy(self.samples)
  for key,value in samples.items():
   if key.endswith(('-cold','-warm')):value['top'][value['token']]+=.11
  self.assertFalse(compare(samples,controls,contract)['passed']);self.assertTrue(all(item['passed'] for item in compare(samples,controls,contract)['priming']))
  samples=copy.deepcopy(self.samples);primary=[key for key in samples if key.endswith(('-cold','-warm'))]
  for key in primary[:4]:samples[key]['token']=' synthetic wrong'
  policy=dict(contract,min_expected_fraction=.8);self.assertFalse(functional_check(samples,helper.dataset,policy)['passed']);self.assertTrue(all(item['passed']for item in functional_check(samples,helper.dataset,policy)['priming']))
if __name__=='__main__':unittest.main(verbosity=2)
