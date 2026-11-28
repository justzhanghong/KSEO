"""独立复核已完成最终部署case；保留原身份，只省略对应的重复模型请求。"""
from pathlib import Path
import ast
import os
import subprocess
import sys
import uuid

from .util import KSEOError, digest, file_digest, read_json, write_json
from .serving_handoff import checked, configuration_signature, group_configuration, task_asset


def service_core_inventory(task,profile):
    """核对实际服务入口及其本地导入；审计器变动不重标为模型服务变动。"""
    platform=read_json(task_asset(task,profile));group=group_configuration(task,platform)
    pending=[]
    for argv in [platform['backend']['argv'],*[c['argv'] for c in group['components']]]:
        if '-m' in argv:
            module=argv[argv.index('-m')+1]
            if module=='kseo' or module.startswith('kseo.'):pending.append(module)
    if not pending:raise KSEOError('无法识别自有模型服务源码入口')
    root=Path(task['source_dir']).resolve();files={}
    while pending:
        module=pending.pop()
        if '.' in module:pending.append(module.rsplit('.',1)[0])
        relative='src/'+module.replace('.','/')+'.py';path=root/relative
        if not path.is_file():relative='src/'+module.replace('.','/')+'/__init__.py';path=root/relative
        if relative in files:continue
        if not path.is_file() or not path.resolve().is_relative_to(root):raise KSEOError('自有模型服务源码缺失或越界')
        files[relative]=file_digest(path);tree=ast.parse(path.read_text());package=module if path.name=='__init__.py' else module.rsplit('.',1)[0]
        for node in ast.walk(tree):
            names=[]
            if isinstance(node,ast.Import):names=[a.name for a in node.names if a.name=='kseo' or a.name.startswith('kseo.')]
            elif isinstance(node,ast.ImportFrom):
                base=node.module or ''
                if node.level:
                    parts=package.split('.');base='.'.join(parts[:len(parts)-node.level+1]+([base] if base else []))
                if base=='kseo' or base.startswith('kseo.'):
                    names=[base]
                    if node.module is None:names+=[base+'.'+a.name for a in node.names if a.name!='*']
            pending.extend(names)
    return files


def retained_cases(task, scope, legal):
    entries=scope.get('retained_final_cases',{})
    if not isinstance(entries,dict) or not set(entries)<=set(legal):
        raise KSEOError('保留的最终case须属于完整合法速度设计')
    result={}
    reference=Path(__file__).resolve().parents[2]/'examples/adapters/serving_final_evidence.py'
    for cid,entry in entries.items():
        if set(entry)!={'review_contract'}:raise KSEOError('最终case保留须显式冻结独立复核合同')
        review_path=task_asset(task,checked(entry['review_contract']));review=read_json(review_path)
        if (review.get('schema')!='serving_final_retrospective_review_v1' or review.get('case_id')!=cid
                or review.get('case_kind')!='benchmark'):raise KSEOError('最终case独立复核合同身份不符')
        names=('reviewer_source','original_registration','original_parent_task','original_audit','original_state','original_selection')
        files={name:task_asset(task,checked(review[name])) for name in names}
        if file_digest(files['reviewer_source'])!=file_digest(reference):
            raise KSEOError('保留case必须使用当前冻结的独立最终证据审计器')
        registration=read_json(files['original_registration']);original_task=read_json(files['original_parent_task'])
        root=Path(registration['run_directory']).resolve();original=read_json(files['original_audit']);state=read_json(files['original_state'])
        if (Path(registration['task_path']).resolve()!=files['original_parent_task']
                or files['original_state']!=root/'state.json' or files['original_selection']!=root/'search_selection.json'
                or not state['status'].endswith('_CLEANED') or state['contract_sha256']!=digest(original_task)):
            raise KSEOError('保留case未绑定已结束并归属清理的原任务')
        identity=original['identity'];runtime=original['runtime']
        if (original_task.get('workflow')!='best' or original_task.get('mode')!='measured'
                or original_task.get('execution_phase','full')!='full' or identity['run_id']!=state['run_id']
                or identity['contract_sha256']!=digest(original_task)):
            raise KSEOError('保留case需要原Best full任务及原始测量身份')
        if any(task['inputs'][key]!=original_task['inputs'][key] for key in ('model','model_revision','workload_sha256','image')):
            raise KSEOError('保留case的模型、镜像或负载已变化')
        if any(identity[key]!=original_task['inputs'][key] for key in ('model_revision','workload_sha256','image','source_sha256')):
            raise KSEOError('保留case原版本身份与原任务不符')
        if (original['case_kind']!='benchmark' or original['case_id']!=cid or digest(original['case'])!=digest(legal[cid])
                or original['raw_directory']!=str(root/'benchmark'/cid/'attempt-1')
                or original['registration']!=review['original_registration']):
            raise KSEOError('保留case原始定义、路径或注册不符')
        if (runtime['active_gpu_count']!=original_task['resources']['gpu_count']
                or runtime['active_gpu_count']!=task['resources']['gpu_count']
                or set(runtime['gpu_uuids'])!=set(task['resources']['keys'])):
            raise KSEOError('保留case的实际GPU分母或硬件不符')
        selection=read_json(files['original_selection'])
        if (selection['platform_sha256']!=runtime['platform_config_sha256']
                or file_digest(Path(selection['platform_config']))!=selection['platform_sha256']):
            raise KSEOError('保留case所选部署配置摘要不符')
        if configuration_signature(original_task,selection['platform_config'])!=configuration_signature(task,task['platform_config']):
            raise KSEOError('部署参数已变化，不能省略对应最终代表case')
        core=service_core_inventory(task,task['platform_config'])
        if core!=service_core_inventory(original_task,selection['platform_config']):
            raise KSEOError('模型服务入口或本地依赖源码已变化，不能省略对应代表case')
        if (not original.get('cache_start') or original.get('api_scope')!='full'
                or original.get('task_file_sha256')!=file_digest(files['original_parent_task'])):
            raise KSEOError('保留case缺少完整API、冷缓存或原任务证明')
        result[cid]=dict(review_path=review_path,review=review,original=original,root=root,
                         original_task=original_task,service_core_sha256=digest(core),signature_sha256=digest(configuration_signature(task,task['platform_config'])))
    return result


def audit_retained_cases(task,scope,legal,directory):
    records=retained_cases(task,scope,legal)
    if not records:return []
    if directory is None:raise KSEOError('保留case须提供任务内的独立复核材料目录')
    directory=Path(directory).resolve();directory.mkdir(parents=True,exist_ok=True);rows=[]
    for cid,record in records.items():
        review=record['review'];root=record['root'];folder=directory/uuid.uuid4().hex;folder.mkdir()
        output=folder/'audit.json'
        argv=[sys.executable,str(checked(review['reviewer_source'])),'--registration',str(checked(review['original_registration'])),
              '--stop-stage',str(root/'steps'/('observe_stop-benchmark-'+cid)),'--kind','benchmark','--case',cid,
              '--review-contract',str(record['review_path']),'--out',str(output)]
        with (folder/'review.log').open('x') as log:
            process=subprocess.run(argv,env={**os.environ,'PYTHONPATH':'','PYTHONDONTWRITEBYTECODE':'1'},stdout=log,stderr=subprocess.STDOUT)
        write_json(folder/'process.json',dict(argv=argv,actual_returncode=process.returncode,model_requests_sent=0))
        if process.returncode!=0:raise KSEOError('保留case独立原件复核失败；不重新发送模型请求: '+cid)
        fresh=read_json(output);old=record['original']
        keys=('identity','runtime','case_kind','case_id','case','raw_directory','statistics','summary','physical',
              'cache_start','api_passed','api_scope','evidence','task_file_sha256','source_sha256')
        if (fresh.get('retrospective_review') is not True or fresh.get('kind')!='measured'
                or fresh.get('role')!='evaluator' or fresh.get('passed') is not True
                or any(fresh[k]!=old[k] for k in keys)
                or fresh.get('auditor_source_sha256')!=review['reviewer_source']['sha256']
                or fresh.get('review_contract')!=dict(path=str(record['review_path']),sha256=file_digest(record['review_path']))):
            raise KSEOError('保留case独立复核与冻结原始证据不一致')
        for name,expected in fresh['evidence'].items():checked(dict(path=str(root/name),sha256=expected))
        rows.append(dict(case_id=cid,kind='preserved_selected_final_case',original_identity=fresh['identity'],
                         original_runtime=fresh['runtime'],statistics=fresh['statistics'],cache_start=fresh['cache_start'],
                         physical=fresh['physical'],original_audit=review['original_audit'],review_contract=dict(path=str(record['review_path']),sha256=file_digest(record['review_path'])),
                         reviewer_source=review['reviewer_source'],independent_recomputed_sha256=file_digest(output),
                         deployment_configuration_sha256=record['signature_sha256'],service_core_sha256=record['service_core_sha256'],new_model_requests=0,
                         current_deployment_measurement=False,scope='原测量保持原版本和GPU身份；不合并计算不同部署的吞吐或容量'))
    return rows
