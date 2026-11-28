"""保留已接受的完整速度矩阵，只在新最终部署执行冻结的代表性复验。"""
from pathlib import Path
import argparse
import json

from .util import KSEOError, digest, file_digest, read_json, write_json
from .serving_handoff import checked


def benchmark_scope(task, data):
    """没有显式复用合同则保留原全矩阵行为；不静默删减case。"""
    name = task.get('final_benchmark_scope_asset')
    legal = {case['id']: case for case in data['cases'] if case['capability'] == 'SUPPORTED'}
    if name is None:
        return list(legal), None
    if (task.get('workflow') != 'best' or not task.get('final_handoff_asset')
            or task.get('execution_phase', 'full') != 'full' or name not in task['assets']):
        raise KSEOError('代表性复验需要独立冻结的最终交接与速度保留合同')
    scope = read_json(checked(task['assets'][name]))
    if (scope.get('schema') != 'serving_final_benchmark_scope_v1'
            or scope.get('evidence_mode') != 'historical_matrix_with_current_revalidation'
            or scope.get('workload_sha256') != task['inputs']['workload_sha256']
            or not Path(scope.get('historical_root', '')).is_absolute()):
        raise KSEOError('速度保留范围及负载身份不完整')
    selected = scope.get('fresh_case_ids', [])
    if (not selected or len(selected) != len(set(selected)) or not set(selected) <= set(legal)):
        raise KSEOError('代表性复验case必须唯一、合法且属于完整设计')
    from .serving_retained_final import retained_cases
    retained=retained_cases(task,scope,legal)
    if set(selected)&set(retained):raise KSEOError('已保留的有效case不得再次列入新测量')
    coverage = {(legal[c]['body_tokens'], legal[c]['shared_prefix_ratio']) for c in [*selected,*retained]}
    if not {(length, ratio) for length in (65536, 131072) for ratio in (0, .8, .95)} <= coverage:
        raise KSEOError('最终代表性复验必须覆盖64K/128K及0%/80%/95%前缀')
    bundle = read_json(checked(scope['historical_bundle']))
    if (bundle.get('kind') != 'measured' or bundle.get('status') != 'VALID_EXISTING_PERFORMANCE'
            or bundle.get('model_revision') != task['inputs']['model_revision']
            or bundle.get('workload_sha256') != task['inputs']['workload_sha256']
            or set(bundle.get('cases', {})) != set(legal)):
        raise KSEOError('保留矩阵必须覆盖全部合法case并保持原模型及负载')
    sources = {value['source_run'] for value in bundle['cases'].values()}
    if set(scope.get('source_tasks', {})) != sources:
        raise KSEOError('保留矩阵各原运行的任务来源不完整')
    for asset in scope['source_tasks'].values():
        checked(asset)
    return selected, scope


def audit_preserved_matrix(task, data, review_directory=None):
    """从旧HTTP/usage/metrics重新计算，保留每行真实版本及GPU分母。"""
    selected, scope = benchmark_scope(task, data)
    if scope is None:
        raise KSEOError('没有显式速度保留合同')
    from .serving_evaluator import audit_case, matches_report
    legal = {case['id']: case for case in data['cases'] if case['capability'] == 'SUPPORTED'}
    bundle = read_json(checked(scope['historical_bundle']))
    base = Path(scope['historical_root']).resolve()
    source_tasks = {}
    for name, asset in scope['source_tasks'].items():
        path = checked(asset)
        source_tasks[name] = (path.parent, read_json(path))
    rows = []
    for cid, record in bundle['cases'].items():
        original_root, original_task = source_tasks[record['source_run']]
        if (digest(original_task) != record['contract_sha256'] or record['inputs'] != original_task['inputs']
                or digest(legal[cid]) != record['case_spec_sha256']
                or any(record['inputs'][key] != task['inputs'][key] for key in ('model', 'model_revision', 'workload_sha256'))):
            raise KSEOError('保留速度的原任务、模型或case身份不符: ' + cid)
        if record['gpu_count'] != original_task['resources']['gpu_count']:
            raise KSEOError('保留速度必须使用原任务的实际GPU分母: ' + cid)
        directory = (base/record['raw_directory']).resolve()
        if not directory.is_relative_to(original_root):
            raise KSEOError('保留速度原件路径越界')
        if (file_digest(directory/'requests.jsonl') != record['raw_sha256']
                or file_digest(directory/'summary.json') != record['summary_sha256']):
            raise KSEOError('保留速度原件已变化: ' + cid)
        source_data = Path(original_task['dataset_manifest'])
        if file_digest(source_data) != task['inputs']['workload_sha256']:
            raise KSEOError('保留速度负载原件已变化')
        fresh = audit_case(directory, legal[cid], dataset_root=source_data.parent,
                           gpu_count=record['gpu_count'], fixed_output=True,
                           expected_identity=dict(run_id=record['run_id'], contract_sha256=record['contract_sha256']),
                           require_protocol=True, require_metrics=True)
        if not fresh['passed'] or not matches_report(fresh, record['summary']):
            raise KSEOError('保留速度独立原始统计失败: ' + cid)
        rows.append(dict(case_id=cid, original_run_id=record['run_id'], original_inputs=record['inputs'],
                         original_gpu_count=record['gpu_count'], raw_sha256=record['raw_sha256'],
                         summary_sha256=record['summary_sha256'], statistics=fresh))
    from .serving_retained_final import audit_retained_cases
    retained=audit_retained_cases(task,scope,legal,review_directory)
    return dict(kind='preserved_measured', role='evaluator', passed=True,
                scope_sha256=task['assets'][task['final_benchmark_scope_asset']]['sha256'],
                historical_bundle_sha256=scope['historical_bundle']['sha256'],
                historical_cases=len(rows), historical_requests=sum(row['statistics']['terminal'] for row in rows),
                fresh_case_ids=selected, historical_rows=rows, retained_final_rows=retained,
                representative_case_ids=[*selected,*[row['case_id'] for row in retained]],
                current_model_performance_accepted=False, inference_requests_in_this_step=0,
                scope='旧完整矩阵保持各行原版本及GPU数；新最终部署的代表性复验另测，不混算当前吞吐或容量')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise KSEOError('不覆盖已有速度保留审计')
    task = read_json(args.task)
    data_path = Path(task['dataset_manifest'])
    if file_digest(data_path) != task['inputs']['workload_sha256']:
        raise KSEOError('完整数据设计摘要不符')
    result = audit_preserved_matrix(task, read_json(data_path), args.out.parent/'retained-reviews')
    write_json(args.out, result)
    print(json.dumps(dict(passed=True, historical_cases=result['historical_cases'],
                         fresh_cases=len(result['fresh_case_ids']), inference_requests=0)), flush=True)


if __name__ == '__main__':
    main()
