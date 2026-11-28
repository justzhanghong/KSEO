"""CPU metadata/protocol fixtures only; no model deployment, GPU or real performance credit."""
import copy
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
import sys
from kseo import serving_retained_final as retained
from kseo.serving_preserved_performance import benchmark_scope,audit_preserved_matrix
from kseo.util import KSEOError,digest,file_digest,read_json,write_json
import test_serving_preserved_performance as preserved_fixture
import test_serving_handoff as handoff_fixture
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'examples/adapters'))
import serving_final_evidence as evidence


def asset(path):return dict(path=str(path.resolve()),sha256=file_digest(path))


class RetainedFinalTests(unittest.TestCase):
    def fixture(self,root):
        task,data,scope_path=preserved_fixture.PreservedPerformanceTests().fixture(root)
        profile=handoff_fixture.ConfigurationSignatureTests()
        fields,new_profile=profile.profile(root/'new-platform',root/'new-source')
        task.update(fields,platform_config=str(new_profile),workflow='best',mode='measured',execution_phase='full',
                    final_handoff_asset='handoff',final_benchmark_scope_asset='scope',
                    assets={**task['assets'],**fields['assets']})
        task['resources']=dict(gpu_count=8,keys=['node:GPU-cpu'+str(n) for n in range(8)])
        for source in ('new-source','old-source'):
            package=root/source/'src/kseo';package.mkdir(parents=True)
            (package/'__init__.py').write_text('')
            (package/'serving_group.py').write_text('from . import local_helper\n')
            (package/'local_helper.py').write_text('CPU_FIXTURE=True\n')
        earlier=root/'earlier-final';earlier.mkdir()
        old,old_profile=profile.profile(earlier/'platform',root/'old-source')
        old.update(workflow='best',mode='measured',execution_phase='full',inputs={**task['inputs'],'source_sha256':'e'*64},
                   resources=task['resources'],dataset_manifest=str(root/'manifest.json'))
        old_task=earlier/'task.json';write_json(old_task,old)
        state=earlier/'state.json';write_json(state,dict(run_id='CPU_ORIGINAL',status='FAILED_CLEANED',contract_sha256=digest(old)))
        selected=earlier/'search_selection.json';write_json(selected,dict(platform_config=str(old_profile),platform_sha256=file_digest(old_profile)))
        case=data['cases'][0];cid=case['id'];raw=earlier/'benchmark'/cid/'attempt-1';raw.mkdir(parents=True)
        wire=raw/'wire-response.bin';wire.write_bytes(b'CPU synthetic protocol raw')
        registration=earlier/'registration.json';write_json(registration,dict(run_directory=str(earlier),task_path=str(old_task)))
        proof=earlier/'original-independent-audit.json'
        runtime=dict(active_gpu_count=8,gpu_uuids=task['resources']['keys'],platform_config_sha256=file_digest(old_profile),deployment_id='CPU_OLD_DEPLOYMENT',image=old['inputs']['image'])
        original=dict(kind='measured',role='evaluator',passed=True,registration=asset(registration),
                      identity=dict(run_id='CPU_ORIGINAL',contract_sha256=digest(old),**{k:old['inputs'][k] for k in ('model_revision','workload_sha256','source_sha256','image')}),
                      runtime=runtime,case_kind='benchmark',case_id=cid,case=case,raw_directory=str(raw),
                      statistics=dict(success=2,gpu_count=8,raw_sha256=file_digest(wire)),summary=dict(passed=True),physical=dict(cpu_fixture=True),
                      cache_start=dict(epoch='CPU_OLD_COLD_EPOCH'),api_passed=True,api_scope='full',
                      task_file_sha256=file_digest(old_task),source_sha256=old['inputs']['source_sha256'],evidence={str(wire.relative_to(earlier)):file_digest(wire)})
        write_json(proof,original)
        review=root/'review.json';write_json(review,dict(schema='serving_final_retrospective_review_v1',case_kind='benchmark',case_id=cid,
            reviewer_source=asset(Path(evidence.__file__)),original_registration=asset(registration),original_parent_task=asset(old_task),
            original_audit=asset(proof),original_state=asset(state),original_selection=asset(selected)))
        for n,a in read_json(review).items():
            if isinstance(a,dict) and 'path' in a:task['assets']['review-'+n]=a
        task['assets']['review']=asset(review)
        scope=read_json(scope_path);scope['fresh_case_ids'].remove(cid);scope['retained_final_cases']={cid:dict(review_contract=asset(review))};write_json(scope_path,scope);task['assets']['scope']=asset(scope_path)
        return task,data,scope_path,review,original,wire

    def update_review(self,task,scope_path,review_path,value):
        write_json(review_path,value);task['assets']['review']=asset(review_path)
        for n,a in value.items():
            if isinstance(a,dict) and 'path' in a:task['assets']['review-'+n]=a
        scope=read_json(scope_path);scope['retained_final_cases'][value['case_id']]['review_contract']=asset(review_path)
        write_json(scope_path,scope);task['assets']['scope']=asset(scope_path)

    def completed_review(self,original,review_path):
        def child(argv,**kwargs):
            review=read_json(review_path);result={**original, 'retrospective_review':True,
                'auditor_source_sha256':review['reviewer_source']['sha256'],'review_contract':asset(review_path)}
            write_json(Path(argv[argv.index('--out')+1]),result)
            self.assertIn('--review-contract',argv)
            return Mock(returncode=0)
        return child

    def test_five_fresh_plus_one_explicit_retained_preserves_complete_coverage(self):
        with tempfile.TemporaryDirectory() as t:
            task,data,path,review,original,wire=self.fixture(Path(t))
            selected,scope=benchmark_scope(task,data)
            self.assertEqual(len(selected),5);self.assertNotIn(original['case_id'],selected)
            with patch.object(retained.subprocess,'run',side_effect=self.completed_review(original,review)):
                proof=audit_preserved_matrix(task,data,Path(t)/'review-output')
            self.assertEqual(len(proof['representative_case_ids']),6)
            row=proof['retained_final_rows'][0]
            self.assertEqual(row['original_identity']['source_sha256'],'e'*64)
            self.assertEqual(row['original_runtime']['active_gpu_count'],8)
            self.assertEqual({x['statistics']['gpu_count'] for x in proof['historical_rows']},{2})
            self.assertFalse(row['current_deployment_measurement']);self.assertEqual(row['new_model_requests'],0)
            self.assertFalse(proof['current_model_performance_accepted'])

    def test_missing_coverage_and_duplicate_new_retained_case_are_rejected(self):
        for mode in ('missing','duplicate'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as t:
                task,data,path,review,original,wire=self.fixture(Path(t));scope=read_json(path)
                if mode=='missing':scope['retained_final_cases']={}
                else:scope['fresh_case_ids'].append(original['case_id'])
                write_json(path,scope);task['assets']['scope']=asset(path)
                with self.assertRaises(KSEOError):benchmark_scope(task,data)

    def test_modified_parallel_parameters_gpu_or_model_cannot_skip_revalidation(self):
        for mode in ('parallel','gpu','model'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as t:
                task,data,path,review,original,wire=self.fixture(Path(t))
                if mode=='parallel':
                    group=Path(task['assets']['group']['path']);v=read_json(group);v['components'][0]['argv']+=['--enable-expert-parallel'];write_json(group,v);task['assets']['group']=asset(group)
                    p=Path(task['platform_config']);v=read_json(p);v['benchmark_cache_start']['group_sha256']=file_digest(group);write_json(p,v);task['assets']['platform']=asset(p)
                elif mode=='gpu':task['resources']['keys']=task['resources']['keys'][:-1]+['node:GPU-other']
                else:task['inputs']['model_revision']='f'*64
                with self.assertRaises(KSEOError):benchmark_scope(task,data)

    def test_changed_service_entry_or_imported_local_helper_cannot_reuse_performance(self):
        for name in ('serving_group.py','local_helper.py','__init__.py'):
            with self.subTest(name=name),tempfile.TemporaryDirectory() as t:
                task,data,path,review,original,wire=self.fixture(Path(t))
                p=Path(task['source_dir'])/'src/kseo'/name;p.write_text(p.read_text()+'CHANGED=True\n')
                with self.assertRaisesRegex(KSEOError,'本地依赖源码已变化'):benchmark_scope(task,data)

    def test_unfrozen_or_arbitrary_reviewer_cannot_provide_a_pass_flag(self):
        for mode in ('unfrozen','arbitrary'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as t:
                root=Path(t);task,data,path,review,original,wire=self.fixture(root)
                if mode=='unfrozen':task['assets'].pop('review-original_audit')
                else:
                    fake=root/'fake.py';fake.write_text('print("PASS")\n');v=read_json(review);v['reviewer_source']=asset(fake);self.update_review(task,path,review,v)
                with self.assertRaises(KSEOError):benchmark_scope(task,data)

    def test_raw_mutation_is_rejected_even_when_subprocess_and_old_flags_say_pass(self):
        with tempfile.TemporaryDirectory() as t:
            task,data,path,review,original,wire=self.fixture(Path(t));wire.write_bytes(b'Changed raw protocol')
            with patch.object(retained.subprocess,'run',side_effect=self.completed_review(original,review)):
                with self.assertRaises(KSEOError):audit_preserved_matrix(task,data,Path(t)/'reviews')

    def test_failed_independent_review_is_not_retried_and_sends_no_model_requests(self):
        with tempfile.TemporaryDirectory() as t:
            task,data,path,review,original,wire=self.fixture(Path(t))
            with patch.object(retained.subprocess,'run',return_value=Mock(returncode=2)) as run:
                with self.assertRaisesRegex(KSEOError,'不重新发送'):audit_preserved_matrix(task,data,Path(t)/'reviews')
            run.assert_called_once();receipt=read_json(next((Path(t)/'reviews').glob('*/process.json')))
            self.assertEqual(receipt['actual_returncode'],2);self.assertEqual(receipt['model_requests_sent'],0)

    def test_retrospective_binding_keeps_old_task_and_rejects_wire_or_state_drift(self):
        for mode in ('valid','wire','state'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as t:
                task,data,path,review,original,wire=self.fixture(Path(t));v=read_json(review);root=Path(v['original_state']['path']).parent
                if mode=='wire':wire.write_text('Changed')
                elif mode=='state':Path(v['original_state']['path']).write_text('{}')
                args=(review,Path(v['original_registration']['path']),read_json(Path(v['original_parent_task']['path'])),root,'benchmark',original['case_id'])
                if mode=='valid':self.assertEqual(evidence.retrospective_binding(*args)[1],original)
                else:
                    with self.assertRaises(AssertionError):evidence.retrospective_binding(*args)


class FrozenProtocolImportTests(unittest.TestCase):
    def test_old_named_module_cannot_replace_sibling_reviewer(self):
        repo=Path(__file__).resolve().parents[1]
        for name in ('serving_final_report_consumer.py','serving_final_report_bridge.py'):
            with self.subTest(name=name),tempfile.TemporaryDirectory() as t:
                root=Path(t);(root/name).write_bytes((repo/'examples/adapters'/name).read_bytes())
                sibling=root/'serving_final_evidence.py';sibling.write_text('FROZEN_MARKER="CPU_NEW_SIBLING"\n')
                with patch.dict(sys.modules,{'serving_final_evidence':Mock(FROZEN_MARKER='CPU_OLD_CACHED')}):
                    spec=importlib.util.spec_from_file_location('cpu_frozen_protocol_import',root/name)
                    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
                self.assertEqual(module.evidence.FROZEN_MARKER,'CPU_NEW_SIBLING')
                self.assertEqual(Path(module.evidence.__file__),sibling)


if __name__=='__main__':unittest.main()
