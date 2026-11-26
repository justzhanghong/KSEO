"""可复用API adapter：核心HTTP、真实Claude五类、补充语义/schema；不部署或改写服务。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def read(path):
    return json.loads(Path(path).read_text())


def save(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def execute(argv, log, environment, timeout):
    if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or '\x00' in a for a in argv):
        raise ValueError('adapter必须是非空argv数组')
    with log.open('xb') as stream:
        process = subprocess.run(argv, env=environment, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
    if process.returncode:
        raise RuntimeError('验收子进程失败，保留证据：' + log.name)


def validate_client_report(report, runtime, expected_cases):
    cases = report.get('cases', [])
    actual = {case.get('case_id') for case in cases}
    if report.get('kind') != 'measured' or report.get('passed') is not True or actual != set(expected_cases) or len(cases) != len(expected_cases):
        raise ValueError('真实客户端五类结果缺失或失败')
    for row in [report, *cases]:
        if row.get('passed') is not True or row.get('runtime') != runtime:
            raise ValueError('客户端验收与当前实际部署身份不符')


def run(config, out, runtime, identity, result_path):
    from kseo.serving_acceptance import audit_api
    from kseo.serving_platform import validate_acceptance_targets
    if (out / 'api_contract.json').exists() or (out / 'clients').exists():
        raise ValueError('已有原始证据，禁止覆盖或原地重试')
    profile = read(config['platform_config'])
    api_path = Path(profile['api_acceptance_config'])
    api = read(api_path)
    validate_acceptance_targets(profile, api)
    if runtime.get('endpoint') != api['base_url'].rstrip('/') + '/v1/completions':
        raise ValueError('当前部署与API目标不符')
    if runtime.get('source_sha256', identity['source_sha256']) != identity['source_sha256']:
        raise ValueError('部署源码身份不符')
    for row in config['tool_assets']:
        if sha(row['path']) != row['sha256']:
            raise ValueError('独立验收工具身份变化')
    required_tools = {str(Path(config[key]).resolve()) for key in ['client_capture', 'client_auditor', 'supplement_capture', 'supplement_semantic_auditor', 'supplement_schema_auditor']}
    if not required_tools <= {str(Path(row['path']).resolve()) for row in config['tool_assets']}:
        raise ValueError('五个独立采集/审计工具必须冻结摘要')
    expected = ['text', 'image', 'tool', 'cache', 'stream']
    template = read(config['client_contract'])
    if [c['id'] for c in template['cases']] != expected:
        raise ValueError('必须冻结文本/图文/工具/缓存/流式五类任务')
    if Path(template['auditor']).resolve() != Path(config['client_auditor']).resolve():
        raise ValueError('客户端独立审计器与合同不一致')
    environment = {**os.environ, 'KSEO_RESULT_PATH': str(result_path)}
    execute([sys.executable, '-m', 'kseo.serving_acceptance', '--config', str(api_path), '--out', str(out)],
            out / 'core-api.log', environment, config.get('core_timeout_seconds', 3600))
    core = read(result_path)
    raw_core = audit_api(out)
    if core.get('identity') != identity or core.get('passed') is not True or not raw_core['passed']:
        raise ValueError('核心API原始记录独立核验失败')
    actual_runtime = {**runtime, 'source_sha256': identity['source_sha256']}
    template.update(base_url=api['base_url'], model=api['model'], runtime=actual_runtime)
    client_contract = out / 'client-contract.json'
    save(client_contract, template)
    substitutions = {'{client_contract}': str(client_contract), '{client_out}': str(out / 'clients'), '{client_capture}': config['client_capture']}
    argv = []
    for token in config['client_command']:
        for key, value in substitutions.items():
            token = token.replace(key, value)
        argv.append(token)
    execute(argv, out / 'clients.log', environment, config.get('client_timeout_seconds', 1800))
    for cid in expected:
        execute([sys.executable, config['client_auditor'], '--contract', str(client_contract), '--out', str(out / 'clients'), '--case', cid,
                 '--report', str(out / ('client-independent-' + cid + '.json'))],
                out / ('client-independent-' + cid + '.log'), environment, 120)
    client = read(out / 'clients/report.json')
    validate_client_report(client, actual_runtime, expected)
    for cid in expected:
        independent = read(out / ('client-independent-' + cid + '.json'))
        if independent.get('passed') is not True or independent.get('runtime') != actual_runtime:
            raise ValueError('独立重算客户端任务失败')
    supplement_contract = out / 'supplement-contract.json'
    save(supplement_contract, dict(base_url=api['base_url'], model=api['model'], short_payload_file=api['short_payload_file'],
        load_probe_prefix_ids=api['load_probe_prefix_ids'], identity={**identity, 'deployment_id': runtime['deployment_id']}))
    for key, report_name in [('supplement_capture', None), ('supplement_semantic_auditor', 'supplement-semantic.json'), ('supplement_schema_auditor', 'supplement-schema.json')]:
        argv = [sys.executable, config[key], '--config', str(supplement_contract), '--out', str(out / 'supplement')]
        if report_name:
            argv += ['--report', str(out / report_name)]
        execute(argv, out / (key + '.log'), environment, 1800)
    semantic, schema = [read(out / name) for name in ['supplement-semantic.json', 'supplement-schema.json']]
    if not semantic.get('passed') or not schema.get('passed') or semantic.get('identity') != schema.get('identity') or semantic.get('identity') != read(supplement_contract)['identity']:
        raise ValueError('补充API语义或schema独立核验失败')
    # 所有新增能力均有独立raw审计；保留原核心证据结构供ServingRunner重算。
    result = {**core, 'passed': True, 'client_acceptance': client, 'supplementary_api': dict(semantic=semantic, schema=schema),
              'validation_scope': 'core API11 + actual Claude five + supplementary semantic/schema; current deployment only'}
    save(result_path, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args()
    config = read(args.config)
    root = Path(os.environ['KSEO_RUN_DIR']).resolve()
    out = Path(os.environ['KSEO_STAGE_DIR']).resolve()
    identity = read(os.environ['KSEO_IDENTITY_PATH'])
    result_path = Path(os.environ['KSEO_RESULT_PATH'])
    state = read(root / 'state.json')
    runtime = state.get('results', {}).get('deploy', {}).get('runtime')
    if not runtime:
        raise ValueError('缺少workflow实际部署身份')
    if config.get('selection_file'):
        selected = read(config['selection_file'].replace('{run_dir}', str(root)))
        if runtime.get('candidate_id') != selected['candidate_id'] or runtime.get('platform_config_sha256') != selected['platform_sha256']:
            raise ValueError('最终API对象不等于实测选中配置')
        config['platform_config'] = selected['platform_config']
    try:
        result = run(config, out, runtime, identity, result_path)
    except Exception as error:
        save(result_path, dict(kind='measured', identity=identity, passed=False, error_type=type(error).__name__, error=str(error)))
        raise
    print(json.dumps(dict(passed=result['passed'], real_claude_cases=5, supplementary_api_passed=True)), flush=True)


if __name__ == '__main__':
    main()
