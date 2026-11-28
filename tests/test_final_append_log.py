"""辅助日志协议CPU回归；不赋予新模型实测或PDF验收信用。"""
from pathlib import Path
import copy,hashlib,importlib.util,tempfile,unittest
ROOT=Path(__file__).resolve().parents[1];path=ROOT/'examples/adapters/serving_final_report_consumer.py'
spec=importlib.util.spec_from_file_location('prefix_consumer_under_test',path);consumer=importlib.util.module_from_spec(spec);spec.loader.exec_module(consumer)
class Tests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
  self.name='steps/cache_start-case/selected-platform/native_dp_model_service_requests.jsonl';self.log=self.root/self.name;self.log.parent.mkdir(parents=True);self.before=b'{"id":1}\n';self.log.write_bytes(self.before)
  raw=self.root/'benchmark/case/requests.jsonl';raw.parent.mkdir(parents=True);raw.write_text('original actual-request fixture')
  self.original=dict(case_kind='benchmark',case_id='case',statistics=dict(success=80),evidence={self.name:consumer.evidence.sha(self.log),str(raw.relative_to(self.root)):consumer.evidence.sha(raw)})
 def check(self,fresh=None):return consumer.verify_case_evidence(self.original,fresh or copy.deepcopy(self.original),self.root,self.root/'prefixes')
 def test_unchanged_evidence_needs_no_prefix_exception(self):self.assertEqual(self.check(),[])
 def test_append_preserves_original_bytes_and_stable_provenance(self):
  self.log.write_bytes(self.before+b'{"id":2}\n');first=self.check();self.assertEqual(Path(first[0]['original']['prefix']['path']).read_bytes(),self.before)
  self.log.write_bytes(self.log.read_bytes()+b'{"id":3}\n');self.assertEqual(self.check(),first)
 def test_fresh_reaudit_may_observe_a_later_exact_prefix_only(self):
  self.log.write_bytes(self.before+b'{"id":2}\n');fresh=copy.deepcopy(self.original);fresh['evidence'][self.name]=consumer.evidence.sha(self.log);self.log.write_bytes(self.log.read_bytes()+b'{"id":3}\n');rows=self.check(fresh)
  self.assertGreater(rows[0]['independent']['bytes'],rows[0]['original']['bytes'])
 def test_rewritten_original_byte_and_unrelated_file_changes_are_rejected(self):
  self.log.write_bytes(b'{"id":9}\n{"id":2}\n')
  with self.assertRaises(AssertionError):self.check()
  self.log.write_bytes(self.before);(self.root/'benchmark/case/requests.jsonl').write_text('changed raw')
  with self.assertRaisesRegex(AssertionError,'Non-auxiliary'):self.check()
 def test_wrong_case_stability_and_numeric_change_cannot_use_append_exception(self):
  self.log.write_bytes(self.before+b'{"id":2}\n')
  for key,value in [('case_id','another'),('case_kind','stability')]:
   old=self.original[key];self.original[key]=value
   with self.assertRaises(AssertionError):self.check()
   self.original[key]=old
  changed=copy.deepcopy(self.original);changed['statistics']['success']=79
  with self.assertRaisesRegex(AssertionError,'recomputation'):self.check(changed)
 def test_missing_extra_evidence_or_symlink_is_rejected(self):
  fresh=copy.deepcopy(self.original);fresh['evidence'].pop(self.name)
  with self.assertRaises(AssertionError):self.check(fresh)
  original=self.log.read_bytes();self.log.unlink();target=self.root/'other';target.write_bytes(original);self.log.symlink_to(target)
  with self.assertRaises(AssertionError):self.check()
if __name__=='__main__':unittest.main()
