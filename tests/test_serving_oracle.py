import gzip,json,tempfile,unittest
from pathlib import Path
from kseo.serving_oracle import observation,compare,functional_check
class OracleTests(unittest.TestCase):
 def body(self):return dict(usage=dict(prompt_tokens=100,completion_tokens=1,prompt_tokens_details=dict(cached_tokens=0)),choices=[dict(finish_reason='length',logprobs=dict(tokens=['A'],token_logprobs=[-.2],top_logprobs=[{'A':-.2,'B':-2.}]))])
 def test_actual_logprobs_and_unknown_cache(self):
  row=self.body();self.assertEqual(observation(json.dumps(row),100)['cache_read_tokens'],0);row['usage']['prompt_tokens_details']['cached_tokens']=None
  with self.assertRaises(ValueError):observation(json.dumps(row),100)
 def test_changed_distribution_rejected_without_accuracy_claim(self):
  control=observation(json.dumps(self.body()),100);limits=dict(max_abs_logprob_delta=.05,mean_abs_logprob_delta=.02,max_top1_mismatch_fraction=.1);self.assertTrue(compare({'a':control},{'a':control},limits)['passed']);changed={**control,'top':{'A':-.4,'B':-2.}};self.assertFalse(compare({'a':changed},{'a':control},limits)['passed']);self.assertFalse(compare({}, {'a':control},limits)['passed'])
 def test_context_dependent_control_rejects_constant_token(self):
  with tempfile.TemporaryDirectory() as tmp:
   path=Path(tmp)/'inputs.gz'
   with gzip.open(path,'wt') as stream:
    for i,token in enumerate([' blue',' green',' red']):stream.write(json.dumps(dict(request_id=str(i),expected_first_token=token))+'\n')
   samples={str(i)+'-'+phase:dict(token=token) for i,token in enumerate([' blue',' green',' red']) for phase in ('cold','warm')}
   limits=dict(min_expected_fraction=.9,min_unique_control_tokens=3)
   self.assertTrue(functional_check(samples,path,limits,True)['passed'])
   self.assertFalse(functional_check({key:dict(token='Thinking') for key in samples},path,limits,True)['passed'])
if __name__=='__main__':unittest.main()
