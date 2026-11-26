"""只读关联BSEO逐请求raw与同次部署的原样网关日志，核对实际实例分布。"""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
import datetime
import hashlib
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_text())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def rows(path):
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def owned_path(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError('测量目录超出声明运行')
    return path


def gateway_log_for_deployment(run, trial_root, runtime, expected_identity):
    """由唯一且完整匹配的部署收据定位日志，保留初部署与oracle后新部署。"""
    run = run.resolve()
    trial_root = owned_path(run, trial_root)
    deployment_id = runtime.get('deployment_id')
    if (not isinstance(deployment_id, str) or not deployment_id
            or deployment_id in ('.', '..') or Path(deployment_id).name != deployment_id):
        raise ValueError('部署ID不是安全目录标识')
    matches = []
    for phase in ('deploy', 'benchmark_deploy'):
        path = owned_path(run, trial_root / phase / 'result.json')
        if not path.is_file():
            continue
        raw = path.read_bytes()
        receipt = json.loads(raw)
        if receipt.get('runtime', {}).get('deployment_id') != deployment_id:
            continue
        if (receipt.get('kind') != 'measured' or receipt.get('passed') is not True
                or receipt.get('runtime') != runtime
                or not isinstance(receipt.get('identity'), dict)
                or any(receipt['identity'].get(key) != value for key, value in expected_identity.items())):
            raise ValueError('部署生命周期收据与当前运行身份或runtime不匹配')
        matches.append((phase, path, hashlib.sha256(raw).hexdigest()))
    if len(matches) != 1:
        raise ValueError('需要唯一匹配当前部署的生命周期收据')
    phase, receipt_path, receipt_sha256 = matches[0]
    log = owned_path(run, trial_root / phase / ('deployment-' + deployment_id)
                     / 'gateway/logs/gateway_requests.jsonl')
    if not log.is_file():
        raise ValueError('匹配部署的原始网关日志缺失')
    return log, dict(phase=phase, result_path=str(receipt_path.relative_to(run)),
                     result_sha256=receipt_sha256)


def match_routes(raw, logs, *, planned, deployment_id, allowed_backends, protocol):
    """只匹配推理请求；同ID的分词、健康与API压力请求不充当性能请求。"""
    if type(planned) is not int or planned < 1 or not allowed_backends:
        raise ValueError('路由审计需要正请求分母及非空后端集合')
    expected_path = '/v1/messages' if protocol == 'kseo_messages_v1' else '/v1/completions'
    if protocol not in ('kseo_messages_v1', 'openai_completions_v1'):
        raise ValueError('未知性能协议')
    ids = [row['request_id'] for row in raw]
    if len(ids) != planned or len(set(ids)) != planned:
        raise ValueError('正式raw请求分母或唯一性不符')
    if any(row.get('status') != 'completed' or row.get('http_status') != 200 or row.get('deployment_id') != deployment_id for row in raw):
        raise ValueError('raw失败或部署身份不一致')
    selected = defaultdict(list)
    for event in logs:
        if event.get('event') == 'request' and event.get('request_id') in ids and event.get('path') == expected_path:
            selected[event['request_id']].append(event)
    if any(len(events) > 1 for events in selected.values()):
        raise ValueError('相同正式请求存在重复推理路由记录')
    missing = sorted(set(ids) - set(selected))
    matched = [selected[identifier][0] for identifier in ids if identifier in selected]
    for event in matched:
        if event.get('backend_id') not in allowed_backends or event.get('http_status') != 200 or event.get('error') is not None:
            raise ValueError('实际网关推理存在未知后端、非200或代理错误')
    counts = Counter(event['backend_id'] for event in matched)
    return dict(passed=not missing, status='COMPLETE' if not missing else 'PENDING_GATEWAY_LOG',
        planned=planned, joined_requests=len(matched), missing_request_ids=missing,
        configured_backends=sorted(allowed_backends), backend_request_counts=dict(sorted(counts.items())),
        unused_configured_backends=sorted(set(allowed_backends) - set(counts)),
        route_reasons=dict(Counter(event.get('route_reason') for event in matched)),
        matched_events_sha256=digest(matched), matched_events=matched,
        scope='实际推理路由次数；不将分布直接解释为GPU利用率或KV共享收益。')


def audit(run):
    run = run.resolve()
    task, state = read(run / 'task.json'), read(run / 'state.json')
    if task.get('mode') != 'measured' or task.get('workflow') != 'best':
        raise ValueError('仅接受真实BSEO搜索运行')
    task_digest = digest(task)
    if state['contract_sha256'] != task_digest:
        raise ValueError('当前运行与冻结任务身份不一致')
    for asset in task['assets'].values():
        if sha(Path(asset['path'])) != asset['sha256']:
            raise ValueError('冻结输入文件摘要变化')
    search_path = Path(task['search_contract'])
    search = read(search_path)
    candidate_configs = {candidate['id']: candidate for candidate in search['candidates']}
    dataset_path = Path(task['dataset_manifest'])
    if sha(dataset_path) != task['inputs']['workload_sha256']:
        raise ValueError('负载manifest身份变化')
    cases = {case['id']: case for case in read(dataset_path)['cases']}
    result = dict(kind='measured_routing_audit', passed=True, task_sha256=sha(run / 'task.json'), auditor_sha256=sha(Path(__file__)),
        source_sha256=task['inputs']['source_sha256'], model_revision=task['inputs']['model_revision'],
        workload_sha256=task['inputs']['workload_sha256'], cases={}, final_best_acceptance=False,
        scope='只读原始网关日志并按同一部署/逐请求ID关联；不修改网关、不重跑模型、不替代API/性能独立验收。')
    for trial in read(run / 'search_state.json')['trials']:
        if not trial.get('cases'):
            continue
        candidate = candidate_configs[trial['candidate_id']]
        platform_path = Path(candidate['platform_config'])
        if sha(platform_path) != candidate['platform_sha256']:
            raise ValueError('候选平台身份变化')
        platform = read(platform_path)
        runtime = trial['deployment']
        deployment_id = runtime['deployment_id']
        if Path(deployment_id).name != deployment_id:
            raise ValueError('部署ID不是目录标识')
        if set(runtime['gpu_uuids']) != set(platform['resources']['keys']) or runtime['image'] != task['inputs']['image']:
            raise ValueError('实际活动GPU或镜像与冻结候选不符')
        trial_root = owned_path(run, trial['directory'])
        expected_deployment_identity = dict(run_id=state['run_id'], workflow='best', contract_sha256=task_digest,
            **{key: task['inputs'][key] for key in ('source_sha256', 'model_revision', 'workload_sha256', 'image')})
        log_path, deployment_binding = gateway_log_for_deployment(
            run, trial_root, runtime, expected_deployment_identity)
        log_data = log_path.read_bytes()
        log_events = []
        for index, line in enumerate(log_data.splitlines()):
            try:
                log_events.append(json.loads(line))
            except json.JSONDecodeError:
                if index != len(log_data.splitlines()) - 1 or log_data.endswith(b'\n'):
                    raise ValueError('网关日志中间出现损坏行')
        backends = {row['id'] for row in platform['frontend']['gateway_config']['backends']['backends']}
        for cid, record in trial['cases'].items():
            case = cases[cid]
            directory = owned_path(run, record['directory'])
            summary = read(directory / 'summary.json')
            raw_path = directory / 'requests.jsonl'
            if sha(raw_path) != summary['raw_sha256'] or summary != record['summary']:
                raise ValueError('性能raw或摘要与已登记case不一致')
            if (summary.get('passed') is not True or record.get('independent', {}).get('passed') is not True
                    or any(summary.get(key) != case['requests'] for key in ['planned', 'terminal', 'success'])):
                raise ValueError('本审计只确认已完成且独立统计通过的性能case')
            raw = list(rows(raw_path))
            expected = dict(run_id=state['run_id'], trial_id='group-' + str(trial['group']) + '-' + candidate['id'],
                candidate_id=candidate['id'], group=trial['group'], contract_sha256=task_digest, case_id=cid)
            if any(any(row.get(key) != value for key, value in expected.items()) for row in raw):
                raise ValueError('逐请求身份与本次候选/重复组不符')
            protocol = case.get('protocol', 'openai_completions_v1')
            point = match_routes(raw, log_events, planned=case['requests'], deployment_id=deployment_id,
                allowed_backends=backends, protocol=protocol)
            point.update(candidate_id=candidate['id'], group=trial['group'], case_id=cid, protocol=protocol,
                active_gpu_count=runtime['active_gpu_count'], raw_sha256=sha(raw_path),
                gateway_log_sha256_at_observation=hashlib.sha256(log_data).hexdigest(),
                gateway_log_path=str(log_path.relative_to(run)), deployment_id=deployment_id,
                deployment_receipt=deployment_binding)
            result['cases'][str(trial['group']) + ':' + candidate['id'] + ':' + cid] = point
            result['passed'] = result['passed'] and point['passed']
    result.update(completed_cases=len(result['cases']), joined_requests=sum(row['joined_requests'] for row in result['cases'].values()),
        status='PASS' if result['cases'] and result['passed'] else 'PENDING',
        observed_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
    result['passed'] = bool(result['cases']) and result['passed']
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error('不覆盖既有审计；每次使用新的过程文件')
    result = audit(args.run_dir)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({key: result[key] for key in ['kind', 'status', 'passed', 'completed_cases', 'joined_requests', 'final_best_acceptance']}, ensure_ascii=False))
    return 0 if result['passed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
