import hashlib,importlib.util,json,tempfile,unittest
from pathlib import Path
p=Path(__file__).parents[1]/'examples/adapters/serving_patch_usage.py';spec=importlib.util.spec_from_file_location('usage_patch',p);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
class PatchTests(unittest.TestCase):
    def test_known_zero_retained_but_unknown_none_not_synthesized(self):
        text='if self.enable_prompt_tokens_details and final_res.num_cached_tokens:\n    emit(final_res.num_cached_tokens)\n';changed,n=module.patch(text);self.assertEqual(n,1);self.assertIn('final_res.num_cached_tokens is not None:',changed)
        class Value:pass
        for cached in (0,12,None):
            instance=Value();instance.enable_prompt_tokens_details=True;result=Value();result.num_cached_tokens=cached;calls=[]
            exec(changed,dict(self=instance,final_res=result,emit=calls.append))
            self.assertEqual(calls,[] if cached is None else [cached])
        self.assertEqual(module.patch(changed),(changed,0))
class RuntimeIdentityTests(unittest.TestCase):
    def test_same_size_runtime_source_drift_rejected(self):
        source=Path(__file__).parents[1]/'examples/adapters/serving_verify_model.py'
        spec=importlib.util.spec_from_file_location('runtime_verify',source);verify=importlib.util.module_from_spec(spec);spec.loader.exec_module(verify)
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);path=root/'serving.py';path.write_text('known-zero');manifest=dict(changed_files=[dict(path='serving.py',after_sha256=hashlib.sha256(path.read_bytes()).hexdigest())])
            self.assertTrue(verify.verify_patch(manifest,root)['passed']);path.write_text('wrong-zero');self.assertFalse(verify.verify_patch(manifest,root)['passed'])
    def test_installed_runtime_binary_same_size_change_rejected(self):
        source=Path(__file__).parents[1]/'examples/adapters/serving_verify_model.py'
        spec=importlib.util.spec_from_file_location('runtime_inventory_verify',source);verify=importlib.util.module_from_spec(spec);spec.loader.exec_module(verify)
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);path=root/'native.so';path.write_bytes(b'original-runtime')
            manifest=dict(resolved_path=str(root),files=[dict(path='native.so',bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest())])
            self.assertTrue(verify.verify(manifest)['passed']);path.write_bytes(b'modified-runtime')
            self.assertFalse(verify.verify(manifest)['passed'])
class MultilinePatchTests(unittest.TestCase):
    def test_nonstream_guard_preserves_actual_zero_and_none(self):
        original='if (\n    self.enable_prompt_tokens_details\n    and last_final_res\n    and last_final_res.num_cached_tokens\n):\n    emit(last_final_res.num_cached_tokens)\n'
        changed,count=module.patch(original);self.assertEqual(count,1)
        class Value:pass
        for cached in (0,12,None):
            instance=Value();instance.enable_prompt_tokens_details=True;result=Value();result.num_cached_tokens=cached;calls=[]
            exec(changed,dict(self=instance,last_final_res=result,emit=calls.append));self.assertEqual(calls,[] if cached is None else [cached])
        self.assertEqual(module.patch(changed),(changed,0))
if __name__=='__main__':unittest.main()
