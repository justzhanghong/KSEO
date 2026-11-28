"""只读核验优化归档，交给新合同做最终验证；不重跑搜索或重标历史测量。"""
from pathlib import Path
import argparse
import json
import sys
from urllib.parse import urlsplit, urlunsplit

from .util import KSEOError, digest, file_digest, read_json, write_json


def checked(asset):
    path = Path(asset['path'])
    if not path.is_absolute() or file_digest(path) != asset['sha256']:
        raise KSEOError('handoff冻结资产摘要不符')
    return path.resolve()


def task_asset(task, path):
    path = Path(path).resolve()
    matches = [a for a in task['assets'].values() if Path(a['path']).resolve() == path]
    if not matches or any(checked(a) != path for a in matches):
        raise KSEOError('最终配置及其模型配置文件必须由父合同冻结')
    return path


def group_configuration(task, platform):
    from .serving_cache_start import group_policy
    path, group, _ = group_policy(platform)
    task_asset(task, path)
    return group


def configuration_signature(task, profile_path):
    """部署参数的签名；源码身份另记，不能据此声称新版性能已实测。"""
    profile_path = task_asset(task, profile_path)
    platform = read_json(profile_path)
    source = str(Path(task['source_dir']).resolve())
    contract = str(Path(task['search_contract']).resolve().parent)
    candidate_root = str(profile_path.parent)

    def normalize(value, key=None):
        if isinstance(value, dict):
            return {k: normalize(v, k) for k, v in value.items()}
        if isinstance(value, list):
            result = [normalize(v) for v in value]
            for index, entry in enumerate(value[:-1]):
                if entry in ('--port', '--host'):
                    result[index+1] = '<' + entry[2:] + '>'
            return result
        if not isinstance(value, str):
            return '<port>' if key == 'port' else value
        if key in ('host', 'external_host'):
            return '<host>'
        try:
            url = urlsplit(value)
            if url.scheme in ('http', 'https', 'tcp') and url.netloc:
                return urlunsplit((url.scheme, '<endpoint>', url.path, url.query, url.fragment))
        except ValueError:
            pass
        if value.lstrip().startswith(('{', '[')):
            try:
                return normalize(json.loads(value))
            except (ValueError, TypeError):
                pass
        return value.replace(source, '<serving-source>').replace(candidate_root, '<candidate>').replace(contract, '<contract>')

    group = group_configuration(task, platform)
    configurations = {}
    for component in group['components']:
        argv = component['argv']
        if '--config' in argv:
            path = task_asset(task, argv[argv.index('--config')+1])
            configurations[component['name']] = normalize(read_json(path))
    manifests = {}
    for name in ('model_manifest', 'runtime_patch_manifest', 'runtime_overlay_manifest'):
        if platform.get(name):
            path = task_asset(task, platform[name])
            manifests[name] = file_digest(path)
    return dict(gpu_count=platform['resources']['gpu_count'],
                backend=normalize(platform['backend']), group=normalize(group),
                referenced_configurations=configurations, manifests=manifests,
                frontend=normalize(platform['frontend']),
                cache_policy={k: v for k, v in platform['benchmark_cache_start'].items()
                              if k not in ('group_sha256', 'backend_argv_sha256')})


def validate_contract(task):
    if task.get('workflow') != 'best' or task.get('mode') != 'measured' or task.get('execution_phase', 'full') != 'full':
        raise KSEOError('final_handoff仅用于Best的新full最终验证合同')
    name = task.get('final_handoff_asset')
    if name not in task.get('assets', {}):
        raise KSEOError('需要独立冻结的final_handoff_asset')
    handoff = read_json(checked(task['assets'][name]))
    required = {'source_task', 'source_identity', 'source_registry', 'source_state',
                'source_manifest', 'final_source_manifest', 'source_inventory', 'source_search_process', 'source_cleanup',
                'archive_result', 'review', 'selection'}
    if (handoff.get('schema') != 'serving_final_handoff_v1' or handoff.get('kind') != 'preserved_measured'
            or set(handoff.get('assets', {})) != required or not Path(handoff.get('source_run', '')).is_absolute()):
        raise KSEOError('优化归档合同字段或来源不完整')
    for asset in handoff['assets'].values():
        checked(asset)
    root = Path(handoff['source_run']).resolve()
    fixed = dict(source_task='task.json', source_identity='steps/search/identity.json',
                 source_registry='search_state.json', source_state='state.json',
                 source_search_process='steps/search/process.json')
    if any(checked(handoff['assets'][name]) != root/path for name, path in fixed.items()):
        raise KSEOError('优化归档未绑定原运行的任务、身份、登记及真实搜索进程')
    old_task = read_json(root/'task.json')
    if (old_task.get('workflow') != 'best' or old_task.get('execution_phase') != 'optimization'
            or old_task.get('mode') != 'measured'):
        raise KSEOError('需要原始measured优化合同')
    old_config = read_json(task_asset(old_task, old_task['search_contract']))
    if (old_config.get('execution_phase') != 'optimization' or old_config.get('max_input_tokens') != 100000
            or old_config.get('point_cache_isolation') is not True or old_config.get('require_candidate_api', True) is not True):
        raise KSEOError('交接需要实际输入≤100000、逐点冷启动和核心API门禁的优化归档')
    for key in ('model', 'model_revision', 'workload_sha256', 'image'):
        if task['inputs'][key] != old_task['inputs'][key]:
            raise KSEOError('handoff模型、权重、负载及镜像必须保持来源一致')
    dispatch = read_json(task_asset(task, task['search_contract']))
    if (dispatch.get('execution_phase') != 'final_validation'
            or len(dispatch.get('candidates', [])) != 1 or dispatch['candidates'][0]['id'] != 'baseline'):
        raise KSEOError('最终调度合同只包含已选择的baseline配置，不重新发起搜索')
    candidate = dispatch['candidates'][0]
    profile = task_asset(task, candidate['platform_config'])
    if file_digest(profile) != candidate['platform_sha256']:
        raise KSEOError('最终配置摘要不符')
    from .serving_platform import validate_acceptance_targets
    platform = read_json(profile)
    acceptance = task_asset(task, platform['api_acceptance_config'])
    validate_acceptance_targets(platform, read_json(acceptance), expected_input_scope='full')
    return handoff, old_task, dispatch


def audit_handoff(task):
    """独立复核旧raw、三组成对选择、资源清理与新配置；没有模型请求。"""
    handoff, old_task, dispatch = validate_contract(task)
    root = Path(handoff['source_run']).resolve()
    assets = handoff['assets']
    identity = read_json(checked(assets['source_identity']))
    if (identity['contract_sha256'] != digest(old_task)
            or any(identity[key] != old_task['inputs'][key] for key in ('model_revision','image','workload_sha256','source_sha256'))):
        raise KSEOError('原优化身份与合同不一致')
    manifest = read_json(checked(assets['source_manifest']))
    source_root = Path(manifest['root']).resolve()
    if (source_root != Path(old_task['source_dir']).resolve()
            or manifest['source_sha256'] != old_task['inputs']['source_sha256']
            or digest(manifest['files']) != manifest['source_sha256']):
        raise KSEOError('原优化源码manifest身份不符')
    for name, expected in manifest['files'].items():
        path = (source_root/name).resolve()
        if not path.is_relative_to(source_root) or file_digest(path) != expected:
            raise KSEOError('原优化源码已变化')
    final_manifest = read_json(checked(assets['final_source_manifest']))
    final_root = Path(final_manifest['root']).resolve()
    if (final_root != Path(task['source_dir']).resolve() or digest(final_manifest['files']) != task['inputs']['source_sha256']
            or final_manifest['source_sha256'] != task['inputs']['source_sha256']):
        raise KSEOError('最终验证源码manifest身份不符')
    for name, expected in final_manifest['files'].items():
        path = (final_root/name).resolve()
        if not path.is_relative_to(final_root) or file_digest(path) != expected:
            raise KSEOError('最终验证源码已变化')
    for name in ('serving_handoff.py', 'serving_evaluator.py'):
        path = Path(__file__).with_name(name).resolve()
        if not path.is_relative_to(final_root):
            raise KSEOError('交接Validator不属于冻结的最终验证源码')
        relative = str(path.relative_to(final_root))
        if final_manifest['files'].get(relative) != file_digest(path):
            raise KSEOError('交接Validator没有使用冻结的最终验证源码')
    for asset in old_task['assets'].values():
        checked(asset)
    inventory = read_json(checked(assets['source_inventory']))
    if Path(inventory['root']).resolve() != root:
        raise KSEOError('原运行原件清单目录不符')
    actual = {}
    for path in root.rglob('*'):
        if path.is_file():
            if not path.resolve().is_relative_to(root):
                raise KSEOError('原运行原件路径越界')
            actual[str(path.relative_to(root))] = file_digest(path)
    if actual != inventory['files']:
        raise KSEOError('原运行原件已新增、缺失或变化；禁止重标历史测量')
    state = read_json(checked(assets['source_state']))
    if state['contract_sha256'] != digest(old_task) or not (state['status'].endswith('_CLEANED') or state['status'] == 'OPTIMIZATION_COMPLETE'):
        raise KSEOError('原优化运行必须完成归属清理后交接')
    process = read_json(checked(assets['source_search_process']))
    if process.get('returncode') != 0:
        raise KSEOError('原搜索子进程没有真实wait退出0证明')
    cleanup_path = checked(assets['source_cleanup'])
    cleanup = read_json(cleanup_path)
    if (not cleanup_path.is_relative_to(root) or cleanup.get('kind') != 'measured'
            or cleanup.get('identity') != identity or cleanup.get('passed') is not True
            or cleanup.get('checks', {}).get('owned_services_stopped') is not True):
        raise KSEOError('原优化归属清理原件无效')
    release = cleanup['runtime']['gpu_release_verification']
    released = checked(dict(path=release['path'], sha256=release['sha256']))
    hardware = read_json(released)
    available = {hardware['hostname']+':'+line.split(',')[2].strip()
                 for line in hardware['nvidia_smi']['stdout'].splitlines() if line.strip()}
    queried_uuids = {key.split(':',1)[1] for key in release['queried_gpu_keys']}
    owned_processes = [line for line in hardware['compute_apps']['stdout'].splitlines()
                       if line.strip() and line.split(',')[0].strip() in queried_uuids]
    if (not released.is_relative_to(root) or set(release['queried_gpu_keys']) != set(old_task['resources']['keys'])
            or not set(release['queried_gpu_keys']) <= available
            or release['queried_pool_gpu_count'] != old_task['resources']['gpu_count']
            or release.get('other_provider_gpu_keys') or hardware['nvidia_smi']['returncode'] != 0
            or hardware['compute_apps']['returncode'] != 0 or owned_processes):
        raise KSEOError('原优化GPU空闲与资源释放证明不完整')
    registry = read_json(checked(assets['source_registry']))
    result = read_json(checked(assets['archive_result']))
    old_config = read_json(task_asset(old_task, old_task['search_contract']))
    if result['identity'] != identity or result.get('evidence_mode') != 'preserved_original_measurements':
        raise KSEOError('归档摘要不能冒充新部署测量')
    all_trials = [trial for candidate in result['candidates'] for trial in candidate['trials']]
    key = lambda trial: (trial['candidate_id'], trial['group'])
    if sorted(all_trials, key=key) != sorted(registry['trials'], key=key):
        raise KSEOError('归档候选trial与原运行登记不一致')
    from .serving_evaluator import audit_search
    evidence = {name: assets[name] for name in ('review', 'selection')}
    raw_audit = audit_search(root, old_config, old_task, result, archive_evidence=evidence)
    if not raw_audit['passed']:
        raise KSEOError('原优化独立raw审计失败: ' + ','.join(raw_audit['issues']))
    selected = result['selected']
    if selected != handoff['selected_original_candidate']:
        raise KSEOError('交接选择不符合原冻结目标及独立Pareto规则')
    original = next(c for c in old_config['candidates'] if c['id'] == selected)
    final = dispatch['candidates'][0]
    if configuration_signature(old_task, original['platform_config']) != configuration_signature(task, final['platform_config']):
        raise KSEOError('最终部署参数发生未声明变化，不能复用旧优化选择')
    for name, module in list(sys.modules.items()):
        path = getattr(module, '__file__', None)
        if (name == 'kseo' or name.startswith('kseo.')) and path:
            path = Path(path).resolve()
            if (not path.is_relative_to(final_root)
                    or final_manifest['files'].get(str(path.relative_to(final_root))) != file_digest(path)):
                raise KSEOError('交接审计混入未冻结的KSEO模块')
    return dict(kind='measured_evidence_reuse', role='evaluator', passed=True,
                handoff_sha256=task['assets'][task['final_handoff_asset']]['sha256'],
                source_identity=identity, source_run_status=state['status'],
                source_task_sha256=assets['source_task']['sha256'], source_inventory_sha256=assets['source_inventory']['sha256'],
                original_candidate_id=selected, final_candidate_id='baseline',
                final_platform_config=final['platform_config'], final_platform_sha256=final['platform_sha256'],
                original_source_sha256=old_task['inputs']['source_sha256'], final_source_sha256=task['inputs']['source_sha256'],
                source_search_audit=raw_audit, evidence_mode='preserved_original_measurements',
                inference_requests_in_this_step=0, final_model_acceptance=False,
                scope='优化归档保持原身份；当前步骤仅核验交接，不是新模型部署、精度、性能或稳定性通过')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise KSEOError('不覆盖已有交接审计')
    result = audit_handoff(read_json(args.task))
    write_json(args.out, result)
    print(json.dumps(dict(passed=True, evidence_mode=result['evidence_mode'], inference_requests=0), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
