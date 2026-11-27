"""BSEO独立复现：API验收后清空全部KV，再测量并独立复核一个case。"""
from contextlib import contextmanager
from pathlib import Path
import os
import json
import time

from .serving_cache_evaluator import audit_cache_start, audit_point_requests
from .serving_evaluator import audit_case, matches_report
from .serving_measure import run_case, audit_observation
from .util import KSEOError, file_digest, read_json, write_json


@contextmanager
def _action(platform, name, *, point, phase):
    previous = platform.stage
    directory = previous / name
    directory.mkdir(exist_ok=False)
    updates = dict(KSEO_RESULT_PATH=str(directory / 'result.json'),
                   KSEO_CACHE_POINT=point, KSEO_OBSERVATION_PHASE=phase)
    saved = {key: os.environ.get(key) for key in updates}
    platform.stage = directory
    os.environ.update(updates)
    try:
        yield directory
    finally:
        platform.stage = previous
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _accepted(path, identity):
    result = read_json(path / 'result.json')
    if result.get('kind') != 'measured' or result.get('passed') is not True or result.get('identity') != identity:
        raise KSEOError('独立复现生命周期结果身份或状态无效')
    return result


def run_cold_reproduction(platform, case, manifest_path, runtime, identity):
    """不复用API的暖缓存；所有新证据保留在本次复现stage内。"""
    if platform.task.get('workflow') != 'best':
        raise KSEOError('逐点冷复现入口只用于BSEO')
    stage = platform.stage
    out = stage / 'reproduction-case'
    if out.exists():
        raise KSEOError('已有复现case证据，禁止覆盖或原地重试')
    phase = 'independent-reproduction-' + case['id']
    reset_started = time.perf_counter()
    with _action(platform, 'reproduction-cache-start', point=case['id'], phase=phase) as cold_stage:
        from .serving_cache_start import restart_point
        restart_point(platform, case['id'])
    cold = _accepted(cold_stage, platform.identity)
    detail = cold.get('cache_start', {})
    cold_dir = (cold_stage / detail.get('directory', '')).resolve()
    if (not cold_dir.is_relative_to(cold_stage.resolve())
            or file_digest(cold_dir / 'manifest.json') != detail.get('sha256')
            or cold.get('runtime') != runtime):
        raise KSEOError('独立复现冷KV证据目录、摘要或实际部署不符')
    proof = audit_cache_start(cold_dir, case_id=case['id'], runtime=runtime,
                             policy=platform.config['benchmark_cache_start'])
    reset_seconds = time.perf_counter() - reset_started
    point_identity = {**identity, 'trial_id': 'independent-reproduction',
                      'deployment_id': runtime['deployment_id'],
                      'cache_epoch': proof['epoch'], 'cache_start_sha256': proof['manifest_sha256']}
    start_timing = dict(started_wall_time=time.time(), started_monotonic=time.perf_counter())
    with _action(platform, 'reproduction-observe-start', point=case['id'], phase=phase) as start_dir:
        platform.observe_start()
    start_timing.update(finished_wall_time=time.time(), finished_monotonic=time.perf_counter())
    write_json(start_dir / 'controller_timing.json', start_timing)
    start = _accepted(start_dir, platform.identity)
    try:
        summary = run_case(case, Path(manifest_path).parent, out, runtime['endpoint'],
                           gpu_count=runtime['active_gpu_count'], identity=point_identity,
                           metrics_url=runtime['endpoint'].rsplit('/v1/', 1)[0] + '/metrics')
    finally:
        stop_timing = dict(started_wall_time=time.time(), started_monotonic=time.perf_counter())
        with _action(platform, 'reproduction-observe-stop', point=case['id'], phase=phase) as stop_dir:
            platform.observe_stop()
        stop_timing.update(finished_wall_time=time.time(), finished_monotonic=time.perf_counter())
        write_json(stop_dir / 'controller_timing.json', stop_timing)
    stop = _accepted(stop_dir, platform.identity)
    first, last = start['runtime'], stop['runtime']
    if (not first.get('key') or first.get('key') != last.get('key')
            or first.get('phase') != phase or last.get('phase') != phase
            or first.get('stopped') is not False or last.get('stopped') is not True
            or Path(first.get('directory', '')).resolve() != (start_dir / 'observation').resolve()
            or first.get('directory') != last.get('directory')):
        raise KSEOError('独立复现监控未绑定本case采样器')
    rows = [json.loads(line) for line in (out / 'requests.jsonl').read_text().splitlines() if line.strip()]
    if (not rows or start_timing['started_wall_time'] < proof['ready_wall_time']
            or start_timing['finished_monotonic'] > min(row['start_monotonic'] for row in rows)
            or stop_timing['started_monotonic'] < max(row['end_monotonic'] for row in rows)):
        raise KSEOError('独立复现监控未覆盖清KV后的全部请求')
    raw = audit_case(out, case, dataset_root=Path(manifest_path).parent,
                     gpu_count=runtime['active_gpu_count'], expected_identity=point_identity,
                     require_protocol=True, require_metrics=True)
    if not raw['passed'] or not matches_report(raw, summary):
        raise KSEOError('独立复现case原始指标未通过重算')
    binding = audit_point_requests(out, proof, runtime)
    observation = audit_observation(Path(last['directory']), [key.split(':', 1)[1] for key in runtime['gpu_uuids']])
    if not observation['passed']:
        raise KSEOError('独立复现GPU采样或模型日志未通过独立验收')
    details = dict(cache_start=dict(directory=str(cold_dir.relative_to(platform.root)), independent=proof),
                   cache_start_path_basis='run_directory', reset_seconds=reset_seconds,
                   observation=dict(start_directory=str(start_dir.relative_to(platform.root)),
                                    stop_directory=str(stop_dir.relative_to(platform.root)),
                                    directory=str(Path(last['directory']).relative_to(platform.root)),
                                    key=last['key'], independent=observation),
                   observation_path_basis='run_directory',
                   independent=dict(passed=True, case=raw, request_binding=binding),
                   cache_protocol='independent_owned_volatile_group_restart_after_api')
    write_json(stage / 'reproduction_cold_audit.json', details)
    return summary, details
