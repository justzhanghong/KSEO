"""Independent final-case audit; imports only the parent-frozen evaluator source."""
from pathlib import Path
import argparse
import base64
import email.utils
import hashlib
import json
import math
import os
import sys


def read(path):
    return json.loads(Path(path).read_text())


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def asset(path):
    return dict(path=str(Path(path).resolve()), sha256=sha(path))


def checked(value, root=None):
    path = Path(value['path']).resolve()
    assert Path(value['path']).is_absolute() and sha(path) == value['sha256'], 'Frozen evidence changed'
    assert root is None or path.is_relative_to(Path(root).resolve()), 'Evidence escaped its run'
    return path


def validate_registration(path):
    registration = read(path)
    assert registration['schema'] == 'serving_final_report_registration_v1'
    assert registration['workflow'] == 'best' and registration['mode'] == 'measured'
    root = Path(registration['run_directory']).resolve()
    task_path = Path(registration['task_path']).resolve()
    task = read(task_path)
    assert task['workflow'] == 'best' and task['mode'] == 'measured' and task.get('execution_phase', 'full') == 'full'
    assert task.get('final_handoff_asset'), 'Final run must import its original optimization archive'
    assert any(a == asset(path) for a in task['assets'].values()), 'Registration is not frozen by the parent'
    for key in ('bridge_source', 'auditor_source', 'consumer_source'):
        checked(registration[key])
        assert registration[key] in task['assets'].values(), 'External reporting tools must be frozen by the parent'
    for a in task['assets'].values(): checked(a)
    manifest = read(checked(registration['source_manifest']))
    source = Path(manifest['root']).resolve()
    assert source == Path(task['source_dir']).resolve()
    assert digest(manifest['files']) == manifest['source_sha256'] == task['inputs']['source_sha256']
    for name, expected in manifest['files'].items():
        module = (source/name).resolve()
        assert module.is_relative_to(source) and sha(module) == expected
    policy = registration['observation_policy']
    for key in ('max_gpu_sample_gap_seconds', 'max_gpu_boundary_gap_seconds',
                'max_abs_host_clock_offset_seconds', 'max_host_clock_offset_change_seconds',
                'max_controller_clock_shift_seconds'):
        assert type(policy[key]) in (int, float) and math.isfinite(policy[key]) and policy[key] > 0
    return registration, task, root, source


def inspect_physical(value, root, runtime, policy, inspect_probe):
    probe = read(checked(value['probe'], root))
    status = read(checked(value['model_status'], root))
    assert status['status'] == 'RUNNING'
    keys = inspect_probe(probe, status, [key.split(':', 1)[1] for key in runtime['gpu_uuids']])
    begin, end = value['controller_start_wall'], value['controller_end_wall']
    assert end >= begin
    clock = read(checked(value['clock_observation'], root))
    assert clock['url'] == value['clock_url'] and clock['http_status'] == 200
    body = base64.b64decode(clock['body_base64'], validate=True)
    assert hashlib.sha256(body).hexdigest() == clock['body_sha256']
    dates = [v for k, v in clock['headers'] if k.lower() == 'date']
    assert len(dates) == 1
    stamp = email.utils.parsedate_to_datetime(dates[0])
    assert stamp.tzinfo is not None
    assert begin <= clock['controller_start_wall'] <= clock['controller_end_wall'] <= end
    assert value['controller_start_monotonic'] <= clock['controller_start_monotonic'] <= clock['controller_end_monotonic'] <= value['controller_end_monotonic']
    wall_elapsed = clock['controller_end_wall']-clock['controller_start_wall']
    mono_elapsed = clock['controller_end_monotonic']-clock['controller_start_monotonic']
    assert abs(wall_elapsed-mono_elapsed) <= policy['max_controller_clock_shift_seconds']
    # HTTP Date is sampled directly from the owned model-service health route.
    # Worker completion files can be stale in NFS caches for tens of seconds;
    # that visibility delay must not become a false clock-offset interval.
    offsets = [stamp.timestamp()-clock['controller_end_wall'], stamp.timestamp()+2-clock['controller_start_wall']]
    assert all(abs(n) <= policy['max_abs_host_clock_offset_seconds'] for n in offsets), 'Host clock bounds are not qualified'
    assert probe['observed_wall_time']-offsets[1] >= begin-policy['max_gpu_boundary_gap_seconds']
    assert probe['observed_wall_time']-offsets[0] <= end+policy['max_gpu_boundary_gap_seconds']
    parent = read(checked(value['parent'], root))
    stat = parent['stat'].rsplit(')', 1)[1].split()
    assert int(parent['stat'].split(' ', 1)[0]) == parent['pid']
    assert str(parent['start_ticks']) == stat[19] and stat[0] not in ('X', 'Z')
    assert digest(parent['argv']) == parent['argv_sha256']
    return dict(critical=keys, offsets=offsets, probe=probe, parent=parent,
                model_command=value['model_command'], status=status)


def audit_observers(start, stop, before, after, rows, root, runtime, phase, profile_sha, identity, policy):
    from kseo.serving_agentx_auditor import inspect_process_probe
    from kseo.serving_measure import audit_observation
    first, last = read(start/'result.json'), read(stop/'result.json')
    start_time, stop_time = read(start/'lifecycle_timing.json'), read(stop/'lifecycle_timing.json')
    for stage, value, timing in [('observe_start', first, start_time), ('observe_stop', last, stop_time)]:
        assert value['kind'] == 'measured' and value['passed'] is True and value['identity'] == identity
        assert timing['identity'] == identity and timing['stage'] == stage and timing['phase'] == phase
        assert timing['returncode'] == 0 and timing['platform_config_sha256'] == profile_sha
        assert timing['finished_monotonic'] >= timing['started_monotonic']
    a, b = first['runtime'], last['runtime']
    assert a['key'] == b['key'] and a['phase'] == b['phase'] == phase
    assert a['stopped'] is False and b['stopped'] is True and a['directory'] == b['directory']
    directory = Path(b['directory']).resolve()
    assert directory == start/'observation' and directory.is_relative_to(root)
    assert start_time['finished_monotonic'] <= min(r['start_monotonic'] for r in rows)
    assert stop_time['started_monotonic'] >= max(r['end_monotonic'] for r in rows)
    observation = audit_observation(directory, [key.split(':', 1)[1] for key in runtime['gpu_uuids']])
    assert observation['passed'], 'GPU/log observation failed'
    for path in (before, after):
        value = read(path)
        assert value['schema'] == 'serving_final_physical_v1' and value['phase'] == phase and value['runtime'] == runtime
    left = inspect_physical(read(before), root, runtime, policy, inspect_process_probe)
    right = inspect_physical(read(after), root, runtime, policy, inspect_process_probe)
    assert left['critical'] == right['critical'], 'Critical backend processes changed during this case'
    assert left['model_command'] == right['model_command'] and left['probe']['host'] == right['probe']['host']
    assert all(left['parent'][k] == right['parent'][k] for k in ('pid', 'start_ticks', 'argv_sha256')), 'Workflow parent process changed during the case'
    center = lambda v: sum(v)/2
    assert abs(center(left['offsets'])-center(right['offsets'])) <= policy['max_host_clock_offset_change_seconds']
    start_physical, stop_physical = read(before), read(after)
    assert start_physical['controller_end_monotonic'] <= min(r['start_monotonic'] for r in rows)
    assert stop_physical['controller_start_monotonic'] >= max(r['end_monotonic'] for r in rows)
    offsets = [r['wall_start']-r['start_monotonic'] for r in rows]+[r['wall_end']-r['end_monotonic'] for r in rows]
    assert max(offsets)-min(offsets) <= policy['max_controller_clock_shift_seconds']
    gpu = [json.loads(line) for line in (directory/'gpu.jsonl').read_text().splitlines()]
    assert len(gpu) >= 2
    gaps = [b['wall_time']-a['wall_time'] for a, b in zip(gpu, gpu[1:])]
    assert all(0 < n <= policy['max_gpu_sample_gap_seconds'] for n in gaps)
    conservative_low = min(left['offsets']+right['offsets'])
    conservative_high = max(left['offsets']+right['offsets'])
    gpu_offsets = [row['wall_time']-row['monotonic'] for row in gpu]
    assert max(gpu_offsets)-min(gpu_offsets) <= policy['max_controller_clock_shift_seconds']
    assert gpu[0]['wall_time']-conservative_high >= start_time['started_wall_time']-policy['max_gpu_boundary_gap_seconds']
    assert gpu[-1]['wall_time']-conservative_low <= stop_time['finished_wall_time']+policy['max_gpu_boundary_gap_seconds']
    assert gpu[0]['wall_time']-conservative_low <= min(r['wall_start'] for r in rows)+policy['max_gpu_boundary_gap_seconds']
    assert gpu[-1]['wall_time']-conservative_high >= max(r['wall_end'] for r in rows)-policy['max_gpu_boundary_gap_seconds']
    return dict(passed=True, observation=observation, maximum_sample_gap_seconds=max(gaps),
                clock_offset_bounds_seconds=[conservative_low, conservative_high],
                critical_processes=len(left['critical']), no_observed_backend_restart=True,
                controller_start=start_time, controller_stop=stop_time)


def api_evidence_files(api_directory):
    """完整协议证据清单；仅排除真实客户端的私有配置和临时目录。"""
    root=Path(api_directory).resolve()
    def failed(error):
        raise AssertionError('无法枚举API协议证据: '+str(error)) from error
    paths=[]
    for folder,dirs,files in os.walk(root,topdown=True,onerror=failed,followlinks=False):
        base=Path(folder);parts=base.relative_to(root).parts
        if len(parts)==3 and parts[0]=='clients':
            dirs[:]=[name for name in dirs if name not in ('config','tmp')]
        for name in dirs+files:
            path=base/name
            if path.is_symlink():raise AssertionError('API协议证据不能含符号链接')
        paths.extend(base/name for name in files)
    return sorted(paths)


def retrospective_binding(path, registration_path, task, root, kind, case_id):
    """新审计合同读取已结束轮次；原任务和原失败结果不作修改。"""
    review=read(path)
    assert review['schema']=='serving_final_retrospective_review_v1'
    assert review['reviewer_source']==asset(__file__)
    assert review['original_registration']==asset(registration_path)
    assert review['original_parent_task']==asset(read(registration_path)['task_path'])
    assert kind==review['case_kind']=='benchmark' and case_id==review['case_id']
    state=read(checked(review['original_state'],root))
    assert checked(review['original_state'],root)==root/'state.json'
    assert state['status'].endswith('_CLEANED') and state['contract_sha256']==digest(task)
    selected=checked(review['original_selection'],root)
    assert selected==root/'search_selection.json'
    original=read(checked(review['original_audit']))
    assert original['kind']=='measured' and original['role']=='evaluator' and original['passed'] is True
    assert original['registration']==asset(registration_path) and original['case_kind']==kind and original['case_id']==case_id
    assert original['identity']['run_id']==state['run_id']
    assert original['raw_directory']==str(root/kind/case_id/'attempt-1')
    for name,expected in original['evidence'].items():checked(dict(path=str(root/name),sha256=expected),root)
    return review,original


def audit(registration_path, stop_stage, kind, case_id, review_contract=None):
    registration, task, root, source = validate_registration(registration_path)
    prior=None
    if review_contract is None:
        assert Path(__file__).resolve() == checked(registration['auditor_source'])
    else:
        review,prior=retrospective_binding(review_contract,registration_path,task,root,kind,case_id)
    assert read(root/'task.json') == task
    sys.path.insert(0, str(source/'src'))
    from kseo.serving_evaluator import audit_case, matches_report
    from kseo.serving_acceptance import audit_api
    from kseo.serving_cache_evaluator import audit_cache_start, audit_point_requests
    from kseo.serving_preserved_performance import benchmark_scope
    state = read(root/'state.json')
    assert state['contract_sha256'] == digest(task)
    identity = dict(run_id=state['run_id'], workflow='best', contract_sha256=digest(task),
                    **{k: task['inputs'][k] for k in ('model_revision', 'image', 'workload_sha256', 'source_sha256')})
    runtime = state['results']['deploy']['runtime']
    selected = read(root/'search_selection.json')
    profile_path = Path(selected['platform_config'])
    assert sha(profile_path) == selected['platform_sha256'] == runtime['platform_config_sha256']
    assert runtime['candidate_id'] == selected['candidate_id'] and runtime['image'] == task['inputs']['image']
    profile = read(profile_path)
    assert set(runtime['gpu_uuids']) == set(profile['resources']['keys']) == set(task['resources']['keys'])
    assert runtime['active_gpu_count'] == len(set(runtime['gpu_uuids'])) == task['resources']['gpu_count']
    dataset = Path(task['dataset_manifest'])
    assert sha(dataset) == task['inputs']['workload_sha256']
    data = read(dataset)
    assert kind in ('benchmark', 'stability')
    if kind == 'benchmark':
        ids, _ = benchmark_scope(task, data)
        assert case_id in ids
        case = next(c for c in data['cases'] if c['id'] == case_id)
        phase = 'benchmark-'+case_id
    else:
        case = data['stability']
        assert case_id == case['id'] and case['requests'] == 1200
        phase = 'stability'
    stop_stage = Path(stop_stage).resolve()
    assert stop_stage.is_relative_to(root/'steps')
    stop = stop_stage/'selected-platform'
    stop_result = read(stop/'result.json')
    assert stop_result['identity'] == identity and stop_result['runtime']['phase'] == phase
    candidates = []
    for path in (root/'steps').glob('observe_start-*/selected-platform/result.json'):
        value = read(path)
        if value['runtime']['phase'] == phase and value['runtime']['key'] == stop_result['runtime']['key']:
            candidates.append(path.parent)
    assert len(candidates) == 1
    start = candidates[0]
    raw_dir = root/kind/case_id/'attempt-1'
    summary = read(raw_dir/'summary.json')
    expected = dict(run_id=identity['run_id'], trial_id='best-final', contract_sha256=digest(task))
    cold = None
    cold_parent = None
    if kind == 'benchmark':
        cold_parent = root/'steps'/('cache_start-'+case_id)
        detail = read(cold_parent/'result.json')['cache_start']
        cold_dir = (cold_parent/'selected-platform'/detail['directory']).resolve()
        assert cold_dir.is_relative_to(cold_parent) and sha(cold_dir/'manifest.json') == detail['sha256']
        cold = audit_cache_start(cold_dir, case_id=case_id, runtime=runtime, policy=profile['benchmark_cache_start'])
        audit_point_requests(raw_dir, cold, runtime)
        expected.update(deployment_id=runtime['deployment_id'], cache_epoch=cold['epoch'], cache_start_sha256=cold['manifest_sha256'])
    statistics = audit_case(raw_dir, case, dataset_root=dataset.parent, gpu_count=runtime['active_gpu_count'],
                            fixed_output=kind == 'benchmark', expected_identity=expected, require_protocol=True, require_metrics=True)
    assert statistics['passed'] and matches_report(statistics, summary), 'Final raw statistics failed independent audit'
    rows = [json.loads(line) for line in (raw_dir/'requests.jsonl').read_text().splitlines()]
    if kind == 'stability':
        assert len(rows) == len({row['request_id'] for row in rows}) == 1200
    api = audit_api(root/'steps/api')
    assert api['passed'] and read(root/'steps/api/api_contract.json').get('input_scope', 'full') == 'full'
    assert read(root/'steps/api/result.json')['identity'] == identity
    before = start.parent/'physical'/'proof.json'
    after = stop_stage/'physical'/'proof.json'
    for path in (before, after):
        parent = read(checked(read(path)['parent'], root))
        assert read(path)['clock_url'] == profile['backend']['health_url']
        argv = parent['argv']
        assert '-m' in argv and argv[argv.index('-m')+1:argv.index('-m')+3] == ['kseo', 'best']
        assert Path(argv[argv.index('best')+1]).resolve() == Path(registration['task_path']).resolve()
        assert Path(argv[argv.index('--run-dir')+1]).resolve() == root
    physical = audit_observers(start, stop, before, after, rows, root, runtime, phase,
                               selected['platform_sha256'], identity, registration['observation_policy'])
    if cold:
        assert physical['controller_start']['started_wall_time'] >= cold['ready_wall_time']
        for path in (before, after):
            value = read(path)
            status = read(checked(value['model_status'], root))
            assert value['model_command'] == cold['model_command']
            assert status['pid'] == cold['new_process']['pid'] and str(status['start_ticks']) == str(cold['new_process']['start_ticks'])
    # The outer stop adapter is still waiting for report acknowledgement.
    # Its process.json and reporting/* are not yet terminal measurement inputs.
    folders = [raw_dir, root/'steps/api', start.parent, stop, stop_stage/'physical']
    if cold_parent: folders.append(cold_parent)
    evidence = {str(p.relative_to(root)): sha(p) for folder in folders
                for p in (api_evidence_files(folder) if folder == root/'steps/api' else sorted(folder.rglob('*'))) if p.is_file()}
    manifest = read(checked(registration['source_manifest']))
    for name, module in list(sys.modules.items()):
        p = getattr(module, '__file__', None)
        if (name == 'kseo' or name.startswith('kseo.')) and p:
            p = Path(p).resolve()
            assert p.is_relative_to(source) and manifest['files'].get(str(p.relative_to(source))) == sha(p)
    result=dict(kind='measured', role='evaluator', passed=True, registration=asset(registration_path),
                identity=identity, runtime=runtime, case_kind=kind, case_id=case_id, case=case,
                raw_directory=str(raw_dir), statistics=statistics, summary=summary, physical=physical,
                cache_start=cold, api_passed=True, api_scope='full', evidence=evidence,
                task_file_sha256=sha(registration['task_path']), auditor_source_sha256=sha(__file__),
                source_sha256=task['inputs']['source_sha256'], final_model_acceptance=False,
                scope='One current final-deployment performance or 1200-sample case; production and complete workflow acceptance remain separate')
    if prior is not None:
        for key in ('identity','runtime','case_kind','case_id','case','raw_directory','statistics','summary',
                    'physical','cache_start','api_passed','api_scope','evidence','task_file_sha256','source_sha256'):
            assert result[key]==prior[key],'Retrospective raw/physical audit differs from its frozen original: '+key
        result.update(retrospective_review=True,review_contract=asset(review_contract),
                      original_case_audit=review['original_audit'],original_registered_auditor=registration['auditor_source'],
                      scope='Read-only independent review of an originally completed case; original version/GPU retained, not a new deployment measurement or original workflow completion')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--registration', type=Path, required=True)
    parser.add_argument('--stop-stage', type=Path, required=True)
    parser.add_argument('--kind', choices=('benchmark', 'stability'), required=True)
    parser.add_argument('--case', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--review-contract',type=Path,help='只读复核已结束轮次的显式冻结合同；不重新发送推理请求')
    args = parser.parse_args()
    assert not args.out.exists()
    result = audit(args.registration, args.stop_stage, args.kind, args.case,args.review_contract)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps(dict(passed=True, case=args.case, requests=result['statistics']['terminal'])), flush=True)


if __name__ == '__main__': main()
