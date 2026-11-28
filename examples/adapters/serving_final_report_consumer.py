"""Read-only final-case inbox verification and coherent Markdown/HTML/PDF acknowledgement."""
from pathlib import Path
import json
import hashlib
import importlib.util
import os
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
    assert result == original, 'Report-side recomputation disagrees with producer-independent audit'
    for name, expected in result['evidence'].items():
        target = (root/name).resolve()
        assert target.is_relative_to(root) and evidence.sha(target) == expected
    return dict(case_audit=request['case_audit'], case_audit_sha256=request['case_audit']['sha256'],
                report_independent_audit=evidence.asset(out), registration=registration_asset,
                case_kind=result['case_kind'], case_id=result['case_id'], case=result['case'],
                identity=result['identity'], runtime=result['runtime'], statistics=result['statistics'],
                summary=result['summary'], raw_directory=result['raw_directory'],
                cache_start=result['cache_start'], physical=result['physical'], api_passed=result['api_passed'])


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
