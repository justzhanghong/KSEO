"""Restart the owned volatile backend group before one BSEO measurement point."""
import json
from contextlib import contextmanager
import os
from pathlib import Path
import signal
import time
import urllib.request
import uuid

from .serving_measure import snapshot_metrics
from .util import KSEOError, file_digest, read_json, write_json


def group_policy(config):
    policy = config.get('benchmark_cache_start', {})
    if policy.get('mode') != 'owned_volatile_group' or policy.get('storage') != 'volatile_only':
        raise KSEOError('逐点冷启动需要声明整个自有易失KV后端组；外部持久池不能假定已清空')
    if config.get('frontend', {}).get('gateway_config') and policy.get('quiesce_owned_gateway') is not True:
        raise KSEOError('有网关的冷点必须冻结自有网关健康循环，防止重入探针预置KV')
    args = config['backend']['argv']
    from .serving_verification import worker_argv_digest
    if policy.get('backend_argv_sha256') != worker_argv_digest(args):
        raise KSEOError('逐点缓存策略未冻结后端启动命令')
    if '-m' not in args or args[args.index('-m') + 1] != 'kseo.serving_group' or '--config' not in args:
        raise KSEOError('逐点冷启动只接受可完整重启的自有serving_group')
    path = Path(args[args.index('--config') + 1])
    if policy.get('group_sha256') != file_digest(path):
        raise KSEOError('逐点缓存策略未冻结实际后端组')
    group = read_json(path)
    actual = {'gpu': [], 'lmcache_l1': [], 'mooncake_l2': []}
    for component in group['components']:
        argv = component['argv']
        if '--model' in argv or ('serve' in argv and ('vllm.entrypoints.cli.main' in argv or Path(argv[0]).name == 'vllm')):
            actual['gpu'].append(component['name'])
        if 'lmcache.cli.main' in argv and 'server' in argv:
            actual['lmcache_l1'].append(component['name'])
        if Path(argv[0]).name == 'mooncake_master':
            actual['mooncake_l2'].append(component['name'])
    actual = {k: sorted(v) for k, v in actual.items() if v}
    declared = policy.get('cache_components', {})
    if (not actual.get('gpu') or actual != {k: sorted(v) for k, v in declared.items()}
            or bool(actual.get('lmcache_l1')) != bool(actual.get('mooncake_l2'))):
        raise KSEOError('冷启动声明必须覆盖全部GPU、LMCache和Mooncake缓存组件')
    for component in group['components']:
        argv = component['argv']
        if component['name'] in actual.get('lmcache_l1', []):
            if '--l2-adapter' not in argv or any('persist' in v or 'nvme' in v for v in argv):
                raise KSEOError('仅支持本后端组内的内存KV池，持久层需独立清理adapter')
            adapter = json.loads(argv[argv.index('--l2-adapter') + 1])
            if adapter.get('class_name') != 'MooncakeMPAdapter':
                raise KSEOError('未知外部缓存层不能以进程重启冒充清空')
            address = adapter['adapter_params']['setup']['master_server_addr']
            masters = [c for c in group['components'] if c['name'] in actual.get('mooncake_l2', [])]
            if not any(address == str(c['ready_tcp'][0]) + ':' + str(c['ready_tcp'][1]) for c in masters):
                raise KSEOError('Mooncake主服务不属于被重启的自有后端组')
    return path, group, policy


def frozen_parent_group(config, task):
    """Validate cold-start parent metadata before any model or remote action."""
    path, group, policy = group_policy(config)
    frozen = [a for a in task['assets'].values() if Path(a['path']).resolve() == path.resolve()]
    if len(frozen) != 1 or file_digest(path) != frozen[0]['sha256']:
        raise KSEOError('冷启动后端组必须在父任务中独立冻结')
    return path, group, policy


def process_snapshot(record):
    root = Path('/proc') / str(record['pid'])
    stat = (root / 'stat').read_bytes()
    fields = stat.decode().rsplit(')', 1)[1].split()
    if fields[19] != str(record['start_ticks']):
        raise KSEOError('自有网关PID已复用，不能发信号')
    return stat, (root / 'cmdline').read_bytes(), fields[0]


@contextmanager
def held_gateway(platform, directory, deployment, policy):
    if not platform.config['frontend'].get('gateway_config'):
        yield
        return
    records = [p for p in deployment['local_processes'] if p.get('name') == 'gateway']
    components = [p for p in platform.config['frontend']['components'] if p.get('name') == 'gateway']
    if (policy.get('quiesce_owned_gateway') is not True or len(records) != 1 or len(components) != 1
            or records[0]['port'] != components[0]['port'] or not platform.alive(records[0])):
        raise KSEOError('只能暂停本部署按身份登记的唯一自有网关')
    from .serving_acceptance import gateway_recovered
    acceptance = read_json(Path(platform.config['api_acceptance_config']))
    deadline = time.monotonic() + acceptance.get('gateway_recovery_timeout_seconds', 360)
    index = 0
    while True:
        with urllib.request.urlopen(acceptance['gateway_admin_url'].rstrip('/') + '/gateway/backends', timeout=15) as response:
            body = response.read(); status = response.status
        (directory / f'gateway-drain-{index}.response').write_bytes(body)
        if status == 200 and gateway_recovered(json.loads(body), time.time()):
            break
        if time.monotonic() >= deadline:
            raise KSEOError('暂停前网关未排空，不开始清KV')
        index += 1
        time.sleep(.5)
    (directory / 'gateway-before.response').write_bytes(body)
    if status != 200 or not gateway_recovered(json.loads(body), time.time()):
        raise KSEOError('暂停前网关必须健康且没有在途请求')
    record = records[0]
    def capture(name):
        stat, cmdline, state = process_snapshot(record)
        (directory / (name + '.stat')).write_bytes(stat)
        (directory / (name + '.cmdline')).write_bytes(cmdline)
        return state
    if capture('gateway-before') in ('T', 't', 'Z', 'X'):
        raise KSEOError('自有网关并非正常运行状态')
    suspended = False
    evidence = dict(record=record, method='SIGSTOP_SIGCONT_OWNED_TEST_GATEWAY',
                    suspended_at=time.time(), signals=[int(signal.SIGSTOP), int(signal.SIGCONT)])
    try:
        os.kill(record['pid'], signal.SIGSTOP); suspended = True
        deadline = time.monotonic() + 5
        while capture('gateway-stopped') != 'T':
            if time.monotonic() >= deadline:raise KSEOError('自有网关未暂停，不能开始清KV')
            time.sleep(.01)
        yield
    finally:
        if suspended:
            process_snapshot(record)
            os.kill(record['pid'], signal.SIGCONT)
            deadline = time.monotonic() + 5
            while capture('gateway-resumed') in ('T', 't'):
                if time.monotonic() >= deadline:raise KSEOError('自有网关没有恢复')
                time.sleep(.01)
            evidence['resumed_at'] = time.time()
            write_json(directory / 'gateway-quiescence.json', evidence)


def restart_point(platform, case_id):
    if not case_id or Path(case_id).name != case_id:
        raise KSEOError('逐点冷启动缺少安全case ID')
    path, group, policy = frozen_parent_group(platform.config, platform.task)
    active = [d for d in platform.state['deployments'] if not d.get('stopped')]
    if len(active) != 1:
        raise KSEOError('逐点冷启动需要唯一自有部署')
    deployment = active[0]
    if not all(platform.alive(p) for p in deployment['local_processes']):
        raise KSEOError('原网关或前端身份不健康，不能偷偷重建')
    directory = platform.stage / 'cold-start'
    directory.mkdir(exist_ok=False)
    (directory / 'group.json').write_bytes(path.read_bytes())
    old = deployment['model_command']
    epoch = uuid.uuid4().hex
    with held_gateway(platform, directory, deployment, policy):
        previous = read_json(platform.mailbox / (old + '.status.json'))
        if previous.get('status') != 'RUNNING':
            raise KSEOError('逐点清缓存前旧后端必须仍在运行，不能掩盖已有失败')
        write_json(directory / 'previous-status.json', previous)
        platform.cancel(old)
        stopped = read_json(platform.mailbox / (old + '.status.json'))
        write_json(directory / 'old-status.json', stopped)
        new = platform.queue('model-cache-' + epoch, platform.config['backend']['argv'], platform.config['backend']['env'])
        deployment['model_command'] = new
        deployment.setdefault('cache_epochs', []).append(dict(case_id=case_id, epoch=epoch,
            previous_model_command=old, model_command=new))
        platform.save()
        deadline = time.monotonic() + platform.config['backend'].get('startup_timeout_seconds', 1800)
        while not platform.backend_ready():
            status = platform.mailbox / (new + '.status.json')
            if status.exists() and read_json(status)['status'] in ('COMPLETED', 'FAILED', 'REJECTED'):
                raise KSEOError('冷启动后端组启动失败，保留该点失败证据')
            if time.monotonic() >= deadline:
                raise KSEOError('逐点后端冷启动超时，不发送性能请求')
            time.sleep(1)
    if platform.config['frontend'].get('gateway_config'):
        from .serving_acceptance import gateway_recovered
        acceptance = read_json(Path(platform.config['api_acceptance_config']))
        deadline = time.monotonic() + acceptance.get('gateway_recovery_timeout_seconds', 360)
        index = 0
        while True:
            url = acceptance['gateway_admin_url'].rstrip('/') + '/gateway/backends'
            with urllib.request.urlopen(url, timeout=15) as response:
                body = response.read(); status = response.status
            stamp = time.time()
            (directory / f'gateway-{index}.response').write_bytes(body)
            write_json(directory / f'gateway-{index}.json', dict(http_status=status, wall_time=stamp))
            if status == 200 and gateway_recovered(json.loads(body), stamp):
                break
            if time.monotonic() >= deadline:
                raise KSEOError('原网关未恢复，不测下一个TPGS点')
            index += 1
            time.sleep(.5)
    if not all(platform.alive(p) for p in deployment['local_processes']):
        raise KSEOError('逐点清缓存期间前端进程发生变化')
    current = read_json(platform.mailbox / (new + '.status.json'))
    write_json(directory / 'new-status.json', current)
    (directory / 'backend.log').write_bytes((platform.mailbox / (new + '.log')).read_bytes())
    native = snapshot_metrics(platform.config['frontend']['base_url'].rstrip('/') + '/metrics', directory, 'cold-metrics')
    manifest = dict(schema='owned_volatile_backend_restart_v1', case_id=case_id, epoch=epoch,
        runtime=deployment['runtime'], previous_model_command=old, model_command=new,
        previous_process=dict(pid=previous['pid'], start_ticks=previous['start_ticks']),
        policy=policy, group_sha256=policy['group_sha256'],
        frontend_processes=deployment['local_processes'], native_metrics=native,
        files={p.name: file_digest(p) for p in directory.iterdir() if p.is_file()})
    write_json(directory / 'manifest.json', manifest)
    from .serving_cache_evaluator import audit_cache_start
    audit_cache_start(directory, case_id=case_id, runtime=deployment['runtime'], policy=policy)
    return platform.emit(True, runtime=deployment['runtime'], cache_start=dict(
        directory='cold-start', sha256=file_digest(directory / 'manifest.json'), epoch=epoch))
