"""Independently inspect point-start raw evidence; never trust producer PASS flags."""
import hashlib
import json
import math
from pathlib import Path
import re
import signal

from .util import KSEOError


def audit_gateway_quiescence(directory, manifest, policy):
    if policy.get('quiesce_owned_gateway') is not True:
        if (directory / 'gateway-quiescence.json').exists():
            raise KSEOError('网关暂停没有冻结策略授权')
        return None
    value = json.loads((directory / 'gateway-quiescence.json').read_text())
    record = value.get('record', {})
    owned = [p for p in manifest.get('frontend_processes', []) if p.get('name') == 'gateway']
    if (len(owned) != 1 or owned[0] != record
            or value.get('method') != 'SIGSTOP_SIGCONT_OWNED_TEST_GATEWAY'
            or value.get('signals') != [int(signal.SIGSTOP), int(signal.SIGCONT)]):
        raise KSEOError('暂停对象不属于本部署自有网关')
    times = [value.get('suspended_at'), value.get('resumed_at')]
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in times) or not 0 < times[0] <= times[1]:
        raise KSEOError('网关暂停恢复时间无效')
    for name in ('gateway-before', 'gateway-stopped', 'gateway-resumed'):
        stat = (directory / (name + '.stat')).read_text()
        parts = stat.rsplit(')', 1)[1].split()
        args = [v.decode() for v in (directory / (name + '.cmdline')).read_bytes().split(b'\0') if v]
        digest = hashlib.sha256(json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if (int(stat.split(' ', 1)[0]) != record.get('pid') or parts[19] != str(record.get('start_ticks'))
                or digest != record.get('argv_sha256')
                or (parts[0] != 'T' if name == 'gateway-stopped' else parts[0] in ('T', 't', 'Z', 'X'))):
            raise KSEOError('网关原始PID/start ticks/argv或暂停恢复状态不符')
    from .serving_acceptance import gateway_recovered
    if not gateway_recovered(json.loads((directory / 'gateway-before.response').read_text()), times[0]):
        raise KSEOError('暂停前并非健康排空的自有测试网关')
    return dict(pid=record['pid'], start_ticks=str(record['start_ticks']),
                suspended_at=times[0], resumed_at=times[1], same_process=True)


def audit_cache_start(directory, *, case_id, runtime, policy):
    directory = Path(directory).resolve()
    manifest = json.loads((directory / 'manifest.json').read_text())
    if (manifest.get('schema') != 'owned_volatile_backend_restart_v1'
            or manifest.get('case_id') != case_id or manifest.get('policy') != policy
            or not re.fullmatch('[0-9a-f]{32}', manifest.get('epoch', ''))):
        raise KSEOError('逐点冷启动身份或策略不符')
    for key in ('deployment_id', 'image', 'effective_config_sha256', 'gpu_uuids', 'active_gpu_count'):
        if manifest.get('runtime', {}).get(key) != runtime.get(key):
            raise KSEOError('冷启动不属于本次被测部署')
    files = manifest.get('files', {})
    if not {'previous-status.json', 'old-status.json', 'new-status.json', 'group.json', 'backend.log', 'cold-metrics.prom', 'cold-metrics.json'} <= set(files):
        raise KSEOError('冷启动缺少原始进程或缓存证据')
    for name, expected in files.items():
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise KSEOError('冷启动原始证据摘要不符')
    if policy.get('quiesce_owned_gateway') is True:
        required = {'gateway-quiescence.json', 'gateway-before.response'} | {
            name + extension for name in ('gateway-before', 'gateway-stopped', 'gateway-resumed')
            for extension in ('.stat', '.cmdline')}
        if not required <= set(files):
            raise KSEOError('缺少网关健康循环暂停恢复原始证据')
    quiescence = audit_gateway_quiescence(directory, manifest, policy)
    group_raw = (directory / 'group.json').read_bytes()
    group = json.loads(group_raw)
    if hashlib.sha256(group_raw).hexdigest() != policy.get('group_sha256'):
        raise KSEOError('后端组原始配置与冻结策略不符')
    if policy.get('mode') != 'owned_volatile_group' or policy.get('storage') != 'volatile_only':
        raise KSEOError('清零策略未覆盖易失缓存后端组')
    components = {c['name'] for c in group['components']}
    cache_components = policy.get('cache_components', {})
    covered = {name for names in cache_components.values() for name in names}
    if not cache_components.get('gpu') or not covered <= components:
        raise KSEOError('缓存层组件覆盖缺失')
    actual = {'gpu': [], 'lmcache_l1': [], 'mooncake_l2': []}
    for component in group['components']:
        args = component['argv']
        if '--model' in args or ('serve' in args and ('vllm.entrypoints.cli.main' in args or Path(args[0]).name == 'vllm')):
            actual['gpu'].append(component['name'])
        if 'lmcache.cli.main' in args and 'server' in args:
            actual['lmcache_l1'].append(component['name'])
        if Path(args[0]).name == 'mooncake_master':
            actual['mooncake_l2'].append(component['name'])
    if {k: sorted(v) for k, v in actual.items() if v} != {k: sorted(v) for k, v in cache_components.items()}:
        raise KSEOError('并未覆盖每个GPU和外部KV层')
    old = json.loads((directory / 'old-status.json').read_text())
    new = json.loads((directory / 'new-status.json').read_text())
    if (old.get('status') not in ('COMPLETED', 'FAILED') or new.get('status') != 'RUNNING'
            or old.get('owner') != new.get('owner') or old.get('host') != new.get('host')
            or not old.get('owner') or old.get('argv_sha256') != new.get('argv_sha256')
            or new.get('argv_sha256') != policy.get('backend_argv_sha256')
            or not re.fullmatch('[0-9a-f]{64}', new.get('argv_sha256', ''))
            or (old.get('pid'), str(old.get('start_ticks'))) == (new.get('pid'), str(new.get('start_ticks')))
            or manifest['previous_model_command'] == manifest['model_command']):
        raise KSEOError('旧缓存进程未停止或新后端身份无效')
    if (manifest.get('previous_process') != dict(pid=old['pid'], start_ticks=old['start_ticks'])
            or type(old.get('exit_code')) is not int
            or old.get('finished_at', float('inf')) > new.get('started_at', 0)):
        raise KSEOError('旧组退出与新组启动的原始时间/身份不符')
    previous = json.loads((directory / 'previous-status.json').read_text())
    cancel_time = old.get('cancel_requested_at')
    times = [old.get('started_at'), cancel_time, old.get('finished_at'), new.get('started_at')]
    if (previous.get('status') != 'RUNNING'
            or any(previous.get(k) != old.get(k) for k in ('owner', 'host', 'pid', 'start_ticks', 'argv_sha256', 'started_at'))
            or any(type(value) not in (int, float) or not math.isfinite(value) for value in times)
            or not times[0] <= times[1] <= times[2] <= times[3]):
        raise KSEOError('旧组缺少运行到主动取消再退出的完整原始证据')
    for status in (old, new):
        if type(status.get('pid')) is not int or status['pid'] <= 0 or not str(status.get('start_ticks', '')).isdigit():
            raise KSEOError('缺少真实后端PID/start ticks')
    events = []
    for line in (directory / 'backend.log').read_text(errors='replace').splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    started = [e for e in events if e.get('event') == 'component_started']
    if ({e.get('name') for e in started} != components
            or len(started) != len(components)
            or any(type(e.get('pid')) is not int or e['pid'] <= 0 for e in started)
            or len({e['pid'] for e in started}) != len(started)):
        raise KSEOError('并非全部后端/缓存组件重新启动')
    values = {}
    for line in (directory / 'cold-metrics.prom').read_text().splitlines():
        if not line or line.startswith('#'):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        metric = parts[0].split('{', 1)[0]
        if metric in ('vllm:num_requests_running', 'vllm:num_requests_waiting',
                      'vllm:generation_tokens_total', 'vllm:time_to_first_token_seconds_count',
                      'vllm:inter_token_latency_seconds_count'):
            try:
                value = float(parts[-1])
            except ValueError as exc:
                raise KSEOError('冷启动metrics不是有效数值') from exc
            if not math.isfinite(value) or value != 0:
                raise KSEOError('逐点计时前已有推理活动或请求未排空')
            values.setdefault(metric, []).append(value)
    if len(values) != 5:
        raise KSEOError('逐点清零缺少全部原生空闲计数')
    if len({len(v) for v in values.values()}) != 1 or min(map(len, values.values())) < len(cache_components['gpu']):
        raise KSEOError('空闲计数未覆盖全部模型后端')
    metadata = json.loads((directory / 'cold-metrics.json').read_text())
    if metadata.get('http_status') != 200 or metadata.get('sha256') != files['cold-metrics.prom']:
        raise KSEOError('冷启动metrics HTTP证据不符')
    if quiescence and metadata['wall_end'] < quiescence['resumed_at']:
        raise KSEOError('冷缓存metrics必须在同一网关恢复之后采集')
    return dict(passed=True, case_id=case_id, epoch=manifest['epoch'],
                model_command=manifest['model_command'],
                new_process=dict(pid=new['pid'], start_ticks=str(new['start_ticks'])),
                cache_components=cache_components, all_backend_components_restarted=len(components),
                native_idle_counters_zero=True, ready_wall_time=metadata['wall_end'],
                manifest_sha256=hashlib.sha256((directory / 'manifest.json').read_bytes()).hexdigest(),
                gateway_quiescence=quiescence,
                basis='old owned process exited; every volatile backend component fresh; native inference counters zero')


def audit_point_requests(directory, proof, runtime):
    rows = [json.loads(line) for line in (Path(directory) / 'requests.jsonl').read_text().splitlines() if line.strip()]
    if not rows or any(row.get('cache_epoch') != proof['epoch']
                       or row.get('cache_start_sha256') != proof['manifest_sha256']
                       or row.get('deployment_id') != runtime['deployment_id']
                       or type(row.get('wall_start')) not in (int, float)
                       or row['wall_start'] < proof['ready_wall_time'] for row in rows):
        raise KSEOError('性能请求未绑定本点冷启动，或在清空验收前开始')
    return dict(passed=True, requests=len(rows), epoch=proof['epoch'])
