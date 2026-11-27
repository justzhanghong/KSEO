import gzip,json,tempfile,unittest
from pathlib import Path
from kseo.serving_execution_policy import validate_representatives
from kseo.util import KSEOError,file_digest

class ExecutionPolicyTests(unittest.TestCase):
    def validate(self,root,n=98314,declared=None):
        p=root/'payload.gz'
        with gzip.open(p,'wt') as f:
            f.write(json.dumps(dict(input_tokens=n if declared is None else declared,payload=dict(prompt=[1]*n)))+'\n')
        case=dict(id='96k',body_tokens=98304,capability='SUPPORTED',requests=1,file=p.name,sha256=file_digest(p))
        config=dict(execution_phase='optimization',max_input_tokens=100000,final_selection=dict(case_id='96k'))
        return config,case
    def test_actual_full_input_including_template_is_bounded(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);cfg,case=self.validate(root)
            validate_representatives(cfg,[case],root)
            cfg,case=self.validate(root,100000);validate_representatives(cfg,[case],root)
            cfg,case=self.validate(root,100001)
            with self.assertRaises(KSEOError):validate_representatives(cfg,[case],root)
    def test_body_or_declared_length_cannot_hide_long_payload(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);cfg,case=self.validate(root,100001,98304)
            with self.assertRaises(KSEOError):validate_representatives(cfg,[case],root)
    def test_selection_must_use_measured_optimization_case(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);cfg,case=self.validate(root);cfg['final_selection']['case_id']='128k'
            with self.assertRaises(KSEOError):validate_representatives(cfg,[case],root)
    def test_legacy_contract_keeps_original_coverage(self):
        with self.assertRaises(KSEOError):validate_representatives({},[dict(capability='SUPPORTED',body_tokens=65536)],Path('.'))
        validate_representatives({},[dict(capability='SUPPORTED',body_tokens=n) for n in [65536,131072]],Path('.'))
