"""独立检查补充API原始响应的HTTP类型、metrics标签和秒单位。

与既有语义审计互补；不读取其PASS字段，也不发起模型请求。
"""
import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

LABEL = re.compile(r'\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*("(?:[^"\\]|\\.)*")\s*(,|$)')
SAMPLE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{.*\})?\s+([^\s]+)')
TIMINGS = ('vllm:time_to_first_token_seconds', 'vllm:inter_token_latency_seconds')


def schema(raw):
    samples = set()
    types = {}
    units = {}
    for line in raw.splitlines():
        if line.startswith('# TYPE '):
            _, _, name, value = line.split()
            if name in types and types[name] != value:
                raise ValueError('同名metrics类型冲突')
            types[name] = value
        elif line.startswith('# UNIT '):
            _, _, name, value = line.split()
            units[name] = value
        if not line or line.startswith('#'):
            continue
        match = SAMPLE.match(line)
        if not match:
            raise ValueError('metrics样本格式错误')
        name, labels, value = match.groups()
        float(value)
        parsed = {}
        text = (labels or '{}')[1:-1]
        while text.strip():
            item = LABEL.match(text)
            if not item or item[1] in parsed:
                raise ValueError('metrics标签格式错误或重复')
            parsed[item[1]] = json.loads(item[2])
            text = text[item.end():]
        key = (name, tuple(sorted(parsed.items())))
        if key in samples:
            raise ValueError('重复metrics样本')
        samples.add(key)
    return samples, types, units


def audit(config_path, out):
    config = json.loads(config_path.read_text())
    capture = json.loads((out / 'capture.json').read_text())
    issues = []
    if capture.get('config_sha256') != hashlib.sha256(config_path.read_bytes()).hexdigest() or capture.get('identity') != config['identity']:
        issues.append('identity')
    parsed = {}
    for name, record in capture['records'].items():
        path = (out / record['body']).resolve()
        if not path.is_relative_to(out.resolve()) or hashlib.sha256(path.read_bytes()).hexdigest() != record['body_sha256']:
            raise ValueError('raw摘要或路径错误')
        headers = {k.lower(): v for k, v in record.get('headers', {}).items()}
        content_type = headers.get('content-type', '').split(';', 1)[0].strip().lower()
        url = urlsplit(record['url'])
        base = urlsplit(config['base_url'])
        if (url.scheme, url.netloc) != (base.scheme, base.netloc) or record.get('http_status') != 200 or record.get('error_type'):
            issues.append('HTTP_identity')
        if name.endswith(('-primary', '-alias', '-primary-after')):
            expected = '/v1/metrics' if name.endswith('-alias') else '/metrics'
            if record.get('method') != 'GET' or url.path != base.path.rstrip('/') + expected or url.query:
                issues.append('metrics_request_path')
            if content_type not in ('text/plain', 'application/openmetrics-text'):
                issues.append('metrics_content_type')
            parsed[name] = schema(path.read_text())
            sample_keys, types, units = parsed[name]
            for metric in TIMINGS:
                if types.get(metric) != 'histogram' or units.get(metric, 'seconds') != 'seconds':
                    issues.append('timing_histogram_seconds')
                for suffix in ('_bucket', '_count', '_sum'):
                    if not any(key == metric + suffix for key, labels in sample_keys):
                        issues.append('timing_histogram_family')
        else:
            stream = name.endswith('-stream') or name.startswith('load-request-')
            expected_type = 'text/event-stream' if stream else 'application/json'
            if content_type != expected_type:
                issues.append('Messages_or_SSE_content_type')
    phases = ['idle', *['load-' + str(i) for i in range(capture.get('load_samples', 0))], 'completed']
    for phase in phases:
        values = [parsed.get(phase + '-' + suffix) for suffix in ('primary', 'alias', 'primary-after')]
        if any(value is None for value in values) or values[0] != values[1] or values[1] != values[2]:
            issues.append('dual_metrics_label_type_unit_schema')
    return dict(kind='measured', passed=not issues, issues=sorted(set(issues)), identity=config['identity'],
                scope='HTTP content types and actual Prometheus names/labels/types/seconds schema; combine with semantic raw audit',
                record_count=len(capture['records']), phases=len(phases))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.config, args.out)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(0 if result['passed'] else 2)
