"""Frozen external observe adapter: physical proof, raw audit, then report acknowledgement."""
from pathlib import Path
import argparse
import base64
import hashlib
import json
import importlib.util
import os
import subprocess
import sys
import time
import uuid
import urllib.request

def load_sibling_evidence():
    """每份冻结协议绑定同目录审计器，避免旧轮次模块缓存串入。"""
    path=Path(__file__).resolve().with_name('serving_final_evidence.py')
    name='_serving_final_evidence_'+hashlib.sha256(str(path).encode()).hexdigest()[:16]
    spec=importlib.util.spec_from_file_location(name,path)
    assert spec is not None and spec.loader is not None
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


evidence=load_sibling_evidence()


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')
    temporary.replace(path)


def parent_snapshot():
    # The workflow executor starts this adapter directly with an argv array.
    pid = os.getppid()
    root = Path('/proc')/str(pid)
    raw = (root/'stat').read_text()
    fields = raw.rsplit(')', 1)[1].split()
    argv = [part.decode() for part in (root/'cmdline').read_bytes().split(b'\0') if part]
    assert fields[0] not in ('X', 'Z')
    return dict(pid=pid, start_ticks=fields[19], argv=argv, argv_sha256=evidence.digest(argv), stat=raw)


def observe_clock(url, path):
    assert not path.exists()
    value = dict(url=url, controller_start_wall=time.time(), controller_start_monotonic=time.monotonic())
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            body = response.read()
            value.update(http_status=response.status, headers=list(response.headers.items()),
                         body_base64=base64.b64encode(body).decode(),
                         body_sha256=hashlib.sha256(body).hexdigest())
    except Exception as error:
        value['error'] = type(error).__name__+': '+str(error)
        raise
    finally:
        value.update(controller_end_wall=time.time(), controller_end_monotonic=time.monotonic())
        write(path, value)
    assert value['http_status'] == 200
    return evidence.asset(path)


def physical(config, registration, task, root, stage, phase, platform_factory=None):
    from kseo.serving_platform import Platform
    from kseo.serving_agentx_auditor import inspect_process_probe
    platform_factory = platform_factory or Platform
    selected = evidence.read(root/'search_selection.json')
    profile = evidence.read(selected['platform_config'])
    assert evidence.sha(selected['platform_config']) == selected['platform_sha256']
    # Reload the actual registry after cache_start changed model_command.
    platform = platform_factory(profile)
    active = [d for d in platform.state['deployments'] if not d.get('stopped')]
    assert len(active) == 1
    deployment = active[0]
    runtime = evidence.read(root/'state.json')['results']['deploy']['runtime']
    base_runtime = {k: v for k, v in runtime.items() if k not in ('candidate_id', 'platform_config_sha256')}
    assert deployment['runtime'] == base_runtime
    status = evidence.read(platform.mailbox/(deployment['model_command']+'.status.json'))
    assert status['status'] == 'RUNNING'
    folder = stage/'physical'
    folder.mkdir()
    write(folder/'model-status.json', status)
    parent = parent_snapshot()
    assert '-m' in parent['argv'] and parent['argv'][parent['argv'].index('-m')+1] == 'kseo'
    assert 'best' in parent['argv'] and Path(parent['argv'][parent['argv'].index('best')+1]).resolve() == Path(registration['task_path']).resolve()
    write(folder/'parent.json', parent)
    remote_source = evidence.checked(config['process_probe_source'])
    assert config['process_probe_source'] in task['assets'].values()
    out = folder/'backend-process.json'
    args = [config['remote_python'], str(remote_source), '--pid', str(status['pid']),
            '--start-ticks', str(status['start_ticks']), '--gpu-uuids',
            ','.join(key.split(':', 1)[1] for key in runtime['gpu_uuids']), '--out', str(out)]
    begin, mono = time.time(), time.monotonic()
    clock = observe_clock(profile['backend']['health_url'], folder/'clock.json')
    key = platform.queue('final-report-probe-'+uuid.uuid4().hex, args, profile['backend']['env'])
    terminal = platform.wait_json(key, timeout=180)
    end_mono, end = time.monotonic(), time.time()
    assert terminal['exit_code'] == 0 and terminal.get('owned_group_released') is True and terminal.get('root_exit_code') == 0
    probe = evidence.read(out)
    inspect_process_probe(probe, status, [key.split(':', 1)[1] for key in runtime['gpu_uuids']])
    result = dict(schema='serving_final_physical_v1', phase=phase, model_command=deployment['model_command'],
                  runtime=runtime, probe=evidence.asset(out), model_status=evidence.asset(folder/'model-status.json'),
                  parent=evidence.asset(folder/'parent.json'), controller_start_wall=begin, controller_end_wall=end,
                  controller_start_monotonic=mono, controller_end_monotonic=end_mono,
                  clock_url=profile['backend']['health_url'], clock_observation=clock,
                  probe_process_result=terminal)
    # Preserve original capture/timing even when the pre-test gate rejects it.
    write(folder/'proof.json', result)
    evidence.inspect_physical(result, root, runtime, registration['observation_policy'], inspect_process_probe)
    return result


def case_for_phase(task, phase):
    data = evidence.read(task['dataset_manifest'])
    if phase == 'stability':
        assert data['stability']['requests'] == 1200
        return 'stability', data['stability']['id']
    assert phase.startswith('benchmark-'), 'Final report bridge only wraps benchmark/stability observation'
    case_id = phase[len('benchmark-'):]
    assert case_id in {c['id'] for c in data['cases'] if c['capability'] == 'SUPPORTED'}
    return 'benchmark', case_id


def verify_ack(path, audit_path, registration, kind, case_id):
    ack = evidence.read(path)
    key = evidence.sha(audit_path)
    assert ack['case_audit_sha256'] == key and ack['registration_sha256'] == evidence.sha(registration)
    assert set(ack['files']) == {'md', 'html', 'pdf'}
    for asset in ack['files'].values(): evidence.checked(asset)
    data = evidence.read(evidence.checked(ack['report_data']))
    entries = data['final_deployment_evidence']['points']
    audit = evidence.read(audit_path)
    matching = [entry for entry in entries if entry['case_kind'] == kind and entry['case_id'] == case_id]
    assert len(matching) == 1
    assert matching[0]['case_audit_sha256'] == key and matching[0]['statistics'] == audit['statistics']
    assert matching[0]['identity'] == audit['identity'] and matching[0]['runtime'] == audit['runtime']
    return ack


def report(config, registration_path, task, root, stage, phase):
    registration = evidence.read(registration_path)
    kind, case_id = case_for_phase(task, phase)
    folder = stage/'reporting'
    folder.mkdir(exist_ok=True)
    audit_path = folder/'case-audit.json'
    if not audit_path.exists():
        with (folder/'audit.log').open('x') as log:
            process = subprocess.run([sys.executable, str(evidence.checked(registration['auditor_source'])),
                '--registration', str(registration_path), '--stop-stage', str(stage), '--kind', kind,
                '--case', case_id, '--out', str(audit_path)],
                env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, stdout=log, stderr=subprocess.STDOUT)
        write(folder/'audit-process.json', dict(returncode=process.returncode))
        assert process.returncode == 0, 'Independent final case raw audit failed'
    audit = evidence.read(audit_path)
    assert audit['passed'] and audit['kind'] == 'measured' and audit['role'] == 'evaluator'
    assert audit['case_kind'] == kind and audit['case_id'] == case_id
    assert audit['registration'] == evidence.asset(registration_path)
    inbox = Path(registration['inbox_directory']).resolve()
    assert inbox.is_dir(), 'Registered report consumer must be activated before the final run'
    key = evidence.sha(audit_path)
    request = dict(schema='serving_final_report_request_v1', kind='measured', registration=evidence.asset(registration_path),
                   case_audit=evidence.asset(audit_path), stop_stage=str(stage), case_kind=kind, case_id=case_id,
                   identity=audit['identity'])
    request_path = inbox/(key+'.request.json')
    if request_path.exists(): assert evidence.read(request_path) == request
    else: write(request_path, request)
    deadline = time.monotonic()+config.get('report_observation_seconds', 1800)
    ack_path = inbox/(key+'.ack.json')
    while not ack_path.exists():
        assert time.monotonic() < deadline, 'Report pending; recover report-only without rerunning model requests'
        time.sleep(1)
    ack = verify_ack(ack_path, audit_path, registration_path, kind, case_id)
    write(folder/'report-ack.json', ack)
    return ack


def run(config, *, report_only=False):
    registration_path = evidence.checked(config['registration'])
    registration, task, root, source = evidence.validate_registration(registration_path)
    assert Path(__file__).resolve() == evidence.checked(registration['bridge_source'])
    assert evidence.asset(Path(__file__).with_name('serving_final_evidence.py')) == registration['auditor_source']
    assert evidence.asset(Path(config['config_path'])) in task['assets'].values()
    assert read_env('KSEO_RUN_DIR') == root and evidence.read(root/'task.json') == task
    stage = read_env('KSEO_STAGE_DIR')
    assert stage.is_relative_to(root/'steps')
    name, phase = os.environ['KSEO_SERVING_STAGE'], os.environ['KSEO_OBSERVATION_PHASE']
    assert name in ('observe_start', 'observe_stop')
    kind, case_id = case_for_phase(task, phase)
    sys.path.insert(0, str(source/'src'))
    command = config['lifecycle_command']
    assert isinstance(command, list) and all(isinstance(v, str) for v in command)
    assert command[1:3] == ['-m', 'kseo.serving_search'] and '--config' in command
    assert Path(command[command.index('--config')+1]).resolve() == Path(task['search_contract']).resolve()
    if report_only:
        assert name == 'observe_stop' and (stage/'physical/proof.json').exists()
        return report(config, registration_path, task, root, stage, phase)
    assert not (stage/'bridge-lifecycle-process.json').exists(), 'No model or observer retry in place'
    environment = {**os.environ, 'PYTHONPATH': str(source/'src'), 'PYTHONDONTWRITEBYTECODE': '1', 'KSEO_CACHE_POINT': case_id}
    with (stage/'bridge-lifecycle.log').open('x') as log:
        process = subprocess.run(command, env=environment, cwd=source, stdout=log, stderr=subprocess.STDOUT)
    write(stage/'bridge-lifecycle-process.json', dict(returncode=process.returncode))
    assert process.returncode == 0
    physical(config, registration, task, root, stage, phase)
    if name == 'observe_stop': return report(config, registration_path, task, root, stage, phase)


def read_env(name):
    return Path(os.environ[name]).resolve()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--report-only', action='store_true')
    args = parser.parse_args()
    config = evidence.read(args.config)
    config['config_path'] = str(args.config.resolve())
    run(config, report_only=args.report_only)


if __name__ == '__main__': main()
