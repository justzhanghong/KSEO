"""冻结样本对到实例的局部oracle adapter；正式API/速度仍走原网关。"""
import argparse
from collections import Counter
import gzip
import hashlib
import json
import os
from pathlib import Path


def read(path):
    return json.loads(Path(path).read_text())


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def save(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def inside(root, value):
    path = Path(value)
    path = (path if path.is_absolute() else root / path).resolve()
    if not path.is_relative_to(root):
        raise ValueError('输出或数据路径越出任务根')
    return path


def prepare(config_path, run, out, identity, endpoint):
    """校验实际任务、唯一候选、初始部署及完整冻结分配；不发请求。"""
    run, out = Path(run).resolve(), Path(out).resolve()
    task = read(run / 'task.json')
    root = Path(os.environ['KSEO_TASK_ROOT']).resolve()
    inside(root, run)
    inside(run, out)
    if task.get('mode') != 'measured' or task.get('workflow') != 'best' or task.get('purpose') != 'formal' or task.get('acceptance_profile') != 'serving_v1':
        raise ValueError('样本对oracle只接受measured Best serving_v1合同')
    state = read(run / 'state.json')
    expected = dict(run_id=state['run_id'], workflow='best', contract_sha256=digest(task), **task['inputs'])
    if state.get('workflow') != 'best' or state.get('contract_sha256') != expected['contract_sha256'] or any(identity.get(k) != v for k, v in expected.items()):
        raise ValueError('oracle身份与冻结任务不符')
    if identity.get('role') != 'local-evaluator' or identity.get('trial_id') != out.parent.name:
        raise ValueError('oracle角色或trial身份不符')

    def bound(value, checksum=None):
        path = inside(root, value)
        actual = sha(path)
        assets = task.get('assets', {}).values()
        if checksum is not None and actual != checksum or not any(Path(a['path']).resolve() == path and a['sha256'] == actual for a in assets):
            raise ValueError('oracle冻结asset摘要不符')
        return path

    config_path = bound(config_path)
    config = read(config_path)
    search = read(bound(task['search_contract']))
    trials = read(run / 'search_state.json')['trials']
    matches = [t for t in trials if (run / t['directory']).resolve() == out.parent]
    if len(matches) != 1:
        raise ValueError('oracle必须属于唯一实际trial')
    trial = matches[0]
    candidates = [c for c in search['candidates'] if c['id'] == trial['candidate_id']]
    if len(candidates) != 1:
        raise ValueError('oracle候选不属于冻结搜索')
    candidate = candidates[0]
    profile_path = bound(candidate['platform_config'], candidate['platform_sha256'])
    if Path(config['platform_config']).resolve() != profile_path or config['platform_sha256'] != sha(profile_path):
        raise ValueError('oracle平台不是当前候选')
    profile = read(profile_path)
    contract_path = bound(candidate['oracle_contract'], candidate['oracle_contract_sha256'])
    if Path(config['oracle_contract']).resolve() != contract_path or config['oracle_contract_sha256'] != sha(contract_path):
        raise ValueError('oracle校准合同不是原冻结合同')
    contract = read(contract_path)
    dataset = bound(contract['dataset'], contract['dataset_sha256'])
    bound(contract['control'], contract['control_sha256'])
    receipt_path = inside(run, out.parent / 'deploy/result.json')
    receipt = read(receipt_path)
    runtime = receipt.get('runtime', {})
    recorded = [t for t in [trial.get('deployment'), trial.get('validation_deployment')] if t and t.get('deployment_id') == identity.get('deployment_id')]
    if not recorded or any(t != runtime for t in recorded) or receipt.get('kind') != 'measured' or receipt.get('passed') is not True or receipt.get('identity') != expected:
        raise ValueError('oracle缺少当前初始部署的measured凭据')
    resources = profile['resources']
    if (runtime.get('image') != task['inputs']['image'] or runtime.get('gpu_uuids') != resources['keys']
            or runtime.get('active_gpu_count') != resources['gpu_count'] or len(set(resources['keys'])) != resources['gpu_count']
            or not set(resources['keys']) <= set(task['resources']['keys'])
            or runtime.get('endpoint') != endpoint or endpoint != profile['frontend']['base_url'].rstrip('/') + '/v1/completions'):
        raise ValueError('oracle GPU/镜像/统一入口身份不符')
    effective = digest(dict(backend=profile['backend'], frontend=profile['frontend'],
        runtime_patch_sha256=sha(bound(profile['runtime_patch_manifest'])) if profile.get('runtime_patch_manifest') else None,
        runtime_overlay_sha256=sha(bound(profile['runtime_overlay_manifest'])) if profile.get('runtime_overlay_manifest') else None))
    if runtime.get('effective_config_sha256') != effective:
        raise ValueError('oracle实际有效配置与冻结平台不符')
    backends = profile['frontend']['gateway_config']['backends']['backends']
    targets = {b['id']: b['root_url'].rstrip('/') + '/v1/completions' for b in backends}
    if not targets or len(targets) != len(backends) or len(set(targets.values())) != len(targets):
        raise ValueError('oracle后端身份为空或重复')
    from urllib.parse import urlsplit
    for url in targets.values():
        parsed = urlsplit(url)
        if parsed.scheme not in ['http', 'https'] or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('oracle只接受冻结模型服务HTTP目标')
    with gzip.open(dataset, 'rt', encoding='utf-8') as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    assignments = config['assignments']
    ids = [row['request_id'] for row in rows]
    if (len(set(ids)) != len(ids) or set(assignments) != set(ids)
            or set(assignments.values()) != set(targets) or config.get('policy') != 'frozen_sample_pair_assignment_v1'):
        raise ValueError('oracle分配必须完整覆盖原样本及全部实例')
    counts = Counter((assignments[row['request_id']], len(row['payload']['prompt'])) for row in rows)
    lengths = {len(row['payload']['prompt']) for row in rows}
    if any(max(counts[b, n] for b in targets) - min(counts[b, n] for b in targets) > 1
           or min(counts[b, n] for b in targets) < 1 for n in lengths):
        raise ValueError('oracle每个输入长度必须在全部实例均衡覆盖')
    return dict(root=root, run=run, out=out, task=task, config=config, config_path=config_path,
        contract=contract, contract_path=contract_path, dataset=dataset, rows=rows, targets=targets,
        runtime=runtime, identity=identity, deployment_receipt_sha256=sha(receipt_path))


def audit(context, result_path):
    """不信任聚合passed；原oracle重算全部HTTP，再核对冻结实例分配。"""
    from kseo.serving_evaluator import audit_next_token_oracle
    original = audit_next_token_oracle(result_path, context['contract_path'], context['identity'])
    result = read(result_path)
    if (result.get('kind') != 'measured' or result.get('contract_sha256') != sha(context['contract_path']) or result.get('pair_config_sha256') != sha(context['config_path'])
            or result.get('deployment_receipt_sha256') != context['deployment_receipt_sha256']):
        raise ValueError('oracle样本对配置或部署凭据摘要不符')
    pairs = result.get('pair_bindings', [])
    expected = {r['request_id']: r for r in context['rows']}
    if len(pairs) != len(expected) or {p['sample_id'] for p in pairs} != set(expected):
        raise ValueError('oracle样本对分母缺失或重复')
    by_request = {r['request_id']: r for r in result['records']}
    records_seen = set()
    for index, pair in enumerate(pairs):
        sample_id = pair['sample_id']
        backend = context['config']['assignments'][sample_id]
        target_path = inside(context['out'], pair['capture_target_path'])
        if sha(target_path) != pair['capture_target_sha256']:
            raise ValueError('oracle目标记录摘要改变')
        target = read(target_path)
        if (target.get('backend_id') != backend or target.get('endpoint') != context['targets'][backend]
                or target.get('sample_sha256') != digest(expected[sample_id]) or target.get('identity') != context['identity']):
            raise ValueError('oracle实际采集目标与冻结分配不符')
        for phase in ['cold', 'warm']:
            key = sample_id + '-' + phase
            record = by_request[key]
            prefix = Path(pair['capture_target_path']).parent
            if not all(Path(record[field]).parent == prefix for field in ['response', 'metadata']):
                raise ValueError('oracle同一cold/warm必须属于固定实例采集目录')
            response = read(inside(context['out'], record['response']))
            if response.get('model') != expected[sample_id]['payload']['model']:
                raise ValueError('oracle实际响应模型不符')
            records_seen.add(key)
    if records_seen != set(by_request):
        raise ValueError('oracle记录不属于唯一冻结样本对')
    return dict(kind='measured', passed=original['passed'], original_oracle_audit=original,
        sample_pairs=len(pairs), responses=len(by_request), assignment_counts=dict(Counter(context['config']['assignments'].values())),
        identity=context['identity'], pair_config_sha256=sha(context['config_path']),
        source_scope='原校准样本、分布/功能/冷warm门禁全部保留；仅局部oracle显式按实例分配，不代表网关性能或完整精度。')


def capture(context, result_path):
    from kseo.serving_oracle import capture as original_capture, compare, functional_check
    out = context['out']
    if result_path.exists() or (out / 'pairs').exists():
        raise ValueError('已有oracle证据，禁止覆盖或原地重试')
    (out / 'pairs').mkdir()
    samples, records, evidence, pairs = {}, [], [], []
    for index, item in enumerate(context['rows']):
        sample = item['request_id']
        backend = context['config']['assignments'][sample]
        pair_dir = out / 'pairs' / f'{index:03}'
        pair_dir.mkdir()
        subset = pair_dir / 'input.jsonl.gz'
        with gzip.open(subset, 'wt', encoding='utf-8') as stream:
            stream.write(json.dumps(item, ensure_ascii=False) + '\n')
        target_path = pair_dir / 'capture_target.json'
        save(target_path, dict(kind='measured_capture_target', identity=context['identity'],
            sample_id=sample, sample_sha256=digest(item), backend_id=backend, endpoint=context['targets'][backend]))
        observed, captured, files = original_capture(subset, pair_dir, context['targets'][backend])
        if set(samples) & set(observed):
            raise ValueError('oracle采集样本重复')
        samples.update(observed)
        for record in captured:
            records.append({**record, **{key: str((pair_dir / record[key]).relative_to(out)) for key in ['response', 'metadata']}})
        evidence.extend(dict(path=str((pair_dir / f['path']).relative_to(out)), sha256=f['sha256']) for f in files)
        pairs.append(dict(sample_id=sample, capture_target_path=str(target_path.relative_to(out)), capture_target_sha256=sha(target_path)))
    contract = context['contract']
    control = read(contract['control'])
    comparison = compare(samples, control['samples'], contract)
    functional = functional_check(samples, context['dataset'], contract)
    result = dict(protocol='next-token-distribution-v1', kind='measured', identity=context['identity'],
        passed=comparison['passed'] and functional['passed'], comparison=comparison, functional=functional,
        records=records, raw_evidence=evidence, accuracy_status='not_evaluated', contract_sha256=sha(context['contract_path']),
        pair_config_sha256=sha(context['config_path']), deployment_receipt_sha256=context['deployment_receipt_sha256'], pair_bindings=pairs)
    save(result_path, result)
    independent = audit(context, result_path)
    save(out / 'pair_independent.json', independent)
    if result['passed'] is not True or independent['passed'] is not True:
        raise ValueError('oracle原始分布、功能或样本对独立检查失败')
    return independent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--endpoint', required=True)
    parser.add_argument('--audit-only', action='store_true')
    args = parser.parse_args()
    result_path = Path(os.environ['KSEO_RESULT_PATH']).resolve()
    identity = read(os.environ['KSEO_IDENTITY_PATH'])
    context = prepare(args.config, Path(os.environ['KSEO_RUN_DIR']), result_path.parent, identity, args.endpoint)
    independent = audit(context, result_path) if args.audit_only else capture(context, result_path)
    if args.audit_only:
        save(result_path.parent / 'pair_independent_reaudit.json', independent)
    print(json.dumps(dict(passed=independent['passed'], sample_pairs=independent['sample_pairs'], responses=independent['responses']), ensure_ascii=False))
    return 0 if independent['passed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
