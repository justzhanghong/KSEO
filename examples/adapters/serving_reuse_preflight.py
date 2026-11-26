"""复用观测超时后仍完成的原校验命令；不把RUNNING或部分结果当通过。"""
from pathlib import Path
import hashlib
import json
import math


def read(path):
    return json.loads(Path(path).read_text())


def sha(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            result.update(block)
    return result.hexdigest()


def worker_argv_digest(value):
    # 与已部署serving_allocation worker的原始JSON序列化逐字节相同。
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def validate_certificate(config, current_task, root):
    root = Path(root).resolve()

    def bound(value):
        item = Path(value)
        path = (item if item.is_absolute() else root / item).resolve()
        if not path.is_relative_to(root):
            raise ValueError('恢复证据必须位于当前任务根内')
        checksum = sha(path)
        if not any(Path(row['path']).resolve() == path and row['sha256'] == checksum for row in current_task['assets'].values()):
            raise ValueError('恢复证据缺少冻结摘要或已经改变')
        return path

    old_task_path = bound(config['previous_task'])
    old = read(old_task_path)
    if old.get('mode') != 'measured' or current_task.get('mode') != 'measured' or old.get('workflow') != current_task.get('workflow'):
        raise ValueError('恢复来源必须是同一真实Workflow')
    if old['inputs'] != current_task['inputs'] or old['source_dir'] != current_task['source_dir'] or old['resources'] != current_task['resources']:
        raise ValueError('复用校验时模型、源码、镜像、负载和资源必须相同')
    platform_path = bound(config['previous_platform'])
    if platform_path != bound(old['platform_config']):
        raise ValueError('旧合同声明的平台与提供的原平台证据不一致')
    if sha(platform_path) != sha(bound(current_task['platform_config'])):
        raise ValueError('预检平台配置发生变化')
    profile = read(platform_path)
    previous_report = read(bound(config['previous_report']))
    if (previous_report.get('kind') != 'measured' or previous_report.get('status') != 'INCOMPLETE' or previous_report.get('cleanup_passed') is not True
            or previous_report.get('error') != 'allocation command observation timeout'
            or previous_report.get('cases') or previous_report.get('deployments')
            or previous_report.get('source_sha256') != old['inputs']['source_sha256']
            or previous_report.get('model_revision') != old['inputs']['model_revision']):
        raise ValueError('只复用部署前观测超时且清理通过的预检阶段')
    request_path = bound(config['command_request'])
    status_path = bound(config['command_status'])
    request = read(request_path)
    status = read(status_path)
    output = bound(config['verification_output'])
    if (status.get('status') != 'COMPLETED' or type(status.get('exit_code')) is not int or status['exit_code'] != 0
            or status.get('owner') != profile['worker_owner'] or status.get('host') != current_task['expected_node']):
        raise ValueError('原校验命令尚未成功终态或worker身份不符')
    stamps = [status.get('started_at'), status.get('finished_at')]
    if (any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0 for value in stamps)
            or stamps[1] < stamps[0] or type(status.get('pid')) is not int or status['pid'] < 1
            or not str(status.get('start_ticks', '')).isdigit() or int(status['start_ticks']) < 1):
        raise ValueError('原校验进程身份或时间顺序无效')
    expected_argv = profile['model_verify_argv'] + ['--manifest', profile['model_manifest'], '--out', str(output)]
    patch_path = bound(profile['runtime_patch_manifest']) if profile.get('runtime_patch_manifest') else None
    if patch_path:
        expected_argv += ['--runtime-patch-manifest', str(patch_path)]
    inventory_path = None
    if profile.get('runtime_overlay_manifest'):
        overlay = read(bound(profile['runtime_overlay_manifest']))
        inventory_path = bound(overlay['integrity_manifest'])
        if sha(inventory_path) != overlay['integrity_manifest_sha256']:
            raise ValueError('运行环境文件清单身份变化')
        expected_argv += ['--runtime-inventory', str(inventory_path)]
    if (request.get('owner') != profile['worker_owner'] or request.get('argv') != expected_argv
            or request.get('env') != profile['backend']['env'] or request.get('cwd') != str(output.parent)
            or status.get('argv_sha256') != worker_argv_digest(expected_argv)):
        raise ValueError('复用命令不等于原完整校验argv和环境')
    for argument in profile['model_verify_argv']:
        if Path(argument).suffix == '.py':
            checker = bound(argument)
            if not any(Path(row['path']).resolve() == checker and row['sha256'] == sha(checker) for row in old['assets'].values()):
                raise ValueError('原独立文件校验器未在原合同冻结')
    model_path = bound(profile['model_manifest'])
    if sha(model_path) != current_task['inputs']['model_revision']:
        raise ValueError('模型文件清单不属于当前模型')
    result = read(output)

    def complete_checks(section, expected_paths, name):
        checks = section.get('checks', [])
        paths = [item.get('path') for item in checks]
        if (not expected_paths or len(expected_paths) != len(set(expected_paths))
                or section.get('passed') is not True or len(paths) != len(set(paths)) or set(paths) != set(expected_paths)
                or any(item.get('passed') is not True for item in checks)):
            raise ValueError(name + '逐文件完整校验缺失或失败')
        return len(paths)

    counts = dict(model=complete_checks(result, [item['path'] for item in read(model_path)['files']], '模型'))
    if patch_path:
        counts['runtime_patch'] = complete_checks(result.get('runtime_patch', {}), [item['path'] for item in read(patch_path)['changed_files']], '运行时补丁')
    if inventory_path:
        counts['runtime_inventory'] = complete_checks(result.get('runtime_inventory', {}), [item['path'] for item in read(inventory_path)['files']], '运行环境')
    return dict(kind='measured', scope='reused_completed_file_verification_with_fresh_resource_checks_required',
        passed=True, counts=counts, verification_sha256=sha(output), command_sha256=sha(request_path),
        command_status_sha256=sha(status_path), previous_task_sha256=sha(old_task_path),
        previous_observation_error=previous_report['error'], source_sha256=current_task['inputs']['source_sha256'],
        command_pid=status['pid'], command_start_ticks=str(status['start_ticks']), command_finished_at=status['finished_at'])


def preflight_with_completed_verification(platform, certificate):
    """完整文件校验明确标记为复用；归属、配置、资源和模型元数据重新查询。"""
    from kseo.serving_platform import validate_acceptance_targets
    from kseo.util import write_json
    if certificate.get('passed') is not True:
        raise ValueError('没有完整原命令校验证据')
    config, task = platform.config, platform.task
    validate_acceptance_targets(config, read(config['api_acceptance_config']))
    actual = platform.client.assert_owned(platform.allocation)
    if actual['status'] != 2 or actual['image'] != task['inputs']['image']:
        raise ValueError('恢复时AIHub资源状态或镜像已变化')
    write_json(platform.stage / 'inventory.json', platform.client.inventory())
    write_json(platform.stage / 'allocation.json', actual)
    hardware = read(config['hardware_manifest'])
    available = {hardware['hostname'] + ':' + line.split(',')[2].strip() for line in hardware['nvidia_smi']['stdout'].splitlines() if line.strip()}
    if not set(task['resources']['keys']) <= available:
        raise ValueError('恢复资源不属于原硬件快照')
    model = read(config['model_manifest'])
    for row in model['files']:
        path = Path(model['resolved_path']) / row['path']
        if not path.is_file() or path.stat().st_size != row['bytes']:
            raise ValueError('恢复时模型文件元数据发生变化')
    write_json(platform.stage / 'reused_verification.json', certificate)
    return platform.emit(True, checks=dict(all_accessible_clusters_discovered=True, hardware_identity=True,
        model_shards_present=True, completed_file_verification_reused=True), reused_verification=certificate,
        runtime=dict(allocation_id=platform.allocation['training_id'], active_gpu_count=platform.resources['gpu_count'],
                     allocated_gpu_count=actual['sku_cnt'] * actual['instances']))
