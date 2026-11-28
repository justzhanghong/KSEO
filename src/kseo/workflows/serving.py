"""DSEO / BSEO serving_v1 控制器，复用 KSEO 的事件、状态、锁和 argv 执行器。

该显式 profile 将完整精度留待后续；原有 measured 合同保持原门禁。
"""
from __future__ import annotations

import html
import json
import math
import os
import sys
import time
import uuid
from pathlib import Path

from ..config import validate_command
from ..executor import execute
from ..locking import file_lock, resource_locks
from ..runner import Runner
from ..serving_measure import run_case
from ..serving_evaluator import audit_case, matches_report
from ..util import KSEOError, digest, file_digest, now, read_json, write_json

SHA = __import__('re').compile(r'^[0-9a-f]{64}$')
REQUIRED_API = ('dual_metrics','ttft_decode_metrics','running_waiting','messages_nonstream',
                'messages_stream','cache_usage','cache_hit_control','context_budget',
                'global_admission','cancel_release','error_visibility')


def validate_contract(config):
    if config.get('schema_version') != 1 or config.get('acceptance_profile') != 'serving_v1':
        raise KSEOError('需要显式 serving_v1 合同')
    if config.get('workflow') not in ('day0','best') or config.get('mode') != 'measured':
        raise KSEOError('上线合同必须为 measured day0/best')
    inputs=config.get('inputs',{})
    for name in ('model_revision','workload_sha256','source_sha256'):
        if not SHA.fullmatch(inputs.get(name,'')):raise KSEOError('需要冻结 '+name)
    if not inputs.get('model') or not __import__('re').search(r'@sha256:[0-9a-f]{64}$',inputs.get('image','')):
        raise KSEOError('需要模型及不可变镜像 digest')
    if config.get('accuracy_status') != 'not_evaluated':raise KSEOError('本 profile 必须明确 accuracy_status=not_evaluated')
    resources=config.get('resources',{})
    if type(resources.get('gpu_count')) is not int or resources['gpu_count']<1 or not resources.get('keys') or not resources.get('lock_dir'):
        raise KSEOError('需要真实 GPU 数量和共享物理身份锁')
    if len(set(resources['keys']))!=resources['gpu_count']:raise KSEOError('资源池GPU数量与唯一物理身份数量不符')
    # No implicit wall/GPU-hour/candidate limit; accounting is still recorded.
    for name in ('max_wall_seconds','max_gpu_hours','max_candidates'):
        if config.get('budget',{}).get(name) is not None:raise KSEOError('serving_v1 不设总时间、GPU小时或候选上限；使用显式 pause')
    for name in ('preflight','deploy','api','cleanup','reproduce','resume_health','observe_start','observe_stop'):
        if name not in config.get('adapters',{}):raise KSEOError('缺少真实 adapter: '+name)
    for name,adapter in config['adapters'].items():
        if name=='search':
            if adapter.get('timeout_seconds') is not None:raise KSEOError('搜索不设整体超时；单次生命周期和请求各自识别故障')
            validate_command({**adapter,'timeout_seconds':300})
        else:validate_command(adapter)
    if not config.get('assets'):raise KSEOError('必须独立冻结合同与 validator 资产')
    for asset in config['assets'].values():
        if not SHA.fullmatch(asset.get('sha256','')) or not Path(asset.get('path','')).is_absolute():raise KSEOError('asset 需要绝对路径与 SHA256')
    if config['workflow']=='best':
        if 'cache_start' not in config['adapters']:
            raise KSEOError('BSEO每个性能/TPGS点需要显式cache_start adapter，禁止沿用上一并发的KV')
        if not config.get('baseline_bundle') or not config.get('search_contract'):raise KSEOError('BSEO 需要 DSEO baseline_bundle 和独立冻结的 search_contract')
        for path in (config['baseline_bundle'],config['search_contract']):
            if path not in {v['path'] for v in config['assets'].values()}:raise KSEOError('BSEO 基线与搜索合同必须由父合同冻结')
    phase=config.get('execution_phase','full')
    if phase not in ('full','optimization') or (phase=='optimization' and config['workflow']!='best'):
        raise KSEOError('execution_phase仅Best允许optimization')
    if config['workflow']=='best':
        search_path=Path(config['search_contract'])
        if phase=='optimization' or read_json(search_path).get('execution_phase')=='optimization':
            asset=next(a for a in config['assets'].values() if a['path']==str(search_path))
            if file_digest(search_path)!=asset['sha256']:raise KSEOError('优化搜索合同摘要不符')
            if phase!='optimization' or read_json(search_path).get('execution_phase')!='optimization':
                raise KSEOError('父合同与搜索合同必须同时冻结optimization阶段')
        if config.get('final_handoff_asset'):
            from ..serving_handoff import validate_contract as validate_handoff
            validate_handoff(config)
        elif read_json(search_path).get('execution_phase')=='final_validation':
            raise KSEOError('final_validation调度必须绑定独立冻结的优化归档')
    if config.get('final_benchmark_scope_asset'):
        from ..serving_preserved_performance import benchmark_scope
        path=Path(config['dataset_manifest'])
        if file_digest(path)!=config['inputs']['workload_sha256']:raise KSEOError('完整速度设计摘要不符')
        benchmark_scope(config,read_json(path))
    if config.get('business_contract_asset'):
        name=config['business_contract_asset']
        if name not in config['assets'] or 'business_acceptance' not in config['adapters']:
            raise KSEOError('业务交付需要冻结合同资产及business_acceptance adapter')
        from ..serving_business import validate_contract as validate_business
        asset=config['assets'][name]
        if file_digest(Path(asset['path']))!=asset['sha256']:raise KSEOError('业务合同资产摘要不符')
        validate_business(read_json(Path(asset['path'])))
        if config['workflow']=='day0' and 'launch_conclusion_tests' not in config['adapters']:
            raise KSEOError('新Day0交付须提供launch_conclusion_tests，先测上线结论依赖项')
    return config


def verify_assets(config):
    for name,asset in config['assets'].items():
        if file_digest(Path(asset['path'])) != asset['sha256']:raise KSEOError('冻结资产发生变化: '+name)


def pareto(candidates):
    """同场景、同资源的多目标非支配集；参考阈值不参与准入或排名。"""
    valid=[c for c in candidates if c.get('valid') is True]
    if len({c['id'] for c in candidates})!=len(candidates):raise KSEOError('candidate ID 重复')
    fields=('ttft_mean','ttft_p90','tpot_mean','tpot_p90','output_tps','gpu_efficiency')
    for candidate in valid:
        if not candidate.get('measurements') or any(type(row.get(k)) not in (int,float) or not math.isfinite(row[k]) or row[k]<0 for row in candidate['measurements'].values() for k in fields):raise KSEOError('候选指标缺失或无效，不能假定验证通过')
    if valid and any(set(c['measurements'])!=set(valid[0]['measurements']) for c in valid):raise KSEOError('有效候选的比较 case 集合不同')
    def dominates(a,b):
        if set(a['measurements'])!=set(b['measurements']):return False
        better=False
        for case,x in a['measurements'].items():
            y=b['measurements'][case]
            for metric,direction in (('ttft_mean',-1),('ttft_p90',-1),('tpot_mean',-1),('tpot_p90',-1),('output_tps',1),('gpu_efficiency',1)):
                va,vb=x.get(metric),y.get(metric)
                if va is None or vb is None or not math.isfinite(va) or not math.isfinite(vb):return False
                delta=(va-vb)*direction
                if delta<0:return False
                better |= delta>0
        return better
    return [c['id'] for c in valid if not any(dominates(other,c) for other in valid if other['id']!=c['id'])]


class ServingRunner(Runner):
    def remaining(self):
        self.save();return float('inf')

    def _pause(self):
        if (self.root/'pause.request').exists():
            self.state['status']='PAUSED';self.save();self.event('pause_at_boundary');return True
        return False

    def _adapter(self,name,*,suffix='',extra=None):
        verify_assets(self.config)
        stage=name+suffix;directory=self.root/'steps'/stage;directory.mkdir(parents=True,exist_ok=True)
        if name=='search' and (directory/'process.json').exists():
            import shutil
            archive=directory/'adapter_attempts'/uuid.uuid4().hex;archive.mkdir(parents=True)
            for path in directory.iterdir():
                if path.is_file():shutil.copy2(path,archive/path.name)
        identity=dict(run_id=self.state['run_id'],workflow=self.config['workflow'],contract_sha256=self.state['contract_sha256'],
                      **{k:self.config['inputs'][k] for k in ('model_revision','image','workload_sha256','source_sha256')})
        write_json(directory/'identity.json',identity)
        env={'KSEO_RUN_DIR':str(self.root),'KSEO_STAGE_DIR':str(directory),'KSEO_RESULT_PATH':str(directory/'result.json'),
             'KSEO_IDENTITY_PATH':str(directory/'identity.json'),'KSEO_MODE':'measured','KSEO_SERVING_STAGE':name,
             'KSEO_SERVING_CONTRACT':str(self.root/'task.json')}
        env.update(extra or {})
        self.state['stage']=stage;self.save();self.event('stage_start',stage=stage)
        execute(self.config['adapters'][name],directory,dict(run_dir=str(self.root),stage_dir=str(directory),source_dir=self.config['source_dir'],python=sys.executable),env,remaining=float('inf'),unbounded=name=='search')
        result=read_json(directory/'result.json')
        if result.get('kind')!='measured' or result.get('identity')!=identity:raise KSEOError('adapter 测量类型或身份不符: '+stage)
        if result.get('passed') is not True:raise KSEOError('adapter 验收失败: '+stage)
        if name=='search' and result.get('paused') is True:
            self.event('search_pause_at_trial_boundary',stage=stage);return result
        if name=='api':
            checks=result.get('checks',{})
            if any(checks.get(k,{}).get('passed') is not True for k in REQUIRED_API):raise KSEOError('API 必需门禁缺失或失败')
            for key in REQUIRED_API:
                evidence=checks[key].get('evidence',[])
                if not evidence:raise KSEOError('API 缺少原始证据: '+key)
                for record in evidence:
                    path=(directory/record['path']).resolve()
                    if not path.is_relative_to(directory.resolve()) or file_digest(path)!=record['sha256']:raise KSEOError('API 原始证据摘要不符')
        if name in ('deploy','reproduce'):
            runtime=result.get('runtime',{})
            for field in ('deployment_id','endpoint','image','gpu_uuids','effective_config_sha256'):
                if not runtime.get(field):raise KSEOError('部署身份缺失: '+field)
            if runtime['image']!=self.config['inputs']['image']:raise KSEOError('实际镜像不符')
            if name=='reproduce' and runtime['deployment_id']==self.state['results']['deploy']['runtime']['deployment_id']:raise KSEOError('独立复现没有重新部署')
            if self.config['workflow']=='best':
                selection=read_json(self.root/'search_selection.json')
                if runtime.get('candidate_id')!=selection['candidate_id'] or runtime.get('platform_config_sha256')!=selection['platform_sha256']:raise KSEOError('最终部署不是已独立验收的搜索选择')
        if name=='reproduce':
            _,data=self._dataset();reproduction=result.get('reproduction',{})
            case=next((c for c in data['cases'] if c['id']==reproduction.get('case_id') and c['capability']=='SUPPORTED'),None)
            if not case or result.get('role')!='evaluator':raise KSEOError('独立复现缺少合法 case 或 evaluator 角色')
            raw_dir=(directory/reproduction.get('directory','')).resolve()
            if not raw_dir.is_relative_to(directory.resolve()):raise KSEOError('复现原始记录必须位于独立 evaluator 目录')
            independent_id=reproduction.get('independent_run_id')
            if not independent_id or independent_id==self.state['run_id']:raise KSEOError('复现必须使用独立run ID')
            recomputed=audit_case(raw_dir,case,dataset_root=Path(self.config['dataset_manifest']).parent,gpu_count=self.measurement_gpu_count(),expected_identity={'run_id':independent_id,'deployment_id':runtime['deployment_id']},require_protocol=True,require_metrics=True)
            from ..serving_acceptance import audit_api
            api_reproduction=audit_api(directory/reproduction['api_directory'])
            if not api_reproduction['passed']:raise KSEOError('独立新部署的API复查失败')
            if not recomputed['passed'] or recomputed['raw_sha256']!=reproduction.get('raw_sha256'):raise KSEOError('复现 case 原始记录无效')
        if name=='business_acceptance':
            from ..serving_business import audit_bundle
            contract=read_json(Path(self.config['assets'][self.config['business_contract_asset']]['path']))
            bundle=(directory/result['bundle']).resolve()
            if not bundle.is_relative_to(directory.resolve()):raise KSEOError('业务证据必须位于本阶段目录')
            audited=audit_bundle(contract,read_json(bundle),bundle.parent,expected_identity={**{k:self.state['results']['deploy']['runtime'][k] for k in ['deployment_id','image','effective_config_sha256','gpu_uuids']}, **{k:self.config['inputs'][k] for k in ['model_revision','source_sha256']}})
            write_json(directory/'independent_business_audit.json',audited)
            result['business_audit']=audited
        self.state['results'][stage]=result;self.save();self.event('stage_finish',stage=stage,result_sha256=file_digest(directory/'result.json'))
        return result

    def _dataset(self):
        path=Path(self.config['dataset_manifest'])
        if file_digest(path)!=self.config['inputs']['workload_sha256']:raise KSEOError('数据合同摘要不符')
        manifest=read_json(path)
        if len(manifest.get('cases',[]))!=147 or len({c['id'] for c in manifest['cases']})!=147:raise KSEOError('需要完整147行矩阵')
        import itertools
        expected=set(itertools.product((1024,8192,32768,65536,98304,131072,262144),(0,.8,.95),(1,2,4,8,16,32,48)))
        actual={(c['body_tokens'],c['shared_prefix_ratio'],c['concurrency']) for c in manifest['cases']}
        if actual!=expected:raise KSEOError('147行未覆盖冻结的完整设计')
        legal=[c for c in manifest['cases'] if c['capability']=='SUPPORTED']
        for case in manifest['cases']:
            if case['capability'] not in ('SUPPORTED','UNSUPPORTED'):raise KSEOError('矩阵能力未确认')
            if case['capability']=='UNSUPPORTED' and not case.get('evidence'):raise KSEOError('不支持档位缺少证据')
        if any(c['requests']!=10*c['concurrency'] or c['output_tokens']!=256 for c in legal):raise KSEOError('性能矩阵请求数或输出发生变化')
        return path,manifest

    def measurement_gpu_count(self):
        return self.state.get('results',{}).get('deploy',{}).get('runtime',{}).get('active_gpu_count',self.config['resources']['gpu_count'])

    def _cases(self,kind,endpoint):
        path,data=self._dataset();cases=data['cases'] if kind=='benchmark' else [data['stability']]
        if kind=='benchmark' and self.config.get('final_benchmark_scope_asset'):
            from ..serving_preserved_performance import benchmark_scope
            selected,_=benchmark_scope(self.config,data)
            cases=[c for c in cases if c['id'] in selected]
        if kind=='stability' and cases[0]['requests']!=1200:raise KSEOError('稳定性需要1200唯一样本')
        completed=self.state.setdefault('case_results',{}).setdefault(kind,{})
        for case in cases:
            if kind=='benchmark' and case['capability']=='UNSUPPORTED':continue
            if case['id'] not in completed and any((self.root/kind/case['id']).glob('attempt-*')):
                raise KSEOError('未完成的测试已有原始证据；缓存状态不能回放，清理后创建新运行: '+case['id'])
        if kind=='benchmark' and self.config.get('final_benchmark_scope_asset'):
            self._preserve_performance()
        observation_suffix='-'+kind+'-'+str(self.state.get('resume_count',0))
        isolated=self.config['workflow']=='best' and kind=='benchmark'
        if not isolated:self._adapter('observe_start',suffix=observation_suffix,extra={'KSEO_OBSERVATION_PHASE':kind})
        for case in cases:
            if kind=='benchmark' and case['capability']=='UNSUPPORTED':continue
            if case['id'] in completed:continue
            if self._pause():
                if not isolated:self._adapter('observe_stop',suffix=observation_suffix,extra={'KSEO_OBSERVATION_PHASE':kind})
                return False
            verify_assets(self.config)
            cold=None
            point_identity={}
            if isolated:
                from ..serving_cache_evaluator import audit_cache_start
                cold=self._adapter('cache_start',suffix='-'+case['id'],extra={'KSEO_CACHE_POINT':case['id']})
                selected=read_json(self.root/'search_selection.json')
                profile=read_json(Path(selected['platform_config']))
                detail=cold.get('cache_start',{})
                base=self.root/'steps'/('cache_start-'+case['id'])/'selected-platform'
                cold_dir=(base/detail.get('directory','')).resolve()
                if not cold_dir.is_relative_to(base.resolve()) or file_digest(cold_dir/'manifest.json')!=detail.get('sha256'):
                    raise KSEOError('逐点冷启动证据目录或摘要无效')
                runtime=self.state['results']['deploy']['runtime']
                checked=audit_cache_start(cold_dir,case_id=case['id'],runtime=runtime,policy=profile['benchmark_cache_start'])
                for previous in completed.values():
                    proof=previous.get('cache_start',{}).get('independent',{})
                    if any(proof.get(k)==checked[k] for k in ('epoch','model_command','new_process')):
                        raise KSEOError('不同TPGS点复用了同一个缓存后端进程')
                if cold['runtime']!=runtime:raise KSEOError('清缓存改变了被测配置、资源或网关部署')
                cold['independent']=checked
                point_identity=dict(deployment_id=runtime['deployment_id'],cache_epoch=checked['epoch'],cache_start_sha256=checked['manifest_sha256'])
                point_phase=kind+'-'+case['id']
                self._adapter('observe_start',suffix='-'+point_phase,extra={'KSEO_OBSERVATION_PHASE':point_phase})
            case_dir=self.root/kind/case['id'];case_dir.mkdir(parents=True,exist_ok=True)
            attempt=1
            out=case_dir/f'attempt-{attempt}'
            self.state['stage']=kind+':'+case['id'];self.save();self.event('case_start',kind=kind,case=case['id'],attempt=attempt)
            try:
                result=run_case(case,path.parent,out,endpoint,fixed_output=kind=='benchmark',references=self.config.get('references'),gpu_count=self.measurement_gpu_count(),timeout=self.config.get('request_timeout_seconds',3600),identity=dict(run_id=self.state['run_id'],trial_id=self.config['workflow']+'-final',contract_sha256=self.state['contract_sha256'],**point_identity),metrics_url=endpoint.rsplit('/v1/',1)[0]+'/metrics')
            finally:
                if isolated:self._adapter('observe_stop',suffix='-'+point_phase,extra={'KSEO_OBSERVATION_PHASE':point_phase})
            if isolated:
                from ..serving_cache_evaluator import audit_point_requests
                audit_point_requests(out,checked,runtime)
            completed[case['id']]=dict(directory=str(out.relative_to(self.root)),summary=result)
            if isolated:completed[case['id']]['cache_start']=dict(directory=str(cold_dir.relative_to(self.root)),independent=checked)
            self.save();self.event('case_finish',kind=kind,case=case['id'],passed=result['passed'],raw_sha256=result['raw_sha256'])
            if not result['passed']:
                if not isolated:self._adapter('observe_stop',suffix=observation_suffix,extra={'KSEO_OBSERVATION_PHASE':kind})
                raise KSEOError('测试失败；保留整轮证据，修复后创建新运行: '+case['id'])
        if not isolated:self._adapter('observe_stop',suffix=observation_suffix,extra={'KSEO_OBSERVATION_PHASE':kind})
        return True

    def audit(self):
        verify_assets(self.config);_,data=self._dataset();by_id={c['id']:c for c in data['cases']};by_id[data['stability']['id']]=data['stability']
        checks=[]
        from ..serving_preserved_performance import benchmark_scope
        current_benchmarks,_=benchmark_scope(self.config,data)
        if self.config.get('final_benchmark_scope_asset'):
            from ..serving_preserved_performance import audit_preserved_matrix
            historical=audit_preserved_matrix(self.config,data,self.root/'steps/retained-performance-rechecks')
            saved=self.state.get('preserved_performance',{})
            checks.append(dict(name='preserved_historical_matrix_raw_recomputation',passed=historical==saved.get('audit'),details=historical))
        for kind in ('benchmark','stability'):
            cold_epochs=set();cold_commands=set();cold_processes=set()
            records=self.state.get('case_results',{}).get(kind,{})
            expected=set(current_benchmarks) if kind=='benchmark' else {data['stability']['id']}
            checks.append(dict(name=kind+'_coverage',passed=set(records)==expected))
            for cid,record in records.items():
                if self.config['workflow']=='best' and kind=='benchmark':
                    from ..serving_cache_evaluator import audit_cache_start,audit_point_requests
                    selected=read_json(self.root/'search_selection.json');profile=read_json(Path(selected['platform_config']))
                    detail=record.get('cache_start',{});cold_dir=(self.root/detail.get('directory','')).resolve()
                    if not cold_dir.is_relative_to(self.root.resolve()):raise KSEOError('逐点缓存证据超出本运行')
                    runtime=self.state['results']['deploy']['runtime']
                    proof=audit_cache_start(cold_dir,case_id=cid,runtime=runtime,policy=profile['benchmark_cache_start'])
                    raw_check=audit_point_requests(self.root/record['directory'],proof,runtime)
                    process=(proof['new_process']['pid'],proof['new_process']['start_ticks'])
                    if proof['epoch'] in cold_epochs or proof['model_command'] in cold_commands or process in cold_processes:
                        raise KSEOError('不同并发/场景复用了同一次清缓存进程或证据')
                    cold_epochs.add(proof['epoch']);cold_commands.add(proof['model_command']);cold_processes.add(process)
                    checks.append(dict(name='cache_start:'+cid,passed=True,details=raw_check))
                fresh=audit_case(self.root/record['directory'],by_id[cid],dataset_root=Path(self.config['dataset_manifest']).parent,fixed_output=kind=='benchmark',gpu_count=self.measurement_gpu_count(),expected_identity={'run_id':self.state['run_id'],'contract_sha256':self.state['contract_sha256']},require_protocol=True,require_metrics=True)
                old=record['summary']
                equal=matches_report(fresh,old)
                checks.append(dict(name=kind+':'+cid,passed=fresh['passed'] and equal))
        from ..serving_measure import audit_observation
        observed=set()
        for key,result in self.state.get('results',{}).items():
            if key.startswith('observe_stop-'):
                runtime=result['runtime'];fresh=audit_observation(Path(runtime['directory']),[k.split(':',1)[1] for k in self.state['results']['deploy']['runtime']['gpu_uuids']])
                checks.append(dict(name=key,passed=fresh['passed'],details=fresh));observed.add(runtime['phase'])
        expected_phases={'benchmark','stability'}
        if self.config['workflow']=='best':
            expected_phases={'stability'}|{'benchmark-'+cid for cid in current_benchmarks}
        checks.append(dict(name='observation_phase_coverage',passed=expected_phases<=observed,
                           expected=sorted(expected_phases),observed=sorted(observed)))
        from ..serving_acceptance import audit_api
        api=audit_api(self.root/'steps/api')
        for check in self.state.get('results',{}).get('api',{}).get('checks',{}).values():
            for record in check['evidence']:
                if file_digest(self.root/'steps/api'/record['path'])!=record['sha256']:raise KSEOError('API evidence changed after acceptance')
        checks.append(dict(name='api_raw_recomputation',passed=api['passed'],details=api))
        if self.config.get('business_contract_asset'):
            from ..serving_business import audit_bundle
            directory=self.root/'steps/business_acceptance'
            result=self.state.get('results',{}).get('business_acceptance')
            if not result:
                checks.append(dict(name='business_evidence_integrity',passed=False))
            else:
                contract=read_json(Path(self.config['assets'][self.config['business_contract_asset']]['path']))
                bundle=(directory/result['bundle']).resolve()
                if not bundle.is_relative_to(directory.resolve()):raise KSEOError('业务证据目录越界')
                fresh=audit_bundle(contract,read_json(bundle),bundle.parent,expected_identity={**{k:self.state['results']['deploy']['runtime'][k] for k in ['deployment_id','image','effective_config_sha256','gpu_uuids']}, **{k:self.config['inputs'][k] for k in ['model_revision','source_sha256']}})
                checks.append(dict(name='business_evidence_integrity',passed=fresh==result['business_audit'],details=fresh))
        if self.config['workflow']=='best':
            if self.config.get('final_handoff_asset'):
                from ..serving_handoff import audit_handoff
                search=audit_handoff(self.config)
                saved=self.state['results'].get('search_import',{})
                checks.append(dict(name='archived_search_raw_recomputation',passed=search==saved.get('audit'),details=search))
            else:
                from ..serving_evaluator import audit_search
                search=audit_search(self.root,read_json(Path(self.config['search_contract'])),self.config,self.state['results']['search'])
                checks.append(dict(name='search_raw_recomputation',passed=search['passed'],details=search))
        return dict(role='evaluator',recomputed_at=now(),passed=all(c['passed'] for c in checks),checks=checks,accuracy_status='not_evaluated')

    def report(self):
        state=self.state;coverage={k:len(v) for k,v in state.get('case_results',{}).items()}
        import datetime
        end=datetime.datetime.fromisoformat(state.get('finished_at') or now()).timestamp()
        intake=datetime.datetime.fromisoformat(self.config.get('timeline',{}).get('T_intake') or state['created_at']).timestamp()
        wall_elapsed=max(0,end-intake)
        report=dict(wall_elapsed_seconds=wall_elapsed,controller_active_seconds=state['elapsed_seconds'],timeline=self.config.get('timeline',{}),workflow=self.config['workflow'],status=state['status'],run_id=state['run_id'],accuracy_status='not_evaluated',coverage=coverage,
                    elapsed_seconds=state['elapsed_seconds'],gpu_hours=state['elapsed_seconds']*self.config['resources']['gpu_count']/3600,
                    identity=self.config['inputs'],reference_policy='仅解释，不参与硬门禁与候选选择',results=state.get('results',{}),
                    independent_audit=state.get('independent_audit'),best=state.get('best'),case_results=state.get('case_results',{}))
        report['business_acceptance']=state.get('results',{}).get('business_acceptance',{}).get('business_audit',dict(production_verdict='证据不足',scope='仅技术验证；业务交付证据未齐'))
        if self.config.get('final_benchmark_scope_asset'):
            report['performance_evidence_scope']='historical_matrix_with_current_revalidation'
            report['preserved_performance']=state.get('preserved_performance')
        write_json(self.root/'summary.json',report)
        evidence_scope=('当前部署实测和独立复算的历史矩阵分列，保留各自版本、GPU数和来源。'
                        if self.config.get('final_benchmark_scope_asset') else '所有结论来自本运行目录中的 measured 原始记录。')
        content='# '+self.config['workflow'].upper()+' 工作流报告\n\n状态：'+state['status']+'。精度：not_evaluated。\n\n'+f'已完成覆盖：{coverage}。累计执行时间：{state["elapsed_seconds"]:.1f}s。\n\n'+evidence_scope+'参考线不决定验收。\n\n'
        content+='## 0. 上线结论\n\n业务上线：'+report['business_acceptance']['production_verdict']+'。性能、能力及平台复核完整前不得声明生产上线通过；完整逐项清单见正式报告第0章。\n\n'
        content+='| Case | PASS | Mean TTFT ms | P90 TTFT ms | Mean TPOT ms | P90 TPOT ms | 输出 token/s |\n|---|---|---|---|---|---|---|\n'
        for record in state.get('case_results',{}).get('benchmark',{}).values():
            s=record['summary'];content+=f'| {s["case_id"]} | {s["passed"]} | {s["ttft_ms"]["mean"]} | {s["ttft_ms"]["p90"]} | {s["tpot_ms"]["mean"]} | {s["tpot_ms"]["p90"]} | {s["output_tokens_per_second"]} |\n'
        (self.root/'report.md').write_text(content,encoding='utf-8')
        (self.root/'report.html').write_text('<!doctype html><meta charset="utf-8"><title>上线工作流报告</title><pre>'+html.escape(content)+'</pre>',encoding='utf-8')
        return report

    def run(self, task_path=None):
        self.root.mkdir(parents=True,exist_ok=True)
        with file_lock(self.root/'controller.lock'):
            if task_path:
                if (self.root/'state.json').exists():raise KSEOError('运行已存在；使用 resume')
                self.config=validate_contract(read_json(task_path));verify_assets(self.config);write_json(self.root/'task.json',self.config)
                self.state=dict(run_id=uuid.uuid4().hex,status='PREPARING',workflow=self.config['workflow'],contract_sha256=digest(self.config),elapsed_seconds=0,charged_at=time.time(),created_at=now(),results={})
                self.save();self.event('workflow_start',workflow=self.config['workflow'])
            else:
                self.config=validate_contract(read_json(self.root/'task.json'));self.state=read_json(self.root/'state.json')
                if digest(self.config)!=self.state['contract_sha256']:raise KSEOError('运行合同被修改')
                if self.state['status'] in ('COMPLETED','OPTIMIZATION_COMPLETE'):return self.state
                if self.state['status']=='FAILED' or self.state['status'].endswith('_CLEANED'):raise KSEOError('失败轮保留；先 serving-cleanup，再以新运行完成修复后完整验证')
                if (self.root/'pause.request').exists():raise KSEOError('恢复前请移除 pause.request')
                self.state['charged_at']=time.time();self.state['status']='RESUMING';self.state['resume_count']=self.state.get('resume_count',0)+1;self.event('workflow_resume')
            with resource_locks(Path(self.config['resources']['lock_dir']),self.config['resources']['keys'],self.state['run_id']) as lease:
                self.lease=lease;lease['clean']=False
                try:
                    if self.state.get('resume_count') and 'deploy' in self.state['results']:
                        resumed=self._adapter('resume_health',suffix='-'+str(self.state['resume_count']))
                        if resumed.get('runtime',{}).get('deployment_id')!=self.state['results']['deploy']['runtime']['deployment_id']:raise KSEOError('暂停期间部署身份发生变化，不能沿用正式case')
                    if self.config['workflow']=='best':
                        if not self._search():
                            self.state['status']='PAUSED';self.save();return self.state
                    if self.config.get('execution_phase')=='optimization':
                        # 搜索每个trial已归属清理且独立审计通过；不进入最终全量验证。
                        lease['clean']=True;self.state['status']='OPTIMIZATION_COMPLETE'
                        self.state['final_validation_deferred']=True;self.save()
                        self.event('optimization_complete_final_validation_deferred');return self.state
                    if 'preflight' not in self.state['results']:self._adapter('preflight')
                    if 'deploy' not in self.state['results']:self._adapter('deploy')
                    endpoint=self.state['results']['deploy']['runtime']['endpoint']
                    if 'api' not in self.state['results']:self._adapter('api',extra={'KSEO_SERVICE_ENDPOINT':endpoint})
                    self._launch_conclusion_tests(endpoint)
                    for kind in ('benchmark','stability'):
                        if not self._cases(kind,endpoint):return self.state
                    if self.config.get('business_contract_asset') and 'business_acceptance' not in self.state['results']:
                        self._adapter('business_acceptance',extra={'KSEO_SERVICE_ENDPOINT':endpoint, 'KSEO_BUSINESS_CONTRACT':self.config['assets'][self.config['business_contract_asset']]['path']})
                    if 'independent_audit' not in self.state:
                        # A fresh interpreter reads frozen contract/state/raw independently.
                        out=self.root/'evaluator';out.mkdir(exist_ok=True)
                        execute(dict(command=[sys.executable,'-m','kseo','serving-audit',str(self.root),'--out',str(out/'audit.json')],cwd=self.config['source_dir'],timeout_seconds=3600),out,{},dict(PYTHONPATH=str(Path(__file__).resolve().parents[2])),remaining=float('inf'))
                        audit=read_json(out/'audit.json')
                        if audit['passed'] is not True:raise KSEOError('独立复算失败')
                        self.state['independent_audit']=audit;self.save()
                    if 'reproduce' not in self.state['results']:
                        self._adapter('reproduce')
                    if 'cleanup' not in self.state['results']:self._adapter('cleanup')
                    lease['clean']=True;self.state['status']='COMPLETED';self.state['finished_at']=now();self.save();self.event('workflow_complete')
                except KeyboardInterrupt:
                    self.state['status']='PAUSED';self.save();self.event('interrupted_attempt_preserved')
                except Exception as exc:
                    self.state['status']='FAILED';self.state['error_type']=type(exc).__name__;self.save();self.event('workflow_failed',error_type=type(exc).__name__);raise
                finally:
                    self.save();self.state['charged_at']=None;self.save();self.report()
        return self.state

    def cleanup_run(self):
        with file_lock(self.root/'controller.lock'):
            self.config=validate_contract(read_json(self.root/'task.json'));self.state=read_json(self.root/'state.json')
            self.state['charged_at']=time.time()
            with resource_locks(Path(self.config['resources']['lock_dir']),self.config['resources']['keys'],self.state['run_id']) as lease:
                self.lease=lease;lease['clean']=False
                self._adapter('cleanup',suffix='-manual-'+str(int(time.time())))
                lease['clean']=True;self.state['finished_at']=now();self.state['status']=self.state['status']+'_CLEANED' if not self.state['status'].endswith('_CLEANED') else self.state['status']
                self.save();self.state['charged_at']=None;self.save();self.report()
            return self.state

    def _launch_conclusion_tests(self,endpoint):
        # 完整业务审计仍在末尾；先采集第0章必需的增量测试证据。
        if (self.config['workflow']=='day0' and self.config.get('business_contract_asset')
                and 'launch_conclusion_tests' not in self.state['results']):
            self._adapter('launch_conclusion_tests',extra={'KSEO_SERVICE_ENDPOINT':endpoint,
                'KSEO_BUSINESS_CONTRACT':self.config['assets'][self.config['business_contract_asset']]['path']})

    def _search(self):
        # Search is separately frozen and must emit raw-backed comparisons. Implementations
        # can add candidates without a numeric cap; the terminal review explains coverage.
        baseline=read_json(Path(self.config['baseline_bundle']))
        if baseline.get('status')!='COMPLETED' or baseline.get('independent_audit',{}).get('passed') is not True:raise KSEOError('DSEO 基线尚未独立验收')
        if any(baseline['identity'][k]!=self.config['inputs'][k] for k in ('model_revision','workload_sha256')):raise KSEOError('BSEO 基线模型或数据不同')
        if self.config.get('final_handoff_asset'):
            return self._import_search()
        if 'search' not in self.config['adapters']:raise KSEOError('BSEO 缺少研究/真实候选搜索 adapter')
        result=self.state['results'].get('search')
        if not result or result.get('paused') is True:
            result=self._adapter('search')
        if result.get('paused') is True:return False
        candidates=result.get('candidates',[])
        if not any(c.get('id')!='baseline' and c.get('measured') is True for c in candidates):raise KSEOError('BSEO 没有实测不同候选')
        if not result.get('technique_applicability') or not result.get('research_sources') or not result.get('terminal_review'):raise KSEOError('BSEO 缺少技术适用性、在线调研或搜索复盘')
        out=self.root/'steps/search/evaluator';out.mkdir(exist_ok=True)
        execute(dict(command=[sys.executable,'-m','kseo.serving_evaluator','--search-run',str(self.root),'--config',self.config['search_contract'],'--out',str(out/'audit.json')],cwd=self.config['source_dir'],timeout_seconds=3600),out,{},dict(PYTHONPATH=str(Path(__file__).resolve().parents[2])),remaining=float('inf'))
        audited=read_json(out/'audit.json')
        if not audited['passed']:raise KSEOError('搜索候选独立raw复算失败')
        frontier=pareto(candidates)
        if result.get('selected') not in frontier:raise KSEOError('最终选择不在有效Pareto集合')
        self.state['best']=dict(selected=result['selected'],pareto=frontier,selection_basis='冻结代表场景逐场景Pareto；优化阶段实际输入≤100000；最终验证对象按冻结单场景规则选择，无跨场景权重或性能阈值',recommendations=result.get('recommendations',[]),independent_audit=audited);self.save()
        return True

    def _import_search(self):
        """新full合同独立复核旧优化归档；不修改旧运行或重新发起trial。"""
        directory=self.root/'steps'/('search_import-'+uuid.uuid4().hex)
        directory.mkdir(parents=True)
        self.state['stage']='search_import';self.save();self.event('stage_start',stage='search_import')
        execute(dict(command=[sys.executable,'-m','kseo.serving_handoff','--task',str(self.root/'task.json'),
                              '--out',str(directory/'audit.json')],cwd=self.config['source_dir'],timeout_seconds=3600),
                directory,{},dict(PYTHONPATH=str(Path(__file__).resolve().parents[2])),remaining=float('inf'))
        audited=read_json(directory/'audit.json')
        if (audited.get('passed') is not True or audited.get('role')!='evaluator'
                or audited.get('kind')!='measured_evidence_reuse'
                or audited.get('inference_requests_in_this_step')!=0
                or audited.get('final_model_acceptance') is not False):
            raise KSEOError('优化归档交接缺少独立来源证明')
        selection=dict(candidate_id=audited['final_candidate_id'],platform_config=audited['final_platform_config'],
                       platform_sha256=audited['final_platform_sha256'],pareto=[audited['final_candidate_id']],
                       original_candidate_id=audited['original_candidate_id'],source_identity=audited['source_identity'],
                       evidence_mode='preserved_original_measurements',scope='最终验证调度，不是本轮新搜索或新测收益')
        path=self.root/'search_selection.json'
        if path.exists() and read_json(path)!=selection:
            raise KSEOError('最终交接选择已经变化；不覆盖已有部署身份')
        write_json(path,selection)
        self.state['results']['search_import']=dict(audit=audited,directory=str(directory.relative_to(self.root)),
                                                    audit_sha256=file_digest(directory/'audit.json'))
        self.state['best']=dict(selected=selection['candidate_id'],pareto=selection['pareto'],
                               original_candidate_id=audited['original_candidate_id'],source_identity=audited['source_identity'],
                               selection_basis='独立核验的优化归档；历史测量保持原来源，新合同只执行最终验证',
                               evidence_mode='preserved_original_measurements',independent_audit=audited)
        self.save();self.event('stage_finish',stage='search_import',result_sha256=file_digest(directory/'audit.json'))
        return True

    def _preserve_performance(self):
        """原矩阵只读核验；不会注入当前case_results或当前GPU吞吐。"""
        directory=self.root/'steps'/('preserved_performance-'+uuid.uuid4().hex)
        directory.mkdir(parents=True)
        execute(dict(command=[sys.executable,'-m','kseo.serving_preserved_performance','--task',str(self.root/'task.json'),
                              '--out',str(directory/'audit.json')],cwd=self.config['source_dir'],timeout_seconds=3600),
                directory,{},dict(PYTHONPATH=str(Path(__file__).resolve().parents[2])),remaining=float('inf'))
        audited=read_json(directory/'audit.json')
        if (audited.get('passed') is not True or audited.get('role')!='evaluator'
                or audited.get('kind')!='preserved_measured'
                or audited.get('current_model_performance_accepted') is not False
                or audited.get('inference_requests_in_this_step')!=0):
            raise KSEOError('已有速度缺少原始来源与独立统计')
        self.state['preserved_performance']=dict(audit=audited,directory=str(directory.relative_to(self.root)),
                                                 audit_sha256=file_digest(directory/'audit.json'))
        self.save();self.event('historical_performance_verified',cases=audited['historical_cases'],
                              current_case_ids=audited['fresh_case_ids'],
                              retained_final_case_ids=[r['case_id'] for r in audited.get('retained_final_rows',[])],
                              result_sha256=file_digest(directory/'audit.json'))
