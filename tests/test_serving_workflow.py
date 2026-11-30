import copy,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from kseo.workflows.serving import ServingRunner,validate_contract,pareto
from kseo.util import KSEOError,file_digest,write_json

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

    def test_day0_contract_does_not_require_reproduction_adapter(self):
        config=self.contract();del config['adapters']['reproduce']
        validate_contract(config)
        config.update(workflow='best',baseline_bundle='/external/baseline.json')
        with self.assertRaisesRegex(KSEOError,'reproduce'):validate_contract(config)

    def test_day0_runs_acceptance_and_audit_without_launching_reproduction(self):
        # CPU orchestration fixture: adapters and evaluator emit fixture receipts;
        # this checks stage selection, with no service or inference credit.
        for workflow,legacy_adapter in [('day0',False),('day0',True),('best',True)]:
            with self.subTest(workflow=workflow,legacy_adapter=legacy_adapter),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);config=self.contract()
                config.update(workflow=workflow,finite_samples_per_concurrency=3,source_dir=str(root))
                if workflow=='best':config['baseline_bundle']=str(root/'baseline.json')
                if not legacy_adapter:del config['adapters']['reproduce']
                asset=root/'validator.txt';asset.write_text('CPU fixture only')
                config['assets']={'validator':dict(path=str(asset),sha256=file_digest(asset))}
                config['resources'].update(lock_dir=str(root/'locks'),keys=['cpu-fixture-no-gpu'])
                task=root/'contract.json';write_json(task,config)
                runner=ServingRunner(root/'run');stages=[]
                def adapter(name,**kwargs):
                    stages.append(name)
                    result=dict(passed=True)
                    if name=='deploy':result['runtime']=dict(endpoint='http://cpu-fixture:19180/v1/messages')
                    runner.state['results'][name]=result
                    return result
                def evaluator(*args,**kwargs):
                    write_json(runner.root/'evaluator/audit.json',dict(passed=True,scope='CPU fixture'))
                runner._adapter=Mock(side_effect=adapter)
                runner._dataset=Mock(return_value=(None,{}))
                runner._cases=Mock(return_value=True)
                runner._search=Mock()
                with patch('kseo.workflows.serving.execute',side_effect=evaluator):
                    state=runner.run(task)
                self.assertEqual(state['status'],'COMPLETED')
                self.assertTrue(state['independent_audit']['passed'])
                self.assertEqual(stages,['preflight','deploy','api']+(['reproduce'] if workflow=='best' else [])+['cleanup'])
                self.assertEqual([c.args[0] for c in runner._cases.call_args_list],['benchmark','stability'])

if __name__=='__main__':unittest.main()
