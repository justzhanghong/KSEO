import copy,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from kseo.serving_platform import Platform,provider_release_scope,validate_acceptance_targets
from kseo.util import KSEOError

class AcceptanceTargetTests(unittest.TestCase):
    def test_fault_injection_is_bound_to_owned_gateway(self):
        config=dict(frontend=dict(base_url='http://127.0.0.1:18621',gateway_config=dict(router=dict(gateway=dict(port=18611,external_host='192.0.2.1')))))
        acceptance=dict(base_url='http://127.0.0.1:18621',gateway_admin_url='http://127.0.0.1:18611')
        validate_acceptance_targets(config,acceptance)
        for url in ['http://127.0.0.1:18311','http://192.0.2.2:18611']:
            bad={**acceptance,'gateway_admin_url':url}
            with self.assertRaisesRegex(KSEOError,'管理地址'):validate_acceptance_targets(config,bad)
        with self.assertRaisesRegex(KSEOError,'API验收地址'):
            validate_acceptance_targets(config,{**acceptance,'base_url':'http://127.0.0.1:18321'})

    def test_release_query_does_not_claim_other_nodes(self):
        hardware=dict(hostname='node-a',nvidia_smi=dict(stdout='0, model, GPU-a\n1, model, GPU-b\n'))
        local,other=provider_release_scope(['node-a:GPU-a','node-b:GPU-c'],hardware)
        self.assertEqual(local,['node-a:GPU-a']);self.assertEqual(other,['node-b:GPU-c'])
        with self.assertRaisesRegex(KSEOError,'冻结资源池'):
            provider_release_scope(['node-b:GPU-c'],hardware)
        with self.assertRaisesRegex(KSEOError,'冻结资源池'):
            provider_release_scope(['node-a:GPU-missing'],hardware)

    def test_cleanup_observes_delayed_release_without_overwriting_busy_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            platform=object.__new__(Platform);platform.stage=Path(tmp);platform.state=dict(deployments=[])
            platform.task=dict(resources=dict(keys=['node-a:GPU-a','node-b:GPU-c']))
            platform.config=dict(backend=dict(health_url='http://127.0.0.1:1',env={}),release_verify_argv=['readonly-query'],release_allocation_on_cleanup=False,allocation_retention_reason='CPU fixture')
            platform.stop_all=lambda:None;platform.health=lambda url:False;platform.wait_json=lambda *args,**kwargs:None;platform.emit=lambda passed,**kwargs:dict(passed=passed,**kwargs)
            paths=[]
            def query(key,argv,env):
                path=Path(argv[-1]);paths.append(path)
                path.write_text(json.dumps(dict(hostname='node-a',nvidia_smi=dict(stdout='0, model, GPU-a\n'),compute_apps=dict(returncode=0,stdout='GPU-a, 123, owned, 1 MiB\n' if len(paths)==1 else ''))))
                return key
            platform.queue=query
            with patch('kseo.serving_platform.time.sleep'):
                result=platform.cleanup()
            verification=result['runtime']['gpu_release_verification']
            self.assertTrue(result['passed']);self.assertEqual(len(paths),2);self.assertNotEqual(paths[0],paths[1])
            self.assertIn('GPU-a',json.loads(paths[0].read_text())['compute_apps']['stdout'])
            self.assertEqual([r['active_gpu_compute_processes'] for r in verification['queries']],[1,0])
            self.assertEqual(verification['queried_gpu_keys'],['node-a:GPU-a']);self.assertEqual(verification['other_provider_gpu_keys'],['node-b:GPU-c'])

if __name__=='__main__':unittest.main()
