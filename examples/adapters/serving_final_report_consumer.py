"""Read-only final-case inbox verification and coherent Markdown/HTML/PDF acknowledgement."""
from pathlib import Path
import json
import hashlib
import importlib.util
import os
import re
import subprocess
import sys
import uuid

def load_sibling_evidence():
    """每份冻结协议绑定同目录审计器，避免旧轮次模块缓存串入。"""
    path=Path(__file__).resolve().with_name('serving_final_evidence.py')
    name='_serving_final_evidence_'+hashlib.sha256(str(path).encode()).hexdigest()[:16]
    spec=importlib.util.spec_from_file_location(name,path)
    assert spec is not None and spec.loader is not None
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


evidence=load_sibling_evidence()


def exact_log_prefix(path, expected, directory):
    """只恢复与原SHA完全相同的字节前缀；不改原访问日志。"""
    assert re.fullmatch('[0-9a-f]{64}', expected)
    data=Path(path).read_bytes();hasher=hashlib.sha256();length=0;found=False
    for line in data.splitlines(keepends=True):
        hasher.update(line);length+=len(line)
        if hasher.hexdigest()==expected:found=True;break
    if not found:
        # An original hash can have been captured between two appends.
        hasher=hashlib.sha256();length=0
        for value in data:
            hasher.update(bytes([value]));length+=1
            if hasher.hexdigest()==expected:found=True;break
    assert found and length>0, 'Original access-log bytes are not an exact SHA256 prefix'
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    out=directory/(expected+'.prefix')
    if out.exists():assert out.read_bytes()==data[:length]
    else:out.write_bytes(data[:length]);out.chmod(0o444)
    assert evidence.sha(out)==expected
    # Avoid changing snapshot fingerprints whenever a later request appends.
    return dict(prefix=evidence.asset(out),bytes=length)


def verify_case_evidence(original, result, root, prefix_directory):
    """数值、协议及物理证明严格相同，仅辅助访问日志允许精确前缀。"""
    assert {k:v for k,v in result.items() if k!='evidence'}=={k:v for k,v in original.items() if k!='evidence'}, 'Report-side recomputation disagrees with producer-independent audit'
    assert set(result['evidence'])==set(original['evidence'])
    root=Path(root).resolve();reviews=[]
    for name,expected in original['evidence'].items():
        target=(root/name).resolve();assert target.is_relative_to(root) and target.is_file() and not (root/name).is_symlink()
        fresh=result['evidence'][name];current=evidence.sha(target)
        if current==expected==fresh:continue
        allowed=root/'steps'/('cache_start-'+original['case_id'])/'selected-platform'
        assert (original['case_kind']=='benchmark' and target.is_relative_to(allowed)
                and target.name.endswith('model_service_requests.jsonl')), 'Non-auxiliary case evidence changed'
        before=exact_log_prefix(target,expected,prefix_directory)
        after=exact_log_prefix(target,fresh,prefix_directory)
        reviews.append(dict(source=name,original=before,independent=after,
            scope='原统计与全部协议/冷缓存/物理原件不变；辅助访问日志的原完整字节仍为精确SHA256前缀，不是新模型测量'))
    return reviews


def verify_request(path, registration_asset):
    registration_path = evidence.checked(registration_asset)
    request = evidence.read(path)
    assert request['schema'] == 'serving_final_report_request_v1' and request['kind'] == 'measured'
    assert request['registration'] == registration_asset
    registration, task, root, source = evidence.validate_registration(registration_path)
    assert Path(__file__).resolve() == evidence.checked(registration['consumer_source'])
    assert Path(path).parent.resolve() == Path(registration['inbox_directory']).resolve()
    audit_path = evidence.checked(request['case_audit'], root)
    assert Path(path).name == request['case_audit']['sha256']+'.request.json'
    stop_stage = Path(request['stop_stage']).resolve()
    assert stop_stage.is_relative_to(root/'steps') and audit_path == stop_stage/'reporting/case-audit.json'
    audit = evidence.read(audit_path)
    assert audit['kind'] == 'measured' and audit['role'] == 'evaluator' and audit['passed'] is True
    assert audit['registration'] == registration_asset and audit['auditor_source_sha256'] == registration['auditor_source']['sha256']
    assert audit['identity'] == request['identity']
    assert audit['case_kind'] == request['case_kind'] and audit['case_id'] == request['case_id']
    assert audit['task_file_sha256'] == evidence.sha(registration['task_path'])
    assert audit['source_sha256'] == task['inputs']['source_sha256']
    assert audit['final_model_acceptance'] is False
    return request, audit, registration, root, source


def proof(path, registration_asset, audit_directory):
    request, original, registration, root, source = verify_request(path, registration_asset)
    audit_directory = Path(audit_directory)
    audit_directory.mkdir(parents=True, exist_ok=True)
    out = audit_directory/(request['case_audit']['sha256']+'.json')
    if not out.exists():
        with out.with_suffix('.log').open('x') as log:
            process = subprocess.run([sys.executable, str(evidence.checked(registration['auditor_source'])),
                '--registration', registration_asset['path'], '--stop-stage', request['stop_stage'],
                '--kind', request['case_kind'], '--case', request['case_id'], '--out', str(out)],
                cwd=source, env={**os.environ, 'PYTHONPATH': str(source/'src'), 'PYTHONDONTWRITEBYTECODE': '1'},
                stdout=log, stderr=subprocess.STDOUT)
        assert process.returncode == 0, 'Independent report audit failed; do not acknowledge or run the next case'
    result = evidence.read(out)
    prefixes=verify_case_evidence(original,result,root,audit_directory/(request['case_audit']['sha256']+'-prefixes'))
    value=dict(case_audit=request['case_audit'], case_audit_sha256=request['case_audit']['sha256'],
                report_independent_audit=evidence.asset(out), registration=registration_asset,
                case_kind=result['case_kind'], case_id=result['case_id'], case=result['case'],
                identity=result['identity'], runtime=result['runtime'], statistics=result['statistics'],
                summary=result['summary'], raw_directory=result['raw_directory'],
                cache_start=result['cache_start'], physical=result['physical'], api_passed=result['api_passed'])
    if prefixes:value['auxiliary_access_log_prefixes']=prefixes
    return value


def snapshot(registration_asset, published_keys, audit_directory):
    path = evidence.checked(registration_asset)
    registration = evidence.read(path)
    inbox = Path(registration['inbox_directory']).resolve()
    requests = {p.name.removesuffix('.request.json'): p for p in sorted(inbox.glob('*.request.json'), key=lambda p: p.stat().st_mtime_ns)}
    assert set(published_keys) <= set(requests)
    keys = list(published_keys)+[key for key in requests if key not in published_keys][:1]
    points = [proof(requests[key], registration_asset, audit_directory) for key in keys]
    assert len({(p['case_kind'], p['case_id']) for p in points}) == len(points), 'A case has duplicate measurement receipts'
    if points:
        assert len({p['identity']['run_id'] for p in points}) == 1
        assert len({p['runtime']['deployment_id'] for p in points}) == 1
    cold = [p['cache_start'] for p in points if p['case_kind'] == 'benchmark']
    assert all(cold)
    assert len({p['epoch'] for p in cold}) == len(cold)
    assert len({p['model_command'] for p in cold}) == len(cold)
    return dict(kind='measured_partial', status='POINTS_VERIFIED' if points else 'NOT_STARTED',
                registration=registration_asset, point_keys=keys, points=points,
                final_model_acceptance=False)


def acknowledge(value, report_data, files, inbox):
    data = evidence.read(report_data)
    assert data['final_deployment_evidence'] == value
    assert set(files) == {'md', 'html', 'pdf'}
    for item in files.values(): evidence.checked(item)
    # This receipt confirms publication; visual and full PDF QA remain separate.
    md = Path(files['md']['path']).read_text()
    html = Path(files['html']['path']).read_text()
    assert Path(files['pdf']['path']).read_bytes().startswith(b'%PDF-')
    inbox = Path(inbox)
    for point in value['points']:
        key = point['case_audit_sha256']
        token = key[:16]
        assert point['case_id'] in md and point['case_id'] in html and token in md and token in html
        out = inbox/(key+'.ack.json')
        if out.exists():
            # Old immutable acknowledgements still refer to their own generation.
            old = evidence.read(out)
            assert old['case_audit_sha256'] == key
            for item in old['files'].values(): evidence.checked(item)
            continue
        receipt = dict(schema='serving_final_report_ack_v1', case_audit_sha256=key,
                       registration_sha256=point['registration']['sha256'],
                       report_data=evidence.asset(report_data), files=files,
                       scope='Published coherent artifacts; separate final PDF/visual QA is still required')
        temporary = out.with_name(out.name+'.'+uuid.uuid4().hex+'.tmp')
        temporary.write_text(json.dumps(receipt, ensure_ascii=False, indent=2)+'\n')
        temporary.replace(out)
