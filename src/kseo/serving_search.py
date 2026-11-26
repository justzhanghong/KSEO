"""BSEO 实测搜索 adapter：冻结候选、成对重复、独立 raw 复算与阈值无关选择。

组织地址、GPU 身份、候选启动方式和研究材料均来自外部合同。搜索与最终
部署共用此入口；每个重复组重新部署，失败 trial 永久保留且不原地重试。
"""
from __future__ import annotations
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import uuid

from .serving_measure import run_case
from .serving_evaluator import audit_case, matches_report
from .util import KSEOError,digest,file_digest,read_json,write_json


def choose_final(frontier,policy):
    """Pick the final validation profile for one declared scenario, without weights.

    All Pareto alternatives remain recommendations. This choice does not claim
    a universally best configuration for every traffic mix.
    """
    case=policy['case_id'];metric=policy['metric'];direction=policy['direction']
    if metric not in ('ttft_mean','ttft_p90','tpot_mean','tpot_p90','output_tps','gpu_efficiency') or direction not in ('min','max'):raise KSEOError('最终验证配置需要冻结单场景、单指标选择规则')
    sign=1 if direction=='min' else -1
    return min(frontier,key=lambda candidate:(sign*candidate['measurements'][case][metric],candidate['id']))


def aggregate(trials,case_ids):
    result={}
    for cid in case_ids:
        summaries=[t['cases'][cid]['summary'] for t in trials]
        values=[dict(ttft_mean=s['ttft_ms']['mean'],ttft_p90=s['ttft_ms']['p90'],tpot_mean=s['tpot_ms']['mean'],tpot_p90=s['tpot_ms']['p90'],output_tps=s['output_tokens_per_second'],gpu_efficiency=s['output_tokens_per_second']/s['gpu_count']) for s in summaries]
        result[cid]={k:math.fsum(v[k] for v in values)/len(values) for k in values[0]}
    return result


class Search:
    def __init__(self,config):
        self.config=config;self.root=Path(os.environ['KSEO_RUN_DIR']).resolve();self.stage=Path(os.environ['KSEO_STAGE_DIR']).resolve()
        self.task=read_json(Path(os.environ['KSEO_SERVING_CONTRACT']));self.identity=read_json(Path(os.environ['KSEO_IDENTITY_PATH']))
        self.result_path=Path(os.environ['KSEO_RESULT_PATH']);self.dataset=Path(self.task['dataset_manifest']);self.data=read_json(self.dataset)
        self.registry=self.root/'search_state.json';self.state=read_json(self.registry) if self.registry.exists() else dict(trials=[])
        self.candidates={c['id']:c for c in config['candidates']}
        if len(self.candidates)!=len(config['candidates']) or 'baseline' not in self.candidates:raise KSEOError('候选 ID 需唯一并包含 baseline')
        if type(config['repeat_groups']) is not int or config['repeat_groups']<3:raise KSEOError('代表场景需要至少3组成对重复')
        if type(config.get('require_candidate_api',True)) is not bool:raise KSEOError('候选API门禁必须为布尔值')
        if self.task.get('mode')=='measured' and config.get('require_candidate_api',True) is not True:raise KSEOError('真实搜索不能关闭每轮候选API验收')
        for c in self.candidates.values():
            if file_digest(Path(c['platform_config']))!=c['platform_sha256']:raise KSEOError('候选配置发生变化')
            profile=read_json(Path(c['platform_config']));resources=profile.get('resources',self.task['resources'])
            if len(set(resources['keys']))!=resources['gpu_count']:raise KSEOError('候选活动GPU数量与物理身份数量不符')
            if not set(resources['keys'])<=set(self.task['resources']['keys']):raise KSEOError('候选超出已锁定资源池')
            if set(c.get('techniques',[]))&{'pd','kv_pool','kernel'} and not c.get('oracle'):raise KSEOError('PD/KV共享/kernel候选必须提供独立局部oracle')
            if c.get('oracle') and (not c.get('oracle_contract') or file_digest(Path(c['oracle_contract']))!=c.get('oracle_contract_sha256')):raise KSEOError('候选局部oracle合同必须独立冻结')

    def save(self):write_json(self.registry,self.state)

    def invoke(self,candidate,stage,root,directory):
        directory.mkdir(parents=True,exist_ok=True)
        from .serving_verification import lifecycle_timeout
        profile=read_json(Path(candidate['platform_config']));task={**self.task}
        write_json(directory/'platform_task.json',task);write_json(directory/'identity.json',self.identity)
        env={**os.environ,'PYTHONPATH':str(Path(__file__).resolve().parents[1]),'KSEO_RUN_DIR':str(root),'KSEO_STAGE_DIR':str(directory),'KSEO_RESULT_PATH':str(directory/'result.json'),'KSEO_IDENTITY_PATH':str(directory/'identity.json'),'KSEO_SERVING_CONTRACT':str(directory/'platform_task.json'),'KSEO_SERVING_STAGE':stage,'KSEO_OBSERVATION_PHASE':os.environ.get('KSEO_OBSERVATION_PHASE','search')}
        with (directory/'execution.log').open('ab') as log:
            process=subprocess.run([sys.executable,'-m','kseo.serving_platform','--config',candidate['platform_config']],env=env,cwd=str(root),stdout=log,stderr=subprocess.STDOUT,timeout=lifecycle_timeout(profile,stage))
        if process.returncode:raise KSEOError('候选生命周期失败，见 trial 原始日志: '+stage)
        result=read_json(directory/'result.json')
        if result.get('passed') is not True or result.get('kind')!='measured' or result.get('identity')!=self.identity:raise KSEOError('候选生命周期结果身份/状态无效')
        return result

    def cleanup_trials(self):
        for trial in self.state['trials']:
            if trial.get('cleaned'):continue
            root=self.root/trial['directory'];candidate=self.candidates[trial['candidate_id']]
            self.invoke(candidate,'cleanup',root,root/'cleanup');trial['cleaned']=True;self.save()

    def reset_after_local_validation(self,candidate,root,trial):
        """局部验证不得预热正式性能缓存；同配置重新部署并核对新身份。"""
        previous=trial['deployment'];trial['validation_deployment']=previous
        trial['validation_cleanup']=self.invoke(candidate,'cleanup',root,root/'validation_cleanup')
        fresh=self.invoke(candidate,'deploy',root,root/'benchmark_deploy')['runtime']
        if fresh['deployment_id']==previous['deployment_id'] or fresh['effective_config_sha256']!=previous['effective_config_sha256']:
            raise KSEOError('局部验证后需要同配置新部署，不能复用已预热服务')
        trial['deployment']=fresh;self.save();return fresh

    def accept_candidate_api(self,candidate,root,directory,trial,runtime):
        """实际计时部署先通过API，原始响应进入同轮独立审计。"""
        from .serving_platform import validate_acceptance_targets
        from .serving_acceptance import audit_api
        profile=read_json(Path(candidate['platform_config']));acceptance=Path(profile['api_acceptance_config'])
        validate_acceptance_targets(profile,read_json(acceptance))
        if runtime.get('endpoint')!=profile['frontend']['base_url'].rstrip('/')+'/v1/completions':raise KSEOError('候选API与实际计时部署入口不一致')
        directory.mkdir(parents=True,exist_ok=False)
        write_json(directory/'api_input_config.json',read_json(acceptance))
        identity={**self.identity,'trial_id':f"group-{trial['group']}-{candidate['id']}",'candidate_id':candidate['id'],'group':trial['group'],'deployment_id':runtime['deployment_id'],'role':'candidate-api-capture'}
        write_json(directory/'identity.json',identity)
        env={**os.environ,'PYTHONPATH':str(Path(__file__).resolve().parents[1]),'KSEO_STAGE_DIR':str(directory),'KSEO_RESULT_PATH':str(directory/'result.json'),'KSEO_IDENTITY_PATH':str(directory/'identity.json')}
        with (directory/'execution.log').open('xb') as log:
            process=subprocess.run([sys.executable,'-m','kseo.serving_acceptance','--config',str(acceptance),'--out',str(directory)],env=env,cwd=str(root),stdout=log,stderr=subprocess.STDOUT,timeout=3600)
        if process.returncode:raise KSEOError('候选API验收失败，不进入性能计时；原始记录保留')
        result=read_json(directory/'result.json');independent=audit_api(directory)
        if result.get('kind')!='measured' or result.get('identity')!=identity or result.get('passed') is not True or not independent['passed']:raise KSEOError('候选API独立raw验收失败')
        write_json(directory/'independent.json',independent)
        evidence=[dict(path=str(path.relative_to(directory)),sha256=file_digest(path)) for path in sorted(directory.rglob('*')) if path.is_file()]
        return dict(directory=str(directory.relative_to(self.root)),result_sha256=file_digest(directory/'result.json'),evidence=evidence,independent=independent)

    def trial(self,candidate,group,cases):
        cid=candidate['id'];name=f'group-{group}-{cid}';root=self.stage/name
        if root.exists():raise KSEOError('不覆盖或静默重试已有搜索 trial')
        root.mkdir(parents=True)
        trial=dict(candidate_id=cid,group=group,directory=str(root.relative_to(self.root)),status='RUNNING',cases={},cleaned=False)
        self.state['trials'].append(trial);self.save()
        observing=False
        try:
            if group==0:trial['preflight']=self.invoke(candidate,'preflight',root,root/'preflight')
            deployment=self.invoke(candidate,'deploy',root,root/'deploy')['runtime'];trial['deployment']=deployment;self.save()
            if candidate.get('oracle'):
                from .executor import execute
                out=root/'oracle';out.mkdir()
                oracle_identity={**self.identity,'trial_id':name,'deployment_id':deployment['deployment_id'],'role':'local-evaluator'}
                write_json(out/'identity.json',oracle_identity)
                execute(candidate['oracle'],out,dict(endpoint=deployment['endpoint'],run_dir=str(root)),dict(KSEO_RESULT_PATH=str(out/'result.json'),KSEO_IDENTITY_PATH=str(out/'identity.json'),KSEO_ENDPOINT=deployment['endpoint']),remaining=float('inf'))
                oracle=read_json(out/'result.json')
                if oracle.get('passed') is not True or not oracle.get('raw_evidence'):raise KSEOError('局部oracle缺少有效raw证据')
                trial['oracle']=dict(path=str((out/'result.json').relative_to(self.root)),sha256=file_digest(out/'result.json'))
                from .serving_evaluator import audit_next_token_oracle
                trial['oracle']['independent']=audit_next_token_oracle(out/'result.json',Path(candidate['oracle_contract']),oracle_identity)
                if not trial['oracle']['independent']['passed']:raise KSEOError('局部oracle独立原始数据验收失败')
                deployment=self.reset_after_local_validation(candidate,root,trial)
            trial['api']=self.accept_candidate_api(candidate,root,root/'api',trial,deployment);self.save()
            self.invoke(candidate,'observe_start',root,root/'observe_start');observing=True
            for case in cases:
                out=root/'benchmark'/case['id'];gpu_count=deployment.get('active_gpu_count',read_json(Path(candidate['platform_config'])).get('resources',self.task['resources'])['gpu_count'])
                identity=dict(run_id=self.identity['run_id'],trial_id=name,candidate_id=cid,group=group,deployment_id=deployment['deployment_id'],contract_sha256=self.identity['contract_sha256'])
                summary=run_case(case,self.dataset.parent,out,deployment['endpoint'],gpu_count=gpu_count,identity=identity,metrics_url=deployment['endpoint'].rsplit('/v1/',1)[0]+'/metrics')
                independent=audit_case(out,case,dataset_root=self.dataset.parent,gpu_count=gpu_count,expected_identity=identity,require_protocol=True,require_metrics=True)
                trial['cases'][case['id']]=dict(directory=str(out.relative_to(self.root)),summary=summary,independent=independent);self.save()
                if not independent['passed'] or not matches_report(independent,summary):raise KSEOError('搜索trial原始统计无效')
            trial['status']='COMPLETED';self.save()
        except Exception as exc:
            trial.update(status='FAILED',error_type=type(exc).__name__);self.save()
            if cid=='baseline':raise
        finally:
            try:
                if observing:trial['observation']=self.invoke(candidate,'observe_stop',root,root/'observe_stop')
            except Exception:
                trial.update(status='FAILED',lifecycle_error='observe_stop');self.save();raise
            finally:
                try:self.invoke(candidate,'cleanup',root,root/'cleanup');trial['cleaned']=True;self.save()
                except Exception:
                    trial.update(status='FAILED',lifecycle_error='cleanup');self.save();raise
        return trial

    def review_measurements(self,candidates):
        """完整测量后由执行者复盘；缺失或过期复盘只暂停，不重跑既有trial。"""
        required=self.task.get('mode')=='measured' or self.config.get('require_post_measurement_review',False)
        if not required:return self.config['terminal_review']
        measurements_sha256=digest(dict(identity=self.identity,config_sha256=digest(self.config),candidates=candidates))
        request=dict(kind='measured_review_request',identity=self.identity,measurements_sha256=measurements_sha256,
                     candidates=[dict(id=c['id'],valid=c['valid'],measurements=c['measurements']) for c in candidates],
                     instruction='结合实测、失败与研究复盘高价值方向；仍需探索时保持暂停并另建冻结扩展实验。复盘不是用户批准。')
        write_json(self.root/'search_terminal_review_request.json',request)
        path=self.root/'search_terminal_review.json'
        try:review=read_json(path) if path.exists() else None
        except (OSError,ValueError):review={}
        valid=(isinstance(review,dict) and review.get('kind')=='measured_review'
               and review.get('identity')==self.identity and review.get('measurements_sha256')==measurements_sha256
               and review.get('decision')=='accept_cohort' and review.get('unresolved_high_value')==[]
               and isinstance(review.get('rationale'),str) and bool(review['rationale'].strip())
               and isinstance(review.get('directions'),list) and bool(review['directions']))
        if not valid:
            write_json(self.result_path,dict(kind='measured',identity=self.identity,passed=True,paused=True,
                       boundary='post_measurement_review',completed_trials=len(self.state['trials']),
                       review_status='MISSING' if review is None else 'EXPANSION_REQUIRED_OR_STALE',
                       request='search_terminal_review_request.json'))
            return None
        return {**review,'evidence':dict(path='search_terminal_review.json',sha256=file_digest(path))}

    def run(self):
        from .workflows.serving import pareto
        by_id={c['id']:c for c in self.data['cases']};cases=[by_id[c] for c in self.config['representative_cases']]
        if not {65536,131072}<={c['body_tokens'] for c in cases} or any(c['capability']!='SUPPORTED' for c in cases):raise KSEOError('代表场景必须包含合法64K和128K')
        if not self.config.get('research_sources') or not self.config.get('technique_applicability') or not self.config.get('terminal_review'):raise KSEOError('搜索缺少研究、适用性及终止复盘')
        if self.task.get('mode')!='measured' and not self.config.get('require_post_measurement_review',False) and self.config['terminal_review'].get('unresolved_high_value'):raise KSEOError('仍有未处理的高收益方向，不能声明搜索完成')
        order=list(self.candidates)
        for group in range(self.config['repeat_groups']):
            rotated=order[group%len(order):]+order[:group%len(order)]
            for cid in rotated:
                if (self.root/'pause.request').exists():
                    write_json(self.result_path,dict(kind='measured',identity=self.identity,passed=True,paused=True,boundary='trial',completed_trials=len(self.state['trials'])));return
                previous=[t for t in self.state['trials'] if t['candidate_id']==cid and t['group']==group]
                if previous:
                    if previous[0]['status']=='RUNNING':raise KSEOError('中断搜索trial需先清理并创建新运行')
                    continue
                if any(t['candidate_id']==cid and t['status']=='FAILED' for t in self.state['trials']):continue
                self.trial(self.candidates[cid],group,cases)
        candidates=[]
        for cid,c in self.candidates.items():
            trials=[t for t in self.state['trials'] if t['candidate_id']==cid];valid=len(trials)>=self.config['repeat_groups'] and all(t['status']=='COMPLETED' and t['cleaned'] for t in trials)
            candidates.append(dict(id=cid,valid=valid,measured=bool(trials),measurements=aggregate(trials,[c['id'] for c in cases]) if valid else {},differences=c.get('differences'),trials=trials))
        baseline=next(c for c in candidates if c['id']=='baseline')
        if not baseline['valid']:raise KSEOError('搜索缺少有效成对基线')
        terminal_review=self.review_measurements(candidates)
        if terminal_review is None:return
        frontier=pareto(candidates)
        selected=choose_final([c for c in candidates if c['id'] in frontier],self.config['final_selection'])
        profile=self.candidates[selected['id']]
        write_json(self.root/'search_selection.json',dict(candidate_id=selected['id'],platform_config=profile['platform_config'],platform_sha256=profile['platform_sha256'],pareto=frontier,policy=self.config['final_selection'],scope='one scenario final validation profile; no cross-scenario weights; preserve all Pareto alternatives'))
        recommendations=[]
        for case in cases:
            local=pareto([{**c,'measurements':{case['id']:c['measurements'][case['id']]}} for c in candidates if c['valid']])
            recommendations.append(dict(case_id=case['id'],pareto=local))
        result=dict(kind='measured',identity=self.identity,passed=True,candidates=candidates,selected=selected['id'],technique_applicability=self.config['technique_applicability'],research_sources=self.config['research_sources'],terminal_review=terminal_review,recommendations=recommendations,final_selection=self.config['final_selection'],repeated_measurement_basis='arithmetic mean of each round metric; per-round percentiles retained; not pooled percentiles')
        write_json(self.result_path,result);return result

    def final_stage(self,stage):
        if stage=='cleanup':self.cleanup_trials()
        path=self.root/'search_selection.json'
        if path.exists():
            selected=read_json(path);candidate=self.candidates.get(selected['candidate_id'])
            if not candidate or selected['platform_sha256']!=candidate['platform_sha256']:raise KSEOError('最终选择不属于冻结候选')
        elif stage=='cleanup':candidate=self.candidates['baseline']
        else:raise KSEOError('最终部署前必须完成搜索与选择')
        if stage=='api':
            # Acceptance must use the selected profile, including its cache
            # semantics and gateway admin target. Keep its raw evidence in the
            # parent API directory consumed by ServingRunner.audit().
            from .serving_platform import validate_acceptance_targets
            profile=read_json(Path(candidate['platform_config']))
            acceptance=Path(profile['api_acceptance_config'])
            validate_acceptance_targets(profile,read_json(acceptance))
            runtime=read_json(self.root/'state.json').get('results',{}).get('deploy',{}).get('runtime',{})
            if (runtime.get('candidate_id')!=candidate['id']
                or runtime.get('platform_config_sha256')!=candidate['platform_sha256']
                or runtime.get('endpoint')!=profile['frontend']['base_url'].rstrip('/')+'/v1/completions'):
                raise KSEOError('API验收目标与实际选中部署身份不一致')
            if (self.stage/'api_contract.json').exists():raise KSEOError('已有API原始证据，不覆盖或静默重试')
            env={**os.environ,'PYTHONPATH':str(Path(__file__).resolve().parents[1]),'KSEO_STAGE_DIR':str(self.stage),'KSEO_RESULT_PATH':str(self.result_path)}
            with (self.stage/'execution.log').open('ab') as log:
                process=subprocess.run([sys.executable,'-m','kseo.serving_acceptance','--config',str(acceptance),'--out',str(self.stage)],env=env,cwd=str(self.root),stdout=log,stderr=subprocess.STDOUT,timeout=3600)
            if process.returncode:raise KSEOError('最终选中配置API验收失败，原始记录保留')
            result=read_json(self.result_path)
            if result.get('passed') is not True or result.get('kind')!='measured' or result.get('identity')!=self.identity:raise KSEOError('最终API验收结果身份/状态无效')
            return result
        # Final services use the parent run's registry; candidate resources are frozen
        # in that profile, while the parent holds the whole experiment pool lease.
        result=self.invoke(candidate,stage,self.root,self.stage/'selected-platform')
        if 'runtime' in result:
            result['runtime'].update(candidate_id=candidate['id'],platform_config_sha256=candidate['platform_sha256'])
        if stage=='reproduce':
            for key in ('directory','api_directory'):
                result['reproduction'][key]='selected-platform/'+result['reproduction'][key]
        write_json(self.result_path,result)


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);a=p.parse_args();search=Search(read_json(a.config));stage=os.environ['KSEO_SERVING_STAGE']
    if stage=='search':search.run()
    else:search.final_stage(stage)

if __name__=='__main__':main()
