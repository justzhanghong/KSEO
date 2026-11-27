"""从真实Workflow证据持续生成指定列格式的MD/HTML/PDF；Python仅用标准库。"""
from __future__ import annotations
import argparse
import csv
from contextlib import ExitStack
import fcntl
import gzip
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import time

CACHE = {}
PAYLOAD_CACHE = {}
CLIENTS = [('text', '纯文本'), ('image', '图文'), ('tool', '实际工具往返'), ('cache', '冷／热／独有前缀'), ('stream', '流式增量与结束')]
REQUIRED_API = ['dual_metrics', 'messages_nonstream', 'messages_stream', 'cache_usage', 'cache_hit_control',
                'ttft_decode_metrics', 'running_waiting', 'global_admission', 'cancel_release', 'context_budget', 'error_visibility']
EXPECTED_HEADERS = [
    ['输入长度', '并发', 'TTFT均值（ms）', 'TTFT P90（ms）', 'TPOT均值（ms/token）', 'TPOT P90（ms/token）', '完整耗时均值（s）', '完整耗时P90（s）', '满足均值SLA'],
    ['输入长度', '并发', 'TTFT P50（ms）', 'TTFT P99（ms）', 'TPOT P50（ms/token）', 'TPOT P99（ms/token）', '完整耗时P50（s）', '完整耗时P99（s）'],
    ['输入长度', '并发', '请求数', '完成数', '固定256数', '失败/未完成', '实际缓存命中率', '整机输出（tok/s）', '总处理（tok/s）', '每GPU总吞吐（tok/(GPU·s)）']]


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def sha(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            value.update(block)
    return value.hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def save(path, data):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def within(root, name):
    path = Path(name)
    path = (path if path.is_absolute() else root / path).resolve()
    if not path.is_relative_to(root):
        raise ValueError('证据和结果必须位于任务根内')
    return path


def collect_editorial(root, report):
    """作者解释单独取证，不能改变原始测量、统计或验收绑定。"""
    result = {}
    for field, section in [('analysis_file', 'analysis'), ('deployment_notes_file', 'deployment_notes'), ('launch_conclusion_file', 'launch_conclusion')]:
        name = report.get(field)
        if name is None:
            continue
        if not isinstance(name, str) or not name.strip():
            raise ValueError('作者说明必须提供任务内UTF-8文件路径')
        path = within(root, name)
        content = path.read_bytes()
        text = content.decode('utf-8')
        result[section] = dict(path=str(path.relative_to(root)),
            sha256=hashlib.sha256(content).hexdigest(), content=text,
            paragraphs=[part.strip() for part in re.split(r'\n\s*\n', text) if part.strip()])
    return result


def distribution(values):
    ordered = sorted(values)
    def quantile(fraction):
        point = (len(ordered) - 1) * fraction
        low, high = math.floor(point), math.ceil(point)
        return ordered[low] + (ordered[high] - ordered[low]) * (point - low)
    return dict(mean=statistics.fmean(ordered), p50=quantile(.5), p90=quantile(.9), p99=quantile(.99)) if ordered else dict.fromkeys(['mean', 'p50', 'p90', 'p99'])


def equivalent(actual, expected):
    if actual is None or expected is None:
        return actual is expected
    return type(actual) in (int, float) and math.isfinite(actual) and math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-8)


def verify_measurement(directory, expected_summary=None):
    """只读重算请求数、分位数、实际缓存和吞吐；不替代HTTP/SSE独立验收。"""
    directory = Path(directory)
    summary_path, raw_path = directory / 'summary.json', directory / 'requests.jsonl'
    summary = read(summary_path)
    if expected_summary is not None and summary != expected_summary:
        raise ValueError('状态与实际summary不一致')
    raw_sha = sha(raw_path)
    key = (str(directory), sha(summary_path), raw_sha)
    if raw_sha != summary['raw_sha256']:
        raise ValueError('原始请求摘要不符')
    if key in CACHE:
        return CACHE[key]
    with raw_path.open(encoding='utf-8') as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    if len({row['request_id'] for row in rows}) != len(rows):
        raise ValueError('原始请求ID重复')
    completed = [row for row in rows if row['status'] == 'completed']
    counts = dict(terminal=len(rows), success=len(completed), failed=len(rows) - len(completed))
    if any(type(summary[name]) is not int or summary[name] != value for name, value in counts.items()):
        raise ValueError('终态／成功／失败计数不一致')
    if type(summary['planned']) is not int or summary['planned'] < len(rows) or summary['planned'] < 1:
        raise ValueError('计划请求数非法')
    if any(row.get('case_id') != summary['case_id'] for row in rows):
        raise ValueError('原始请求不属于本case')
    if summary['passed'] is True and (len(rows) != summary['planned'] or len(completed) != len(rows)
            or any(row.get('expected_input_tokens') != row.get('input_tokens') for row in completed)):
        raise ValueError('通过标记与实际请求失败、缺失或输入计数矛盾')
    for row in completed:
        if any(type(row[k]) is not int or row[k] < 0 for k in ['input_tokens', 'output_tokens', 'cache_read_tokens']):
            raise ValueError('缺少实际token usage')
        if row['cache_read_tokens'] > row['input_tokens'] or row['output_tokens'] < 1:
            raise ValueError('实际token计数非法')
        stamps = [row[k] for k in ['start_monotonic', 'first_output_monotonic', 'last_output_monotonic', 'end_monotonic']]
        if any(type(x) not in (int, float) or not math.isfinite(x) for x in stamps) or stamps != sorted(stamps):
            raise ValueError('生成时间顺序非法')
    metrics = dict(
        ttft_ms=distribution([(x['first_output_monotonic'] - x['start_monotonic']) * 1000 for x in completed]),
        tpot_ms=distribution([(x['last_output_monotonic'] - x['first_output_monotonic']) * 1000 / (x['output_tokens'] - 1) for x in completed if x['output_tokens'] > 1]),
        e2e_seconds=distribution([x['end_monotonic'] - x['start_monotonic'] for x in completed]))
    for name, stats in metrics.items():
        if any(not equivalent(summary[name][field], value) for field, value in stats.items()):
            raise ValueError('延迟原始重算不一致：' + name)
    window = max((x['end_monotonic'] for x in rows), default=0) - min((x['start_monotonic'] for x in rows), default=0)
    tokens = {key: sum(x[key] for x in completed) for key in ['input_tokens', 'output_tokens', 'cache_read_tokens']}
    gpu = summary['gpu_count']
    if type(gpu) is not int or gpu < 1:
        raise ValueError('缺少实际活动GPU数')
    recomputed = dict(window_seconds=window, **tokens,
        output_tokens_per_second=tokens['output_tokens'] / window if window > 0 else None,
        total_tokens_per_second=(tokens['input_tokens'] + tokens['output_tokens']) / window if window > 0 else None,
        tpgs=(tokens['input_tokens'] + tokens['output_tokens']) / window / gpu if window > 0 else None)
    if any(not equivalent(summary[name], value) for name, value in recomputed.items()):
        raise ValueError('吞吐／缓存／窗口原始重算不一致')
    result = dict(summary=summary, fixed256=sum(x['output_tokens'] == 256 for x in completed), directory=str(directory),
        summary_sha256=key[1], raw_sha256=summary['raw_sha256'], raw_statistics_recomputed=True)
    CACHE[key] = result
    return result


def measured_task(root, run):
    task = read(run / 'task.json')
    if task.get('mode') != 'measured' or task.get('workflow') not in ['day0', 'best']:
        raise ValueError('仅接受真实measured Workflow，不将synthetic或replay写为实测')
    return task


def measurement_path(root, run, value):
    directory = within(root, run / value)
    if not directory.is_relative_to(run):
        raise ValueError('原始测量必须属于声明的实际运行目录')
    return directory



def protocol_diagnostic(root, task, item, point):
    manifest_path = within(root, item['dataset_manifest'])
    declared = [task.get('dataset_manifest'), *task.get('protocol_manifests', {}).values()]
    if manifest_path not in [within(root, path) for path in declared if path]:
        raise ValueError('协议诊断负载未在任务中声明')
    checksum = sha(manifest_path)
    assets = task.get('assets', {}).values()
    bound = any(within(root, entry['path']) == manifest_path and entry['sha256'] == checksum for entry in assets)
    if not bound:
        raise ValueError('协议诊断manifest缺少冻结摘要或已改变')
    manifest = read(manifest_path)
    matches = [case for case in manifest['cases'] if case['id'] == point['summary']['case_id']]
    if len(matches) != 1:
        raise ValueError('协议诊断case不属于唯一冻结负载')
    case = matches[0]
    protocol = case.get('protocol', manifest.get('protocol'))
    if protocol not in ['openai_completions_v1', 'kseo_messages_v1']:
        raise ValueError('协议诊断协议未明确或不受支持')
    payload_path = within(root, manifest_path.parent / case['file'])
    if not payload_path.is_relative_to(manifest_path.parent) or sha(payload_path) != case['sha256']:
        raise ValueError('协议诊断payload摘要改变')
    if point['summary']['planned'] != case['requests'] or point['summary'].get('payload_sha256') != case['sha256']:
        raise ValueError('协议诊断分母或payload身份不符')
    opener = gzip.open if payload_path.suffix == '.gz' else open
    with opener(payload_path, 'rt', encoding='utf-8') as stream:
        payloads = [json.loads(line) for line in stream if line.strip()]
    expected = {row['request_id']: (row['input_tokens'], digest(row['payload'])) for row in payloads}
    with (Path(point['directory']) / 'requests.jsonl').open() as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    if len(expected) != case['requests'] or set(expected) != {row['request_id'] for row in rows}:
        raise ValueError('协议诊断请求manifest分母或ID不符')
    deployments = {row.get('deployment_id') for row in rows}
    if len(deployments) != 1 or not next(iter(deployments)):
        raise ValueError('协议诊断不能混合部署身份')
    for row in rows:
        if (row.get('source_sha256') != task['inputs']['source_sha256']
                or row.get('model_revision') != task['inputs']['model_revision']
                or row.get('workload_sha256') != checksum or row.get('protocol') != protocol
                or (row.get('expected_input_tokens'), row.get('payload_sha256')) != expected.get(row['request_id'])):
            raise ValueError('协议诊断原始请求身份不符')
    return dict(case=case, protocol=protocol, workload_sha256=checksum, deployment_id=next(iter(deployments)),
                task_workload_sha256=task['inputs']['workload_sha256'], diagnostic_dataset_bound=True)


def search_cohort(root, item):
    """只读独立搜索批次；用冻结合同和原始请求身份链绑定实际测量。"""
    run = within(root, item['run_dir'])
    task_path = measurement_path(root, run, Path('task.json'))
    task_sha = sha(task_path)
    if not re.fullmatch(r'[a-f0-9]{64}', str(item.get('task_sha256', ''))) or task_sha != item['task_sha256']:
        raise ValueError('独立搜索批次任务文件摘要不符')
    task = measured_task(root, run)
    if task['workflow'] != 'best' or task.get('purpose') != 'formal' or task.get('acceptance_profile') != 'serving_v1':
        raise ValueError('独立搜索批次必须为Best serving_v1正式搜索合同')
    inputs = task['inputs']
    if any(not isinstance(inputs.get(k), str) or not inputs[k] for k in
           ['source_sha256', 'workload_sha256', 'model_revision', 'image']):
        raise ValueError('独立搜索批次缺少冻结身份')
    state = read(run / 'state.json')
    contract = digest(task)
    if state.get('contract_sha256') != contract or state.get('workflow') != 'best' or not state.get('run_id'):
        raise ValueError('独立搜索批次state与冻结任务身份不符')

    def bound_asset(name):
        path = within(root, task[name])
        checksum = sha(path)
        if not any(within(root, entry['path']) == path and entry['sha256'] == checksum
                   for entry in task.get('assets', {}).values()):
            raise ValueError('独立搜索批次冻结asset摘要不符：' + name)
        return path, checksum

    manifest_path, workload = bound_asset('dataset_manifest')
    if workload != inputs['workload_sha256']:
        raise ValueError('独立搜索批次负载摘要不符')
    search_path, search_sha = bound_asset('search_contract')
    dataset, search = read(manifest_path), read(search_path)
    cases = {case['id']: case for case in dataset['cases']}
    candidates = {c['id']: c for c in search['candidates']}
    if len(cases) != len(dataset['cases']) or len(candidates) != len(search['candidates']):
        raise ValueError('独立搜索批次重复case或候选身份')
    representatives = search['representative_cases']
    if len(set(representatives)) != len(representatives) or not set(representatives) <= set(cases):
        raise ValueError('独立搜索批次代表case非法')
    cohort_id = digest([str(run.relative_to(root)), task_sha, state['run_id']])
    cohort_label = item.get('label', run.name)
    if not isinstance(cohort_label, str) or not cohort_label.strip():
        raise ValueError('独立搜索批次标签必须为非空文字')
    metadata = dict(id=cohort_id, label=cohort_label, run_dir=str(run.relative_to(root)),
        run_id=state['run_id'], task_sha256=task_sha, contract_sha256=contract,
        search_contract_sha256=search_sha, **inputs, status=state.get('status'),
        owned_services_cleaned=state.get('owned_services_cleaned'), trials=[])
    points, seen_trials, profiles = {}, set(), {}
    for trial in read(run / 'search_state.json').get('trials', []):
        cid, group = trial['candidate_id'], trial['group']
        if cid not in candidates or type(group) is not int or not 0 <= group < search['repeat_groups'] or (cid, group) in seen_trials:
            raise ValueError('独立搜索批次未知／重复候选或组号')
        seen_trials.add((cid, group))
        metadata['trials'].append(dict(candidate_id=cid, group=group, status=trial['status'],
            cleaned=trial.get('cleaned'), case_count=len(trial.get('cases', {})),
            errors=trial.get('errors', trial.get('error'))))
        if not trial.get('cases'):
            continue
        candidate = candidates[cid]
        if candidate.get('source_sha256', inputs['source_sha256']) != inputs['source_sha256']:
            raise ValueError('独立搜索批次候选源码身份不符')
        if cid not in profiles:
            profile_path = within(root, candidate['platform_config'])
            if sha(profile_path) != candidate['platform_sha256']:
                raise ValueError('独立搜索批次平台摘要不符')
            profiles[cid] = read(profile_path)
        profile = profiles[cid]
        runtime = trial.get('deployment', {})
        gpu, keys = profile['resources']['gpu_count'], profile['resources']['keys']
        if (type(gpu) is not int or gpu < 1 or len(keys) != gpu or len(set(keys)) != gpu
                or not set(keys) <= set(task['resources']['keys'])
                or runtime.get('active_gpu_count') != gpu or runtime.get('gpu_uuids') != keys
                or runtime.get('image') != inputs['image'] or not runtime.get('deployment_id')
                or not re.fullmatch(r'[a-f0-9]{64}', str(runtime.get('effective_config_sha256', '')))):
            raise ValueError('独立搜索批次GPU／镜像／部署身份不符')
        trial_dir = measurement_path(root, run, Path(trial['directory']))
        expected_identity = dict(run_id=state['run_id'], workflow='best', contract_sha256=contract, **inputs)
        receipts = []
        for step in ['deploy', 'benchmark_deploy']:
            path = measurement_path(root, trial_dir, Path(step) / 'result.json')
            if path.exists():
                receipt = read(path)
                if receipt.get('runtime', {}).get('deployment_id') == runtime['deployment_id']:
                    receipts.append((path, receipt))
        if (len(receipts) != 1 or receipts[0][1].get('kind') != 'measured'
                or receipts[0][1].get('identity') != expected_identity
                or receipts[0][1].get('runtime') != runtime):
            raise ValueError('独立搜索批次缺少唯一同部署measured凭据')
        receipt_sha = sha(receipts[0][0])
        for case_id, record in trial.get('cases', {}).items():
            if case_id not in representatives:
                raise ValueError('独立搜索批次case未在冻结代表负载中')
            case = cases[case_id]
            if case.get('capability') != 'SUPPORTED':
                raise ValueError('独立搜索批次case不受支持')
            # 状态目录是相对run的路径；绝对路径也必须仍属于本trial。
            directory = measurement_path(root, trial_dir / 'benchmark', run / record['directory'])
            for filename in ['summary.json', 'requests.jsonl']:
                measurement_path(root, directory, Path(filename))
            point = verify_measurement(directory, record['summary'])
            summary = point['summary']
            if (summary['case_id'] != case_id or summary['gpu_count'] != gpu
                    or summary['planned'] != case['requests'] or summary.get('payload_sha256') != case['sha256']
                    or summary['passed'] is True and point['fixed256'] != summary['success']):
                raise ValueError('独立搜索批次分母／case／GPU／固定输出不符')
            protocol = case.get('protocol', dataset.get('protocol', 'openai_completions_v1'))
            if 'protocol' not in case and protocol == 'OpenAI Completions, explicit actual chat-template token prompt':
                protocol = 'openai_completions_v1'
            if protocol not in ['openai_completions_v1', 'kseo_messages_v1']:
                raise ValueError('独立搜索批次协议不受支持')
            payload_path = within(root, manifest_path.parent / case['file'])
            if not payload_path.is_relative_to(manifest_path.parent) or sha(payload_path) != case['sha256']:
                raise ValueError('独立搜索批次payload摘要不符')
            cache_key = (str(payload_path), case['sha256'])
            if cache_key not in PAYLOAD_CACHE:
                opener = gzip.open if payload_path.suffix == '.gz' else open
                expected = {}
                with opener(payload_path, 'rt', encoding='utf-8') as stream:
                    for line in stream:
                        if not line.strip():
                            continue
                        row = json.loads(line)
                        if row['request_id'] in expected:
                            raise ValueError('独立搜索批次payload请求ID重复')
                        expected[row['request_id']] = (row['input_tokens'], digest(row['payload']))
                if len(expected) != case['requests']:
                    raise ValueError('独立搜索批次payload分母不符')
                PAYLOAD_CACHE[cache_key] = expected
            expected = PAYLOAD_CACHE[cache_key]
            with (directory / 'requests.jsonl').open(encoding='utf-8') as stream:
                rows = [json.loads(line) for line in stream if line.strip()]
            if not {row['request_id'] for row in rows} <= set(expected):
                raise ValueError('独立搜索批次未知请求ID')
            raw_identity = dict(run_id=state['run_id'], contract_sha256=contract, trial_id=trial_dir.name,
                candidate_id=cid, group=group, case_id=case_id, deployment_id=runtime['deployment_id'])
            for row in rows:
                if (any(row.get(k) != v for k, v in raw_identity.items())
                        or any(k in row and row[k] != inputs[k] for k in ['source_sha256', 'model_revision', 'workload_sha256'])
                        or row.get('protocol', 'openai_completions_v1') != protocol
                        or (row.get('expected_input_tokens'), row.get('payload_sha256')) != expected[row['request_id']]):
                    raise ValueError('独立搜索批次原始请求身份链不符')
            if sha(directory / 'requests.jsonl') != point['raw_sha256']:
                raise ValueError('独立搜索批次raw读取期间改变')
            key = ':'.join(['search-cohort', cohort_id, str(group), cid, case_id, point['raw_sha256']])
            points[key] = dict(point, kind='search', case_id=case_id, case=case, protocol=protocol,
                workload_sha256=workload, source_sha256=inputs['source_sha256'], search_cohort_id=cohort_id,
                deployment_id=runtime['deployment_id'], deployment_receipt_sha256=receipt_sha,
                label=cohort_label + '／' + cid + '／第' + str(group + 1) + '组',
                independent_passed=record.get('independent', {}).get('passed'))
    return points, metadata



def collect(root, report):
    events, datasets, states, apis = {}, [], [], []
    source_metadata = []
    cohorts = []
    identities = set()
    model_revisions = set()
    client_events = {}
    for source in report.get('sources', []):
        run = within(root, source['run_dir'])
        if not (run / 'state.json').exists():
            continue
        task = measured_task(root, run)
        if task['workflow'] != report['workflow']:
            raise ValueError('报告与运行Workflow不一致')
        identities.add((task['inputs']['model_revision'], task['inputs']['workload_sha256']))
        model_revisions.add(task['inputs']['model_revision'])
        report_source_id = digest(dict(kind='source', run_dir=str(run.relative_to(root)), source=source))
        source_metadata.append({**task['inputs'], 'label': source.get('label', run.name), 'report_source_id': report_source_id})
        state = read(run / 'state.json')
        states.append(state)
        dataset_path = within(root, task['dataset_manifest'])
        if sha(dataset_path) != task['inputs']['workload_sha256']:
            raise ValueError('负载manifest摘要不符')
        dataset = read(dataset_path)
        datasets.append(dataset)
        scopes = source.get('scopes', ['benchmark', 'stability', 'api', 'search'])
        for kind, records in state.get('case_results', {}).items():
            if kind not in scopes:
                continue
            if kind == 'benchmark' and task.get('purpose') != 'formal':
                raise ValueError('诊断运行不能充当正式性能矩阵')
            for cid, row in records.items():
                directory = measurement_path(root, run, Path(row['directory']))
                point = verify_measurement(directory, row['summary'])
                if point['summary']['case_id'] != cid:
                    raise ValueError('case身份不符')
                if kind == 'benchmark' and point['summary']['passed'] is True and point['fixed256'] != point['summary']['success']:
                    raise ValueError('正式速度通过标记与固定256输出矛盾')
                key = ':'.join([str(run.relative_to(root)), kind, cid, point['raw_sha256']])
                events[key] = dict(point, kind=kind, case_id=cid, source_sha256=task['inputs']['source_sha256'], report_source_id=report_source_id, label=source.get('label', run.name))
        search = read(run / 'search_state.json') if 'search' in scopes and (run / 'search_state.json').exists() else {}
        for trial in search.get('trials', []):
            for cid, row in trial.get('cases', {}).items():
                point = verify_measurement(measurement_path(root, run, Path(row['directory'])), row['summary'])
                key = ':'.join([str(run.relative_to(root)), 'search', str(trial['group']), trial['candidate_id'], cid, point['raw_sha256']])
                events[key] = dict(point, kind='search', case_id=cid, source_sha256=task['inputs']['source_sha256'],
                    label=trial['candidate_id'] + '／第' + str(trial['group'] + 1) + '组', report_source_id=report_source_id, independent_passed=row.get('independent', {}).get('passed'))
        if 'api' in scopes and state.get('results', {}).get('api'):
            apis.append(dict(api=state['results']['api'], runtime=state['results'].get('deploy', {}).get('runtime', {}), source_sha256=task['inputs']['source_sha256']))
        if 'api' in scopes:
            clients = within(root, run / source.get('client_subdir', 'steps/api/clients'))
            runtime = state.get('results', {}).get('deploy', {}).get('runtime', {})
            for cid, _ in CLIENTS:
                path = clients / cid / 'independent.json'
                if not path.exists():
                    continue
                audit = read(path)
                expected = {**runtime, 'source_sha256': task['inputs']['source_sha256']}
                if audit.get('kind') != 'measured' or audit.get('case_id') != cid or audit.get('runtime') != expected:
                    raise ValueError('增量客户端验收不属于当前实际部署')
                client_events['claude:' + str(run.relative_to(root)) + ':' + cid + ':' + sha(path)] = audit
    if report.get('search_cohorts') and report['workflow'] != 'best':
        raise ValueError('独立搜索批次仅适用于Best报告')
    cohort_ids = set()
    source_search_runs = {within(root, source['run_dir']) for source in report.get('sources', [])
                          if 'search' in source.get('scopes', ['benchmark', 'stability', 'api', 'search'])}
    for item in report.get('search_cohorts', []):
        if within(root, item['run_dir']) in source_search_runs:
            raise ValueError('同一运行的search不能在sources与独立搜索批次重复登记')
        cohort_events, metadata = search_cohort(root, item)
        if metadata['id'] in cohort_ids:
            raise ValueError('独立搜索批次重复登记')
        cohort_ids.add(metadata['id'])
        cohorts.append(metadata)
        model_revisions.add(metadata['model_revision'])
        source_metadata.append({**metadata, 'search_cohort_id': metadata['id']})
        events.update(cohort_events)
    for item in report.get('measurements', []):
        run = within(root, item['run_dir'])
        task = measured_task(root, run)
        if task['workflow'] != report['workflow'] or item['kind'] not in ['stability', 'diagnostic']:
            raise ValueError('额外测量只能显式登记本Workflow的稳定性或诊断')
        model_revisions.add(task['inputs']['model_revision'])
        explicit_diagnostic = item['kind'] == 'diagnostic' and 'dataset_manifest' in item
        if 'dataset_manifest' in item and not explicit_diagnostic:
            raise ValueError('不同协议负载只能登记为诊断，不能填补正式矩阵或稳定性')
        if not explicit_diagnostic:
            identities.add((task['inputs']['model_revision'], task['inputs']['workload_sha256']))
        directory = measurement_path(root, run, Path(item['directory']))
        if not (directory / 'summary.json').exists():
            continue
        point = verify_measurement(directory)
        details = protocol_diagnostic(root, task, item, point) if explicit_diagnostic else {}
        report_source_id = digest(dict(kind='measurement', run_dir=str(run.relative_to(root)), measurement=item))
        source_metadata.append({**task['inputs'], **{key: details[key] for key in ['protocol', 'workload_sha256', 'task_workload_sha256'] if key in details}, 'label': item['label'], 'report_source_id': report_source_id})
        key = ':'.join([str(directory.relative_to(root)), item['kind'], details.get('workload_sha256', ''), details.get('protocol', ''), point['raw_sha256']])
        events[key] = dict(point, **details, kind=item['kind'], case_id=point['summary']['case_id'], source_sha256=task['inputs']['source_sha256'], report_source_id=report_source_id, label=item['label'])
    for item in report.get('api_reports', []):
        path = within(root, item['path'])
        if not path.exists():
            continue
        run = within(root, item['run_dir'])
        task = measured_task(root, run)
        identities.add((task['inputs']['model_revision'], task['inputs']['workload_sha256']))
        model_revisions.add(task['inputs']['model_revision'])
        api = read(path)
        if api.get('kind') != 'measured' or api.get('source_sha256') != task['inputs']['source_sha256'] or task['workflow'] != report['workflow']:
            raise ValueError('API报告的真实身份与实际任务不符')
        runtime = read(run / 'state.json').get('results', {}).get('deploy', {}).get('runtime', {})
        observed = api.get('runtime', {})
        if not runtime or any(key not in runtime or observed.get(key) != runtime[key] for key in
                              ['deployment_id', 'image', 'effective_config_sha256', 'gpu_uuids', 'active_gpu_count']):
            raise ValueError('API报告不属于声明运行的实际部署')
        apis.append(api)
    if len(model_revisions) > 1:
        raise ValueError('同一报告不能混入不同模型')
    if len(identities) > 1:
        raise ValueError('同一矩阵不能混入不同模型或不同负载')
    for record in apis:
        api = record.get('api', {})
        client = api.get('client_acceptance') or record.get('claude') or {}
        runtime = record.get('runtime', {})
        if client:
            cases = client.get('cases', [])
            ids = [x.get('case_id') for x in cases]
            expected_runtime = {**runtime, 'source_sha256': record.get('source_sha256')}
            if client.get('kind') != 'measured' or len(ids) != len(set(ids)) or not set(ids) <= {cid for cid, _ in CLIENTS}:
                raise ValueError('客户端报告种类或任务身份非法')
            if client.get('runtime') != expected_runtime or any(x.get('runtime') != expected_runtime for x in cases):
                raise ValueError('客户端记录不属于当前API部署')
            if client.get('passed') is True and (len(cases) != 5 or not all(x.get('passed') is True for x in cases)):
                raise ValueError('客户端通过标记与五类结果矛盾')
    acceptance = None
    if report.get('acceptance_report'):
        path = within(root, report['acceptance_report'])
        if path.exists():
            if not report.get('acceptance_sha256') or sha(path) != report['acceptance_sha256']:
                raise ValueError('独立验收报告必须固定摘要；不能随意继承通过标记')
            acceptance = read(path)
    accepted = bool(acceptance and acceptance.get('kind') == 'measured' and acceptance.get('status') == 'COMPLETED'
        and acceptance.get('acceptance_gates') and all(v is True for v in acceptance['acceptance_gates'].values())
        and acceptance.get('independent_audit', {}).get('passed') is True)
    selected = {kind: {} for kind in ['benchmark', 'stability']}
    for event in events.values():
        if event['kind'] in selected:
            selected[event['kind']][event['case_id']] = event
    bindings = {kind: {cid: e['raw_sha256'] for cid, e in values.items()} for kind, values in selected.items()}
    if accepted:
        latest_api = apis[-1] if apis else {}
        api = latest_api.get('api', {})
        checks = api.get('checks', {})
        client = api.get('client_acceptance') or latest_api.get('claude') or {}
        client_cases = client.get('cases', [])
        api_complete = api.get('passed') is True and all(
            (checks.get(name, {}).get('passed') if isinstance(checks.get(name), dict) else checks.get(name)) is True
            for name in REQUIRED_API)
        client_complete = (client.get('kind') == 'measured' and client.get('passed') is True
            and {case.get('case_id') for case in client_cases} == {cid for cid, _ in CLIENTS}
            and len(client_cases) == 5 and all(case.get('passed') is True for case in client_cases))
        dataset = datasets[-1] if datasets else {}
        supported = {case['id']: case for case in dataset.get('cases', []) if case.get('capability') == 'SUPPORTED'}
        stability = dataset.get('stability', {})
        full_matrix = bool(supported) and set(selected['benchmark']) == set(supported) and all(
            selected['benchmark'][cid]['summary']['planned'] == case['requests'] for cid, case in supported.items())
        full_stability = (stability.get('requests') == 1200 and set(selected['stability']) == {stability.get('id')}
            and all(event['summary']['planned'] == event['summary']['success'] == 1200 for event in selected['stability'].values()))
        accepted = (acceptance.get('report_measurements') == bindings
            and acceptance.get('api_binding_sha256') == digest(apis[-1] if apis else {})
            and all(e['summary']['passed'] is True for values in selected.values() for e in values.values())
            and bool(selected['benchmark']) and bool(selected['stability']) and api_complete and client_complete
            and full_matrix and full_stability and latest_api.get('cleanup_passed', True) is True)
    return dict(events=events, client_events=client_events, dataset=datasets[-1] if datasets else None, states=states, api=apis[-1] if apis else {}, accepted=accepted,
        source_metadata=source_metadata, search_cohorts=cohorts,
        editorial=collect_editorial(root, report),
        acceptance_sha256=report.get('acceptance_sha256'), report_kind='measured', measurement_bindings=bindings,
        api_binding_sha256=digest(apis[-1] if apis else {}))


def cell(value):
    if value is None:
        return ''
    if type(value) is float:
        return f'{value:.2f}'
    if type(value) is bool:
        return '通过' if value else '未通过'
    return str(value)


class Document:
    def __init__(self, title):
        self.title, self.blocks, self.headings, self.figures = title, [], [], {}
    def heading(self, text, level=2):
        identity = 'section-' + str(len(self.headings) + 1)
        self.headings.append(dict(id=identity, title=text, level=level - 1))
        self.blocks.append(('heading', (text, level, identity)))
    def text(self, text):
        self.blocks.append(('text', text))
    def authored_text(self, text):
        self.blocks.append(('authored_text', text))
    def table(self, headers, rows):
        self.blocks.append(('table', (headers, [[cell(x) for x in row] for row in rows])))
    def figure(self, filename, svg, caption):
        if not re.fullmatch(r'[a-z0-9-]+\.svg', filename) or filename in self.figures:
            raise ValueError('曲线文件名非法或重复')
        self.figures[filename] = svg
        self.blocks.append(('figure', (filename, caption)))
    def render(self, asset_prefix='figures/'):
        markdown = ['# ' + self.title, '']
        body = []
        opened = False
        for kind, value in self.blocks:
            if kind == 'heading':
                text, level, identity = value
                markdown += ['#' * level + ' ' + text, '']
                if opened:
                    body.append('<a class="back" href="#toc">返回目录</a></section>')
                body.append('<section>')
                opened = True
                body.append(f'<h{level} id="{identity}" data-report-heading="true">{html.escape(text)}</h{level}>')
            elif kind in ('text', 'authored_text'):
                markdown += [html.escape(value) if kind == 'authored_text' else value, '']
                body.append('<p>' + html.escape(value) + '</p>')
            elif kind == 'figure':
                filename, caption = value
                path = asset_prefix + filename
                markdown += ['![' + caption + '](' + path + ')', '', caption, '']
                body.append('<figure><img src="' + html.escape(path, quote=True) + '" alt="' + html.escape(caption, quote=True) + '"><figcaption>' + html.escape(caption) + '</figcaption></figure>')
            else:
                headers, rows = value
                markdown += ['| ' + ' | '.join(headers) + ' |', '| ' + ' | '.join(['---'] * len(headers)) + ' |']
                markdown += ['| ' + ' | '.join(v.replace('|', '&#124;').replace('\n', ' ') for v in row) + ' |' for row in rows]
                markdown.append('')
                body.append('<div class="table-scroll"><table><thead><tr>' + ''.join('<th>' + html.escape(v) + '</th>' for v in headers) + '</tr></thead><tbody>' + ''.join('<tr>' + ''.join('<td>' + html.escape(v) + '</td>' for v in row) + '</tr>' for row in rows) + '</tbody></table></div>')
        if opened:
            body.append('<a class="back" href="#toc">返回目录</a></section>')
        navigation = ''.join('<a class="nav-link depth-' + str(h['level']) + '" href="#' + h['id'] + '">' + html.escape(h['title']) + '</a>' for h in self.headings)
        document = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>' + html.escape(self.title) + '</title><style>' + CSS + '</style><button id="menu" aria-expanded="false">章节导航</button><nav id="sidebar">' + navigation + '</nav><main><h1>' + html.escape(self.title) + '</h1><nav id="toc">' + navigation + '</nav>' + ''.join(body) + '</main><script>' + SCRIPT + '</script></html>'
        return '\n'.join(markdown), document


def latency_curves(doc, cases, selected, prefix, asset_namespace=''):
    """标准 SVG 实测曲线；按实际源码、GPU 和来源分线，不合并跨配置数据。"""
    chosen = [(case, selected[case['id']]) for case in cases
              if case['id'] in selected and case['body_tokens'] in (65536, 131072)]
    identities = sorted({(event['source_sha256'], event['summary']['gpu_count'], event['label']) for _, event in chosen})
    if not chosen:
        return
    colors = ['#1766b8', '#c65d16', '#328044', '#8d4daf', '#007d87', '#b93d5c']
    width, height = 960, 440 + 24 * len(identities)
    prefix_label = f'{100 * prefix:g}'
    for metric, label, unit, scale in [('ttft_ms', 'TTFT', 's', 1000), ('tpot_ms', 'TPOT', 'ms/token', 1)]:
        svg = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-label="{label} Mean and P90, prefix {prefix_label}%">',
               '<rect width="100%" height="100%" fill="white"/>',
               '<style>text{font-family:Arial,"Noto Sans CJK SC",sans-serif;fill:#28333d;font-size:14px}</style>',
               f'<text x="480" y="26" text-anchor="middle" font-size="19">{label} 均值 / P90 · 前缀目标 {prefix_label}%</text>']
        for panel, length in enumerate([65536, 131072]):
            panel_values = [(case, event) for case, event in chosen if case['body_tokens'] == length]
            x0, y0, plot_width, plot_height = 70 + panel * 475, 66, 370, 280
            values = [event['summary'][metric][field] / scale for _, event in panel_values for field in ['mean', 'p90']
                      if event['summary'][metric][field] is not None]
            maximum = max(values, default=1) or 1
            magnitude = 10 ** math.floor(math.log10(maximum))
            upper = math.ceil(maximum / magnitude * 2) / 2 * magnitude
            concurrencies = sorted({case['concurrency'] for case, _ in panel_values})
            left, right = min(concurrencies, default=1), max(concurrencies, default=1)
            def x(concurrency):
                return x0 + (math.log2(concurrency / left) / math.log2(right / left) if right > left else .5) * plot_width
            def y(value):
                return y0 + plot_height - value / upper * plot_height
            svg.append(f'<text x="{x0 + plot_width / 2}" y="53" text-anchor="middle">输入 {length // 1024}K</text>')
            svg.append(f'<text x="{x0}" y="{y0 - 4}">{label} ({unit})</text>')
            for tick in range(5):
                value = upper * tick / 4
                ordinate = y(value)
                svg.append(f'<line x1="{x0}" y1="{ordinate:.2f}" x2="{x0 + plot_width}" y2="{ordinate:.2f}" stroke="#e2e6ea"/>')
                svg.append(f'<text x="{x0 - 8}" y="{ordinate + 5:.2f}" text-anchor="end">{value:.2f}</text>')
            for concurrency in concurrencies:
                svg.append(f'<text x="{x(concurrency):.2f}" y="{y0 + plot_height + 22}" text-anchor="middle">{concurrency}</text>')
            svg.append(f'<text x="{x0 + plot_width / 2}" y="{y0 + plot_height + 48}" text-anchor="middle">并发（对数刻度）</text>')
            if not values:
                svg.append(f'<text x="{x0 + plot_width / 2}" y="{y0 + 140}" text-anchor="middle">尚无实测点</text>')
            for identity_index, identity in enumerate(identities):
                series = sorted([(case, event) for case, event in panel_values
                                 if (event['source_sha256'], event['summary']['gpu_count'], event['label']) == identity], key=lambda pair: pair[0]['concurrency'])
                for field, dash in [('mean', ''), ('p90', ' stroke-dasharray="7 4"')]:
                    points = [(x(case['concurrency']), y(event['summary'][metric][field] / scale), case, event)
                              for case, event in series if event['summary'][metric][field] is not None]
                    if len(points) > 1:
                        coordinates = ' '.join(f'{a:.2f},{b:.2f}' for a, b, _, _ in points)
                        svg.append(f'<polyline points="{coordinates}" fill="none" stroke="{colors[identity_index % len(colors)]}" stroke-width="2"{dash}/>')
                    for abscissa, ordinate, case, event in points:
                        title = f"{case['id']}, {field}={event['summary'][metric][field] / scale:.2f} {unit}, n={event['summary']['success']}, source={identity[0]}"
                        if field == 'mean':
                            svg.append(f'<circle cx="{abscissa:.2f}" cy="{ordinate:.2f}" r="3.5" fill="{colors[identity_index % len(colors)]}"><title>{html.escape(title)}</title></circle>')
                        else:
                            svg.append(f'<rect x="{abscissa - 3:.2f}" y="{ordinate - 3:.2f}" width="6" height="6" fill="white" stroke="{colors[identity_index % len(colors)]}"><title>{html.escape(title)}</title></rect>')
        for index, (source, gpu, origin) in enumerate(identities):
            ordinate = 421 + 24 * index
            svg.append(f'<line x1="70" y1="{ordinate}" x2="102" y2="{ordinate}" stroke="{colors[index % len(colors)]}" stroke-width="3"/>')
            legend = f'来源 {index + 1}：{origin}；{gpu} GPU；源码 {source[:12]}；实线圆点=均值，虚线方点=P90'
            svg.append(f'<text x="112" y="{ordinate + 5}">{html.escape(legend)}</text>')
        svg.append('</svg>')
        caption = f'{label} 64K／128K实测曲线，前缀目标{prefix_label}%。横轴为并发，纵轴为{unit}；每点来自对应case成功请求的均值或P90，图线按实际来源、源码和GPU数分组。样本数及完整身份见表格与机器可读材料。'
        doc.figure(asset_namespace + f'{metric.replace("_", "-")}-p{prefix_label.replace(".", "d")}.svg', ''.join(svg), caption)


def speed_tables(doc, cases, selected, headers):
    groups = [[], [], []]
    for case in cases:
        event = selected.get(case['id'])
        summary = event['summary'] if event else {}
        length = str(case['body_tokens'] // 1024) + 'K' if case['body_tokens'] % 1024 == 0 else str(case['body_tokens'])
        base = [length + ('（不支持）' if case.get('capability') == 'UNSUPPORTED' else ''), case['concurrency']]
        def metric(name, field):
            return summary.get(name, {}).get(field)
        reference = None
        if summary and metric('ttft_ms', 'mean') is not None and metric('tpot_ms', 'mean') is not None:
            reference = '是' if metric('ttft_ms', 'mean') <= 10000 and metric('tpot_ms', 'mean') <= 50 else '否'
        groups[0].append(base + [metric('ttft_ms', 'mean'), metric('ttft_ms', 'p90'), metric('tpot_ms', 'mean'), metric('tpot_ms', 'p90'), metric('e2e_seconds', 'mean'), metric('e2e_seconds', 'p90'), reference])
        groups[1].append(base + [metric('ttft_ms', 'p50'), metric('ttft_ms', 'p99'), metric('tpot_ms', 'p50'), metric('tpot_ms', 'p99'), metric('e2e_seconds', 'p50'), metric('e2e_seconds', 'p99')])
        cache = f"{100 * summary['cache_read_tokens'] / summary['input_tokens']:.2f}%" if summary.get('input_tokens') else None
        planned, completed = summary.get('planned'), summary.get('success')
        groups[2].append(base + [planned, completed, event['fixed256'] if event else None,
            planned - completed if planned is not None and completed is not None else None, cache,
            summary.get('output_tokens_per_second'), summary.get('total_tokens_per_second'), summary.get('tpgs')])
    notes = ['均值／P90按客户端逐请求统计；满足均值SLA仅表示TTFT≤10000ms、TPOT≤50ms/token的参考状态，不参与技术验收、选择或停止。',
             'P50／P99来自同一case的原始请求，使用包含端点的线性插值；完整耗时单位为秒。',
             '请求、完成、固定256、缓存usage和吞吐均经原始记录重算。总处理为输入（含缓存）加输出，按实际活动GPU数计算每GPU总吞吐；未测或不支持的项留空。']
    for group, rows, note in zip(headers, groups, notes):
        doc.table(group, rows)
        doc.text(note)
        observed = [selected[case['id']]['summary'] for case in cases if case['id'] in selected]
        if observed:
            if group is headers[0]:
                values = [summary['ttft_ms']['mean'] for summary in observed if summary['ttft_ms']['mean'] is not None]
                if values:
                    doc.text(f'本表已有{len(observed)}个实测case，TTFT均值范围为{min(values):.2f}～{max(values):.2f} ms；各行分别对应所列输入长度与并发。')
            elif group is headers[1]:
                values = [summary['tpot_ms']['p99'] for summary in observed if summary['tpot_ms']['p99'] is not None]
                if values:
                    doc.text(f'本表TPOT P99范围为{min(values):.2f}～{max(values):.2f} ms/token；每一分位数均来自该行自己的请求集合。')
            else:
                doc.text(f'本表已完成{sum(summary["success"] for summary in observed)}／{sum(summary["planned"] for summary in observed)}条计划请求；固定256数与实际完成数分别列示，缓存命中使用实际usage。')


def source_gpu_counts(identity, events):
    """按实际采集来源归属汇总用卡数；展示标签不作为新数据的身份。"""
    def matches(event):
        if event['source_sha256'] != identity['source_sha256']:
            return False
        for key in ['report_source_id', 'search_cohort_id']:
            if identity.get(key):
                return event.get(key) == identity[key]
        return (event['label'] == identity['label']
                and not event.get('report_source_id') and not event.get('search_cohort_id'))
    return sorted({event['summary']['gpu_count'] for event in events if matches(event)})


LAUNCH_ITEMS = [
    ('最大上下文', True), ('测试长度', True), ('并发', True), ('成功率', True),
    ('TTFT 均值', True), ('TTFT P50', False), ('TTFT P90', False), ('TTFT P99', False),
    ('TPOT 均值', True), ('TPOT P50', False), ('TPOT P90', False), ('TPOT P99', False),
    ('稳定性', True), ('协议', True), ('模型能力回归', True)]
LAUNCH_VERDICTS = {'通过', '不通过', '证据不足'}


def launch_conclusion_defaults():
    return dict(schema='launch_conclusion_v1', overall='证据不足', performance='证据不足',
        capability='证据不足', summary='尚无完整的业务上线验收证据，不能宣称服务已获准生产上线。',
        scope='', configuration='', rate_limit='', risks='', observations='',
        deployment_owner='', platform_reviewer='', launch_time='',
        criteria=[dict(item=name, standard='', current=None, previous=None, change=None,
                       verdict='证据不足' if hard else '仅报告', evidence='')
                  for name, hard in LAUNCH_ITEMS], capability_results=[])


def append_launch_conclusion(doc, content=None):
    """业务上线结论是独立作者说明，不修改Workflow技术验收或原始指标。"""
    data = launch_conclusion_defaults() if content is None else json.loads(content)
    if not isinstance(data, dict) or data.get('schema') != 'launch_conclusion_v1':
        raise ValueError('上线结论须使用launch_conclusion_v1 JSON')
    for name in ['overall', 'performance', 'capability']:
        if data.get(name) not in LAUNCH_VERDICTS:
            raise ValueError('上线结论状态须为通过、不通过或证据不足')
    criteria = data.get('criteria')
    if not isinstance(criteria, list) or len(criteria) != len(LAUNCH_ITEMS):
        raise ValueError('上线结论必须逐项保留完整验收清单')
    names = [row.get('item') for row in criteria]
    if names != [name for name, _ in LAUNCH_ITEMS]:
        raise ValueError('上线验收项缺失、重复或顺序不符')
    for row, (_, hard) in zip(criteria, LAUNCH_ITEMS):
        if row.get('verdict') not in (LAUNCH_VERDICTS if hard else {'仅报告'}):
            raise ValueError('验收项状态无效；分位数仅报告')
        if hard and row['verdict'] == '通过' and not all(row.get(k) for k in ['standard', 'current', 'evidence']):
            raise ValueError('通过项必须填写标准、实际结果和证据说明')
    performance_rows = [row for row, (_, hard) in zip(criteria, LAUNCH_ITEMS)
                        if hard and row['item'] != '模型能力回归']
    if data['performance'] == '通过' and any(row['verdict'] != '通过' for row in performance_rows):
        raise ValueError('性能证据未齐不能声明性能验收通过')
    if data['capability'] == '通过' and criteria[-1]['verdict'] != '通过':
        raise ValueError('能力证据未齐不能声明能力验收通过')
    if data['overall'] == '通过' and (data['performance'] != '通过' or data['capability'] != '通过'):
        raise ValueError('性能和能力均通过才可声明上线通过')
    if data['overall'] != '不通过' and ('不通过' in [data['performance'], data['capability']]
                                     or any(row['verdict'] == '不通过' for row in criteria)):
        raise ValueError('存在不通过项时总体结论必须为不通过')
    if data['performance'] != '不通过' and any(row['verdict'] == '不通过' for row in performance_rows):
        raise ValueError('性能不通过项不能被汇总状态掩盖')
    doc.heading('0. 上线结论')
    doc.text('本章面向AI Coding平台组，说明服务能否按业务要求上线。业务上线结论与Workflow技术验证分别记账；已有有效测量继续保留。未测数值留空，不以其他长度、并发、缓存或部署配置的结果替代。')
    doc.heading('0.1 总体判断与交付范围', 3)
    doc.table(['项目', '结论／范围'], [
        ['总体上线结论', data['overall']], ['性能验收', data['performance']],
        ['模型能力验收', data['capability']], ['服务范围与版本', data.get('scope', '')]])
    doc.authored_text(data.get('summary', ''))
    doc.heading('0.2 逐项验收结论', 3)
    doc.table(['验收项', '验收标准', '本版实测', '上一版本实测', '变化', '是否达标', '证据／测试方法'],
        [[row['item'], row.get('standard'), row.get('current'), row.get('previous'),
          row.get('change'), row['verdict'], row.get('evidence')] for row in criteria])
    doc.text('上一版本实测只引用同模型的已署名报告及日期；缺失留空，不能从候选搜索或跨配置数据推定改善。TTFT、TPOT均值按冻结业务合同验收，P50／P90／P99只报告；优化搜索使用的参考线另行说明。')
    doc.heading('0.3 模型能力回归', 3)
    capability = data.get('capability_results', [])
    doc.table(['评测集', '上一版本得分', '本版得分', '变化', '结论／证据'],
        [[row.get(k) for k in ['dataset', 'previous', 'current', 'change', 'evidence']] for row in capability]
        or [['推理加速agent评测集', '', '', '', ''], ['芯片开发agent评测集', '', '', '', '']])
    doc.text('评测集、推理参数与阈值由平台组冻结，核对同模型参考部署与候选部署；禁止截断上下文或降低推理预算换取性能。局部数值一致性和简单客户端任务不能替代能力回归。')
    doc.heading('0.4 上线建议与复核', 3)
    doc.table(['项目', '说明'], [
        ['推荐配置', data.get('configuration')], ['接入与限流', data.get('rate_limit')],
        ['瓶颈／风险／待补项', data.get('risks')], ['上线后观测', data.get('observations')],
        ['部署负责人', data.get('deployment_owner')], ['平台组复核／审批', data.get('platform_reviewer')],
        ['上线时间', data.get('launch_time')]])
    doc.text('TTFT从客户端发出请求计至首个内容token；逐请求TPOT＝（E2E−TTFT）÷（输出token−1），输出不足2 token时不计算TPOT并注明排除数。ITL按实际token时间间隔另报，不以SSE事件数代替token数。成功率按冻结范围的全部请求统计，成功、错误、超时、取消分别列明；超限拒绝单列并说明分母。缓存总量命中率＝缓存读取token总量÷输入token总量，与逐请求命中率分位数分开。')


def build(report, collected, allowed, headers):
    events = [v for k, v in collected['events'].items() if k in allowed]
    points, stable = {}, {}
    for event in events:
        if event['kind'] == 'benchmark':
            points[event['case_id']] = event
        elif event['kind'] == 'stability':
            stable[event['case_id']] = event
    doc = Document(report['title'])
    doc.text('更新时间：' + time.strftime('%Y-%m-%d %H:%M:%S %z') + '。' + ('独立验收记录已完成，范围与来源分别列明。' if collected['accepted'] else '持续测试中，尚未形成完整上线验收结论。'))
    append_launch_conclusion(doc, collected.get('editorial', {}).get('launch_conclusion', {}).get('content'))
    doc.heading('1. 测试说明')
    doc.table(['项目', '内容'], [['模型', report['model']], ['Workflow', report['workflow']], ['精度', ''], ['MFU / Roofline', '']])
    if collected.get('source_metadata'):
        source_rows = []
        for identity in collected['source_metadata']:
            gpu_counts = source_gpu_counts(identity, events)
            image = identity.get('image', '')
            image_digest = image.rsplit('@sha256:', 1)[1][:12] if '@sha256:' in image else ''
            source_rows.append([identity['label'], identity['source_sha256'][:12], identity['model_revision'][:12],
                                identity['workload_sha256'][:12], image_digest, '／'.join(map(str, gpu_counts))])
        doc.table(['来源／配置', '源码摘要', '模型身份摘要', '负载摘要', '基础镜像摘要', '实际GPU数'], source_rows)
        doc.text('摘要展示前12位，完整身份与逐点来源保存在机器可读材料；不同来源分别统计。基础镜像与实际运行时补充环境分别记录，镜像名称不用于推断运行时版本。')
    doc.text('真实测试数据由所列Workflow原始记录生成；历史来源、诊断与正式矩阵分别保存，不跨版本平均。统计重算不是新增GPU测试，也不替代独立HTTP/SSE、数值或最终验收。')
    if collected.get('search_cohorts'):
        doc.table(['独立搜索批次', '任务摘要', '负载摘要', '运行状态', '已登记case', '失败trial', '服务已清理'],
            [[c['label'], c['task_sha256'][:12], c['workload_sha256'][:12], c['status'],
              sum(t['case_count'] for t in c['trials']),
              sum(t['status'] not in ['COMPLETED', 'RUNNING'] for t in c['trials']),
              c['owned_services_cleaned']] for c in collected['search_cohorts']])
        doc.text('独立搜索批次按冻结任务及协议分别出表，保留失败与未完成状态；不填补正式性能矩阵、稳定性或最终验收。')
    doc.heading('2. 核心结论')
    doc.text(f'已记录{len(points)}个正式性能case、{sum(v["summary"]["terminal"] for v in points.values())}条性能请求；稳定性终态{sum(v["summary"]["terminal"] for v in stable.values())}条。参考阈值不决定技术通过或候选选择。')
    api = collected['api'].get('api', {})
    checks = api.get('checks', {})
    doc.table(['API验收项', '实际结果'], [[name, value.get('passed') if isinstance(value, dict) else value] for name, value in checks.items()] or [['', '']])
    doc.heading('2.1 真实Claude Code客户端验收', 3)
    client = api.get('client_acceptance') or collected['api'].get('claude') or {}
    by_client = {x.get('case_id'): x for x in client.get('cases', [])}
    if collected['client_events']:
        by_client = {audit['case_id']: audit for key, audit in collected['client_events'].items() if key in allowed}
    doc.table(['真实客户端任务', '实际结果'], [[name, by_client[cid].get('passed') if cid in by_client else None] for cid, name in CLIENTS])
    doc.text('五类任务必须来自当前实际部署的真实客户端记录。空白表示尚无结果，兼容性诊断不能替代最终选中配置验收。')
    doc.heading('3. 精度测试')
    doc.table(['项目', '结果'], [['综合精度', ''], ['内部Agent 16题', '']])
    doc.heading('4. 推理性能测试')
    doc.heading('4.1 指标与响应要求', 3)
    doc.text('TTFT从请求发出到首个实际生成事件；TPOT=(末个生成事件−首个生成事件)/(实际输出token−1)，包含实际生成的thinking token。SSE事件不能当token；后端ITL直方图与客户端TPOT分位数分别解释。')
    dataset = collected['dataset']
    if dataset:
        for index, prefix in enumerate(sorted({c['shared_prefix_ratio'] for c in dataset['cases']})):
            doc.heading('4.' + str(index + 2) + ' 前缀目标' + f'{100 * prefix:g}' + '%', 3)
            cases = [c for c in dataset['cases'] if c['shared_prefix_ratio'] == prefix]
            speed_tables(doc, cases, points, headers)
            latency_curves(doc, cases, points, prefix)
    else:
        doc.text('')
    groups = {}
    for event in events:
        if event['kind'] in ['search', 'diagnostic']:
            groups.setdefault((event['kind'], event['label'], event['source_sha256'], event['summary']['gpu_count'], event.get('workload_sha256', ''), event.get('protocol', ''), event.get('search_cohort_id', '')), []).append(event)
    if groups:
        doc.heading('4.5 搜索轮次与代表性诊断', 3)
    case_index = {c['id']: c for c in dataset['cases']} if dataset else {}
    for (kind, label, source, gpu, workload, protocol, cohort_id), values in groups.items():
        doc.text(f'配置：{label}；实际GPU：{gpu}；源码：{source}。类型：' + ('搜索实测' if kind == 'search' else '代表性诊断，不外推完整矩阵或优化收益') + '。')
        if protocol:
            doc.text(f'独立协议：{protocol}；负载摘要：{workload}。该组使用自身冻结case与实际分母，不填补正式性能或稳定性验收。')
        cases = []
        for value in values:
            if value.get('case'):
                cases.append(value['case'])
                continue
            if value['case_id'] not in case_index:
                match = re.fullmatch(r'i(\d+)-p(\d+)-c(\d+)', value['case_id'])
                if not match:
                    raise ValueError('额外性能case必须明确长度/前缀/并发')
                case_index[value['case_id']] = dict(id=value['case_id'], body_tokens=int(match[1]), shared_prefix_ratio=int(match[2]) / 100, concurrency=int(match[3]))
            cases.append(case_index[value['case_id']])
        # 同组含多种前缀时分别输出，前缀身份不靠增加自定义列承载。
        for prefix in sorted({c['shared_prefix_ratio'] for c in cases}):
            chosen = [c for c in cases if c['shared_prefix_ratio'] == prefix]
            doc.text('本组前缀目标：' + f'{100 * prefix:g}' + '%。')
            speed_tables(doc, chosen, {v['case_id']: v for v in values}, headers)
            if protocol and any(c['body_tokens'] in [65536, 131072] for c in chosen):
                namespace = 'diagnostic-' + digest([kind, label, source, gpu, workload, protocol, cohort_id])[:12] + '-'
                latency_curves(doc, chosen, {v['case_id']: v for v in values}, prefix, asset_namespace=namespace)
    doc.heading('5. 稳定性测试')
    doc.table(['样本', '成功', '失败', '实际结果'], [[v['summary']['terminal'], v['summary']['success'], v['summary']['failed'], v['summary']['passed']] for v in stable.values()] or [['', '', '', '']])
    doc.text('稳定性样本和速度请求分开计数，保留各自实际环境。缺少样本或独立验收时不宣称已通过完整稳定性。')
    doc.heading('6. 瓶颈分析')
    doc.table(['方向', '实测依据', '结论'], [['长输入prefill', '', ''], ['路由与排队', '', ''], ['通信与kernel', '', ''], ['MFU / Roofline', '', '']])
    for paragraph in collected.get('editorial', {}).get('analysis', {}).get('paragraphs', []):
        doc.authored_text(paragraph)
    doc.heading('7. 业务部署落地建议')
    doc.text('部署推荐应基于相同负载和资源预算的真实对比，保留逐场景差异、失败项和实际源码身份；不以参考阈值替代优化目标。尚未评测的完整精度、B300、MFU和roofline不填造结果。')
    for paragraph in collected.get('editorial', {}).get('deployment_notes', {}).get('paragraphs', []):
        doc.authored_text(paragraph)
    return doc, events


def validate_columns(contract):
    headers = contract.get('headers')
    if headers != EXPECTED_HEADERS or not re.fullmatch(r'[a-f0-9]{64}', str(contract.get('reference_sha256', ''))):
        raise ValueError('必须使用随工具交付的完整参考速度列合同')
    return headers


def generate(config, collected, allowed, triggers):
    root = Path(config['task_root']).resolve()
    destination = within(root, config.get('output_dir', 'report_by_zh'))
    destination.mkdir(parents=True, exist_ok=True)
    process = within(root, destination / '_process')
    if process.parent != destination:
        raise ValueError('过程目录必须是报告目录的直接子目录')
    process.mkdir(exist_ok=True)
    if any(p.is_dir() and p.name != '_process' or p.is_file() and p.suffix not in ['.md', '.html', '.pdf'] for p in destination.iterdir()):
        raise ValueError('报告一级目录只能保留MD/HTML/PDF和唯一_process子目录')
    contract_path = Path(config.get('columns_contract', Path(__file__).resolve().parents[1] / 'docs/report-speed-columns.json')).resolve()
    headers = validate_columns(read(contract_path))
    results = []
    for report, data in zip(config['reports'], collected):
        stem = report['stem']
        if not re.fullmatch(r'[\w.-]+', stem) or stem in ['.', '..'] or len(stem.encode()) > 200:
            raise ValueError('报告文件名非法')
        visible_complete = all(key in allowed for key, event in data['events'].items() if event['kind'] in ['benchmark', 'stability'])
        visible_complete &= all(key in allowed for key in data['client_events'])
        visible = {**data, 'accepted': bool(data['accepted'] and visible_complete)}
        doc, events = build(report, visible, allowed, headers)
        markdown, document = doc.render()
        if re.search(r'/n[f]s/|192[.]168[.]|file[:][/][/]|ai[-]220[-]', markdown + document):
            raise ValueError('可交付报告含内部环境标识，修正展示字段后重试')
        stage = process / report['workflow'] / str(time.time_ns())
        stage.mkdir(parents=True)
        if doc.figures:
            (stage / 'figures').mkdir()
            for filename, svg in doc.figures.items():
                (stage / 'figures' / filename).write_text(svg, encoding='utf-8')
        (stage / 'report.md').write_text(markdown, encoding='utf-8')
        (stage / 'report.html').write_text(document, encoding='utf-8')
        editorial_sources = {}
        for section, note in data.get('editorial', {}).items():
            target = stage / 'editorial' / (section + '.md')
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(note['content'].encode('utf-8'))
            if sha(target) != note['sha256']:
                raise ValueError('作者说明快照摘要不符')
            editorial_sources[section] = dict(path=note['path'], sha256=note['sha256'],
                snapshot=str(target.relative_to(stage)), kind='authored_interpretation')
        save(stage / 'evidence.json', dict(kind='measured', accepted=visible['accepted'], acceptance_sha256=data['acceptance_sha256'],
            columns_contract_sha256=sha(contract_path), trigger_events=triggers, events=events, sections=doc.headings,
            source_metadata=data.get('source_metadata', []), search_cohorts=data.get('search_cohorts', []),
            editorial_sources=editorial_sources,
            measurement_bindings=data['measurement_bindings'], api_binding_sha256=data['api_binding_sha256'], api=data['api'],
            clients={key: value for key, value in data['client_events'].items() if key in allowed}))
        with (stage / 'performance.csv').open('w', newline='', encoding='utf-8') as stream:
            writer = csv.writer(stream)
            writer.writerow(['kind', 'case_id', 'label', 'source_sha256', 'gpu_count', 'raw_sha256', 'summary_sha256', 'raw_directory'])
            writer.writerows([e['kind'], e['case_id'], e['label'], e['source_sha256'], e['summary']['gpu_count'], e['raw_sha256'], e['summary_sha256'], e['directory']] for e in events)
        suffixes = ['md', 'html']
        renderer = config.get('pdf_renderer')
        if renderer:
            values = dict(html=str(stage / 'report.html'), pdf=str(stage / 'report.pdf'), work_dir=str(stage / 'pdf-work'),
                          ipc_dir=str(within(root, config.get('tmp_dir', '_process_tmp'))), tool_dir=str(Path(__file__).resolve().parent))
            argv = [token.format(**values) for token in renderer['command']]
            if not argv or any(not isinstance(token, str) or '\x00' in token for token in argv):
                raise ValueError('PDF renderer必须是argv数组')
            with (stage / 'renderer.log').open('wb') as log:
                completed = subprocess.run(argv, env={**os.environ, 'TMPDIR': str(within(root, config.get('tmp_dir', '_process_tmp'))), 'PYTHONDONTWRITEBYTECODE': '1'}, stdout=log, stderr=subprocess.STDOUT, timeout=renderer.get('timeout_seconds', 300))
            if completed.returncode or not (stage / 'report.pdf').is_file() or not (stage / 'report.pdf').read_bytes().startswith(b'%PDF-'):
                raise RuntimeError('PDF生成失败，旧交付文件保留，错误见_process中的renderer.log')
            suffixes.append('pdf')
        for suffix in suffixes:
            target = destination / (stem + '.' + suffix)
            temporary = stage / ('publish.' + suffix)
            if suffix in ['md', 'html']:
                final_markdown, final_document = doc.render(stage.relative_to(destination).as_posix() + '/figures/')
                temporary.write_text(final_markdown if suffix == 'md' else final_document, encoding='utf-8')
            else:
                shutil.copyfile(stage / ('report.' + suffix), temporary)
            temporary.replace(target)
        receipt = dict(workflow=report['workflow'], stem=stem, events=len(events), accepted=visible['accepted'],
            editorial_sha256={section: note['sha256'] for section, note in editorial_sources.items()},
            files={suffix: sha(destination / (stem + '.' + suffix)) for suffix in suffixes}, generation=str(stage.relative_to(root)), trigger_events=triggers)
        save(process / (report['workflow'] + '_latest.json'), receipt)
        results.append(receipt)
    return results


def run_locked(config, watch=False, poll_seconds=1):
    root = Path(config['task_root']).resolve()
    if not root.is_dir() or not config.get('reports') or len({r['workflow'] for r in config['reports']}) != len(config['reports']) or len({r['stem'] for r in config['reports']}) != len(config['reports']):
        raise ValueError('每个Workflow仅有一份独立报告，必须提供有效任务根')
    for report in config['reports']:
        if report['workflow'] not in ['day0', 'best']:
            raise ValueError('未知Workflow')
    within(root, config.get('tmp_dir', '_process_tmp')).mkdir(parents=True, exist_ok=True)
    registry_name = 'portable_registry_' + '_'.join(sorted(report['workflow'] for report in config['reports'])) + '.json'
    registry_path = within(root, config.get('output_dir', 'report_by_zh')) / '_process' / registry_name
    seen, metadata, first = set(), [], True
    latest = {}
    while True:
        data = [collect(root, report) for report in config['reports']]
        keys = [key for item in data for key in [*item['events'], *item['client_events']]]
        current = [hashlib.sha256(json.dumps({k: v for k, v in item.items() if k not in ['events', 'client_events']}, sort_keys=True).encode()).hexdigest() for item in data]
        new = [key for key in keys if key not in seen]
        batches = [new] if first else [[key] for key in new]
        if not batches and current != metadata:
            batches = [[]]
        for batch in batches:
            seen.update(batch)
            indices = list(range(len(data))) if first else [i for i, item in enumerate(data) if any(key in item['events'] or key in item['client_events'] for key in batch)]
            if not batch:
                indices = [i for i in range(len(data)) if not metadata or current[i] != metadata[i]]
            results = generate({**config, 'reports': [config['reports'][i] for i in indices]}, [data[i] for i in indices], seen, batch if batch else ['metadata'])
            latest.update({row['workflow']: row for row in results})
            save(registry_path, dict(seen=sorted(seen), metadata_sha256=current, reports=list(latest.values()), status='WATCHING' if watch else 'SNAPSHOT_GENERATED'))
            print(json.dumps(dict(trigger_event_count=len(batch), reports=[dict(workflow=r['workflow'], events=r['events'], accepted=r['accepted']) for r in results]), ensure_ascii=False), flush=True)
        first, metadata = False, current
        if not watch:
            return
        time.sleep(poll_seconds)


def run(config, watch=False, poll_seconds=1):
    root = Path(config['task_root']).resolve()
    reports = config.get('reports', [])
    stages = [report['workflow'] for report in reports]
    if not root.is_dir() or not stages or len(set(stages)) != len(stages) or any(stage not in ['day0', 'best'] for stage in stages):
        raise ValueError('每个Workflow仅有一份独立报告，必须提供有效任务根')
    destination = within(root, config.get('output_dir', 'report_by_zh'))
    process = within(root, destination / '_process')
    if process.parent != destination:
        raise ValueError('过程目录必须是报告目录的直接子目录')
    process.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        for stage in sorted(stages):
            lock = stack.enter_context((process / (stage + '_portable.lock')).open('a+'))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError('该Workflow报告已有实际写入进程，不重复启动') from exc
            lock.seek(0)
            lock.truncate()
            lock.write(json.dumps(dict(pid=os.getpid(), workflow=stage, started_at=time.time())) + '\n')
            lock.flush()
        return run_locked(config, watch, poll_seconds)


CSS = '''figure{margin:18px 0;break-inside:avoid}figure img{display:block;width:100%;height:auto}figcaption{font-size:12px;line-height:1.6;color:#4e5863}@page{size:A4;margin:16mm 14mm 17mm}*{box-sizing:border-box}body{margin:0;overflow-wrap:anywhere;color:#24212a;background:white;font:15px/1.7 "Noto Sans CJK SC","Microsoft YaHei",sans-serif}main{margin-left:280px;max-width:1080px;padding:32px 28px 80px}h1{color:#af2e3d;font-size:30px;line-height:1.35}h2{color:#af2e3d;font-size:25px;margin-top:38px}h3{color:#2c5468;font-size:18px;margin-top:28px}[data-report-heading]{scroll-margin-top:62px}p{margin:12px 0}a{color:#af2e3d}#sidebar{position:fixed;left:0;top:0;bottom:0;width:252px;overflow:auto;border-right:1px solid #ddd;padding:22px 15px;background:white}#sidebar a{display:block;text-decoration:none;color:#493b42;font-size:12px;line-height:1.5;padding:5px 8px}#sidebar a.active{color:#af2e3d;border-left:3px solid #af2e3d;font-weight:700}.depth-2{padding-left:22px!important}#toc a{display:block;text-decoration:none;border-bottom:1px dotted #ccc;padding:4px 10px}table{width:100%;border-collapse:collapse;font-size:12px;line-height:1.55;margin:16px 0 8px}th,td{border:1px solid #cfc5ca;padding:7px 6px;text-align:left;vertical-align:top;overflow-wrap:anywhere}th{color:#522432;background:white}.table-scroll{max-width:100%;overflow-x:auto}#menu{display:none}.print-chunks{display:none}@media(max-width:850px){main{margin:0;padding:55px 16px}#sidebar{display:none;z-index:10;width:270px;padding-top:60px}body.open #sidebar{display:block}#menu{display:block;position:fixed;top:12px;left:12px;z-index:11;background:white;color:#af2e3d;border:1px solid #af2e3d;padding:7px 12px}}@media print{body{font-size:10.5pt;line-height:1.65}main{margin:0;max-width:none;padding:0}main>h1{margin-top:28mm;font-size:26pt}#sidebar,#menu{display:none!important}#toc{break-before:page;break-after:page}#toc a{font-size:10pt;line-height:1.4}h2{font-size:19pt;break-after:avoid}h3{font-size:12pt;break-after:avoid}table{font-size:7.5pt}td,th{padding:5px}tr{break-inside:avoid}thead{display:table-header-group}.table-scroll{overflow:visible}table.print-source{display:none!important}.print-chunks{display:block}.print-chunks table{break-inside:avoid}}'''
SCRIPT = '''const button=document.getElementById('menu');button.onclick=()=>{const open=document.body.classList.toggle('open');button.setAttribute('aria-expanded',String(open));};const headings=[...document.querySelectorAll('[data-report-heading]')];function active(){let current=headings[0];for(const heading of headings)if(heading.getBoundingClientRect().top<=(parseFloat(getComputedStyle(heading).scrollMarginTop)||64)+4)current=heading;if(innerHeight+scrollY>=document.documentElement.scrollHeight-2){const chosen=headings.find(h=>'#'+h.id===location.hash);current=chosen&&chosen.getBoundingClientRect().top>=0&&chosen.getBoundingClientRect().top<innerHeight?chosen:headings[headings.length-1];}document.querySelectorAll('#sidebar a').forEach(a=>a.classList.toggle('active',a.hash==='#'+current?.id));}for(const event of ['scroll','resize','hashchange'])addEventListener(event,active);document.querySelectorAll('#sidebar a').forEach(a=>a.addEventListener('click',()=>{document.body.classList.remove('open');button.setAttribute('aria-expanded','false');}));active();function preparePrintTables(){const proofs=[];for(const table of document.querySelectorAll('table:not(.print-chunk)')){const rows=[...table.tBodies].flatMap(body=>[...body.rows]);if(rows.length<=25||table.classList.contains('print-source'))continue;const holder=document.createElement('div');holder.className='print-chunks';const before=rows.map(row=>[...row.cells].map(cell=>cell.textContent));for(let start=0;start<rows.length;start+=25){const piece=table.cloneNode(false);piece.classList.add('print-chunk');piece.append(table.tHead.cloneNode(true));const body=document.createElement('tbody');for(const row of rows.slice(start,start+25))body.append(row.cloneNode(true));piece.append(body);holder.append(piece);}const after=[...holder.querySelectorAll('tbody tr')].map(row=>[...row.cells].map(cell=>cell.textContent));if(JSON.stringify(before)!==JSON.stringify(after))throw Error('打印分段改变了数据');table.classList.add('print-source');table.after(holder);proofs.push({rows:rows.length,chunks:holder.children.length,cells_identical:true});}return proofs;}addEventListener('beforeprint',preparePrintTables);addEventListener('afterprint',()=>{document.querySelectorAll('.print-chunks').forEach(node=>node.remove());document.querySelectorAll('.print-source').forEach(node=>node.classList.remove('print-source'));});'''


CSS += '@media screen and (max-width:850px){[data-report-heading]{scroll-margin-top:112px!important}.table-scroll table{min-width:800px}}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--watch', action='store_true')
    parser.add_argument('--poll-seconds', type=float, default=1)
    args = parser.parse_args()
    if not math.isfinite(args.poll_seconds) or args.poll_seconds < .1:
        raise ValueError('轮询间隔须至少0.1秒')
    run(read(args.config), args.watch, args.poll_seconds)


if __name__ == '__main__':
    main()
