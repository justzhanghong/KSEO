import copy,unittest
from kseo.workflows.serving import validate_contract,pareto
from kseo.util import KSEOError

class ServingContractTests(unittest.TestCase):
    def contract(self):
        adapter=dict(command=['python3','external-adapter.py'],timeout_seconds=300)
        return dict(schema_version=1,acceptance_profile='serving_v1',workflow='day0',mode='measured',accuracy_status='not_evaluated',inputs=dict(model='given-model',model_revision='a'*64,workload_sha256='b'*64,source_sha256='c'*64,image='registry/engine@sha256:'+'d'*64),resources=dict(gpu_count=1,keys=['host:GPU-actual-uuid'],lock_dir='/external/task/locks'),adapters={k:adapter for k in ('preflight','deploy','api','cleanup','reproduce','resume_health','observe_start','observe_stop')},assets={'validator':dict(path='/external/frozen/validator.py',sha256='e'*64)})
    def test_explicit_accuracy_deferred_and_unlimited_are_profile_scoped(self):
        config=self.contract();self.assertEqual(validate_contract(config)['accuracy_status'],'not_evaluated')
        config['budget']=dict(max_wall_seconds=None,max_gpu_hours=None,max_candidates=None);validate_contract(config)
        config['budget']['max_candidates']=10
        with self.assertRaises(KSEOError):validate_contract(config)
        config=self.contract();config['accuracy_status']='passed'
        with self.assertRaises(KSEOError):validate_contract(config)
        config=self.contract();del config['adapters']['api']
        with self.assertRaises(KSEOError):validate_contract(config)
    def test_threshold_free_pareto_preserves_latency_throughput_tradeoff(self):
        def candidate(name,ttft,tpot,tps):return dict(id=name,valid=True,measurements={'64k':dict(ttft_mean=ttft,ttft_p90=ttft*1.2,tpot_mean=tpot,tpot_p90=tpot*1.2,output_tps=tps,gpu_efficiency=tps/2)})
        baseline=candidate('baseline',50000,100,100)
        faster=candidate('faster',40000,80,120)
        tradeoff=candidate('throughput',60000,90,140)
        self.assertEqual(pareto([baseline,faster,tradeoff]),['faster','throughput'])
        # All TTFT/TPOT exceed the user's optional lines; selection remains meaningful.
        unknown=candidate('unknown',30000,70,150);unknown['measurements']['64k']['ttft_mean']=None
        with self.assertRaises(KSEOError):pareto([baseline,unknown])
        missing=copy.deepcopy(faster);missing['measurements']={}
        with self.assertRaises(KSEOError):pareto([baseline,missing])

if __name__=='__main__':unittest.main()
