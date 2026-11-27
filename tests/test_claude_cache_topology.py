"""CPU synthetic evidence only; does not launch Claude or a model."""
import copy,importlib.util,unittest
from pathlib import Path
path=Path(__file__).resolve().parents[1]/'examples/adapters/serving_audit_claude.py'
spec=importlib.util.spec_from_file_location('claude_cache_audit',path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class ClaudeCacheTopologyTests(unittest.TestCase):
 def values(self):
  names=['cold','warm-prime-1','warm','control'];values={name:dict(answer='OK',requests=[dict(system='control' if name=='control' else'shared')],deltas=[dict(kseo_backend_usage=dict(prompt_tokens=2048),usage=dict(cache_read_input_tokens=512 if name=='warm' else 0),kseo_cache_profile='vllm_prefix_creation_v1')])for name in names};return names,values
 def test_all_priming_responses_and_original512_token_gain_required(self):
  names,values=self.values();checks,usage=m.cache_checks(values,dict(expected='OK'),names);self.assertTrue(all(checks.values()));self.assertEqual(len(usage),4)
  values['warm']['deltas'][0]['usage']['cache_read_input_tokens']=511;values['warm-prime-1']['deltas'][0]['usage']['cache_read_input_tokens']=1800;checks,_=m.cache_checks(values,dict(expected='OK'),names);self.assertFalse(checks['warm_reuses_shared_prefix'])
 def test_bad_priming_answer_usage_or_prefix_cannot_be_ignored(self):
  for field in ['answer','usage','prefix']:
   names,values=self.values()
   if field=='answer':values['warm-prime-1']['answer']='WRONG'
   elif field=='usage':values['warm-prime-1']['deltas']=[]
   else:values['warm-prime-1']['requests'][0]['system']='changed'
   checks,_=m.cache_checks(values,dict(expected='OK'),names);self.assertFalse(all(checks.values()),field)
 def test_legacy_three_phases_keep_original_semantics(self):
  names,values=self.values();names.remove('warm-prime-1');del values['warm-prime-1'];checks,_=m.cache_checks(values,dict(expected='OK'),names);self.assertTrue(all(checks.values()))
if __name__=='__main__':unittest.main(verbosity=2)
