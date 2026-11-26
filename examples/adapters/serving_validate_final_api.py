"""同冻结部署配置的新服务执行补充API验收，适用于DSEO和BSEO。

所有环境信息来自显式参数和父合同；等待阶段不发送模型请求。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path


def read(path):
    return json.loads(path.read_text())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def active_gpu_count(runtime):
    """旧版没有active_gpu_count字段，实际UUID清单仍是必需部署证据。"""
    keys = runtime.get('gpu_uuids')
    if not isinstance(keys, list) or not keys or any(not isinstance(key, str) or not key for key in keys) or len(set(keys)) != len(keys):
        raise ValueError('实际部署GPU身份缺失或重复，不能假定分母')
    count = len(keys)
    if 'active_gpu_count' in runtime and (type(runtime['active_gpu_count']) is not int or runtime['active_gpu_count'] != count):
        raise ValueError('实际活动GPU数量与UUID清单不一致')
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task-root', type=Path, required=True)
    parser.add_argument('--parent-run', type=Path, required=True)
    parser.add_argument('--platform', type=Path, required=True)
    parser.add_argument('--requirements', type=Path, required=True)
    parser.add_argument('--name', required=True)
    parser.add_argument('--controller-receipt', type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', args.name):
        parser.error('--name须为独立运行名称，不能包含路径分隔符')
    task_root = args.task_root.resolve()
    root = task_root / 'runs' / args.name
    root.mkdir(parents=True, exist_ok=False)
    protocol = root / 'protocol'
    protocol.mkdir()
    filenames = ['serving_capture_api_supplement.py', 'serving_audit_api_supplement.py', 'serving_audit_api_schema.py', Path(__file__).name]
    for filename in filenames:
        shutil.copyfile(Path(__file__).with_name(filename), protocol / filename)
    profile_sha = sha(args.platform)
    requirements_sha = sha(args.requirements)
    report_path = root / 'report.json'
    report = dict(kind='measured', passed=False, status='WAITING_FOR_FORMAL_PARENT', scope='同冻结配置的新部署补充API；非新性能矩阵', parent_run=str(args.parent_run.resolve()), platform_sha256=profile_sha)
    save(report_path, report)
    try:
        while True:
            state = read(args.parent_run / 'state.json')
            if state['status'] == 'FAILED' or state['status'].endswith('_CLEANED'):
                raise RuntimeError('父正式轮未成功完成；保留原证据，不能沿用为已验收配置')
            finished = state['status'] == 'COMPLETED' and read(args.parent_run / 'summary.json').get('status') == 'COMPLETED' and state.get('independent_audit', {}).get('passed') is True
            if finished and args.controller_receipt:
                receipt = read(args.controller_receipt)
                process = Path('/proc') / str(receipt['pid']) / 'stat'
                if process.exists():
                    fields = process.read_text().rsplit(')', 1)[1].split()
                    finished = fields[0] == 'Z' or fields[19] != str(receipt['start_ticks'])
            if finished:
                break
            time.sleep(15)
        if sha(args.platform) != profile_sha or sha(args.requirements) != requirements_sha:
            raise RuntimeError('等待期间部署／验收合同发生变化')
        parent_task_path = args.parent_run / 'task.json'
        task = read(parent_task_path)
        repo = Path(task['source_dir'])
        sys.path.insert(0, str(repo / 'src'))
        from kseo.locking import resource_locks
        from kseo.serving_platform import Platform
        from kseo.serving_acceptance import audit_api
        from kseo.serving_evaluator import audit_case, matches_report
        from kseo.util import digest
        if not any(Path(asset['path']).resolve() == args.platform.resolve() and asset['sha256'] == profile_sha for asset in task['assets'].values()):
            raise RuntimeError('所选平台配置不是父合同冻结资产')
        for asset in task['assets'].values():
            if sha(Path(asset['path'])) != asset['sha256']:
                raise RuntimeError('父合同冻结资产发生变化')
        task.update(name=args.name, purpose='supplementary API evaluator', parent_task_file_sha256=sha(parent_task_path))
        for path in [*protocol.glob('*.py'), args.requirements]:
            task['assets'][str(path.resolve())] = dict(path=str(path.resolve()), sha256=sha(path))
        save(root / 'task.json', task)
        stage = root / 'steps/deploy'
        stage.mkdir(parents=True)
        identity = dict(run_id=args.name, workflow=task['workflow'], role='evaluator', contract_sha256=digest(task), **task['inputs'])
        save(stage / 'identity.json', identity)
        os.environ.update(KSEO_RUN_DIR=str(root), KSEO_STAGE_DIR=str(stage), KSEO_IDENTITY_PATH=str(stage / 'identity.json'), KSEO_RESULT_PATH=str(stage / 'result.json'), KSEO_SERVING_CONTRACT=str(root / 'task.json'))
        profile = read(args.platform)
        platform = Platform(profile)
        report.update(status='RUNNING', identity=identity)
        save(report_path, report)
        with resource_locks(Path(task['resources']['lock_dir']), task['resources']['keys'], args.name) as lease:
            lease['clean'] = False
            try:
                platform.preflight()
                deployment = platform.deploy(reproduction=True)
                runtime = deployment['runtime']
                report['runtime'] = runtime
                original = state['results']['deploy']['runtime']
                if any(runtime.get(key) != original.get(key) for key in ('effective_config_sha256', 'image', 'gpu_uuids')) or runtime['deployment_id'] == original['deployment_id']:
                    raise RuntimeError('补充API实际部署与父最终配置不一致或没有新部署')
                reproduction = deployment['reproduction']
                data = read(Path(task['dataset_manifest']))
                case = next(case for case in data['cases'] if case['id'] == reproduction['case_id'])
                core = audit_api(stage / reproduction['api_directory'])
                raw_path = stage / reproduction['directory']
                short = audit_case(raw_path, case, dataset_root=Path(task['dataset_manifest']).parent, gpu_count=active_gpu_count(runtime), expected_identity=dict(run_id=reproduction['independent_run_id'], deployment_id=runtime['deployment_id']), require_protocol=True, require_metrics=True)
                report.update(fresh_core_api=core, short_case=short)
                if not core['passed'] or not short['passed'] or not matches_report(short, read(raw_path / 'summary.json')):
                    raise RuntimeError('新部署的原有API或短case独立验收失败')
                api = read(Path(profile['api_acceptance_config']))
                config = dict(base_url=profile['frontend']['base_url'], model=api['model'], short_payload_file=api['short_payload_file'], load_probe_prefix_ids=api['load_probe_prefix_ids'], identity={**identity, 'deployment_id':runtime['deployment_id']}, profile_sha256=profile_sha, requirements_sha256=requirements_sha, protocol_assets={path.name: sha(path) for path in protocol.glob('*.py')})
                config_path = root / 'supplement_contract.json'
                save(config_path, config)
                env = {**os.environ, 'PYTHONPATH':str(repo / 'src'), 'TMPDIR':str(task_root / 'tmp'), 'PYTHONDONTWRITEBYTECODE':'1'}
                for script, name in [('serving_capture_api_supplement.py', None), ('serving_audit_api_supplement.py', 'independent_semantic.json'), ('serving_audit_api_schema.py', 'independent_schema.json')]:
                    command = ['python3', str(protocol / script), '--config', str(config_path), '--out', str(root / 'supplement')]
                    if name:
                        command += ['--report', str(root / name)]
                    with (root / (script + '.log')).open('xb') as log:
                        process = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT)
                    if process.returncode:
                        raise RuntimeError('补充API失败，原始记录已保留：' + script)
                report.update(semantic=read(root / 'independent_semantic.json'), schema=read(root / 'independent_schema.json'))
                report['passed'] = report['semantic']['passed'] and report['schema']['passed']
            finally:
                os.environ['KSEO_RESULT_PATH'] = str(stage / 'cleanup.json')
                cleanup = platform.cleanup()
                report['cleanup_passed'] = cleanup['passed']
                lease['clean'] = cleanup['passed']
                if not cleanup['passed']:
                    report['passed'] = False
    except Exception as error:
        report.update(passed=False, error_type=type(error).__name__, error=str(error))
        import traceback
        traceback.print_exc()
    finally:
        report['status'] = 'COMPLETED' if report.get('passed') and report.get('cleanup_passed') else 'INCOMPLETE'
        save(report_path, report)
    print(json.dumps({key: report.get(key) for key in ('status', 'passed', 'cleanup_passed', 'error')}, ensure_ascii=False))
    return 0 if report['status'] == 'COMPLETED' else 2


if __name__ == '__main__':
    raise SystemExit(main())
