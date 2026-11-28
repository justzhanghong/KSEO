"""Recompute an AgentX point from original wire/SSE, clocks and external evidence."""
from pathlib import Path
import argparse
import base64
from collections import Counter, defaultdict
import gzip
import hashlib
import json
import math
import random
import re
import sys


def read(path):
    return json.loads(Path(path).read_text())


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def checked(asset):
    path = Path(asset['path']).resolve()
    if sha(path) != asset['sha256']:
        raise ValueError('Frozen asset changed: ' + str(path))
    return path


def audit_policy(config):
    """Bind auditor code and monitoring thresholds before the first model POST."""
    assets = config['assets']
    policy = read(checked(assets['audit_policy']))
    assert policy['schema'] == 'agentx_audit_policy_v2'
    assert policy['phase'] == 'best_final_curve' and policy['duration_seconds'] == 1200
    assert policy['minimum_concurrency'] == policy['concurrency_grid'] == 4
    assert policy['slo'] == dict(p90_ttft_seconds=10,p90_tpot_ms=50)
    assert policy.get('normal_overload_policy', 'stop_on_any_error_v1') in ('stop_on_any_error_v1', 'kseo_admission_429_v1')
    assert all(number(policy[name]) and policy[name] > 0 for name in ('max_resource_gap_seconds','max_wall_clock_offset_change_seconds'))
    from .serving_host_clock import policy as clock_policy
    host = clock_policy(policy['host_clock'])
    platform = read(checked(assets['service_platform_config']))
    assert platform['backend']['health_url'] == host['health_url'], 'Clock route must belong to the selected backend'
    assert policy['auditor_sha256'] == assets['auditor_source']['sha256'] == sha(Path(__file__))
    checked(assets['auditor_source'])
    manifest = read(checked(assets['evaluator_source_manifest']))
    root = Path(manifest['root']).resolve()
    required = {'src/kseo/'+name+'.py' for name in ('__init__','util','serving_measure','serving_cache_evaluator','serving_acceptance','serving_agentx_auditor','serving_host_clock')}
    assert required <= manifest['files'].keys()
    assert hashlib.sha256(json.dumps(manifest['files'],sort_keys=True,separators=(',',':')).encode()).hexdigest() == manifest['source_sha256']
    for name, expected in manifest['files'].items():
        assert sha(inside(root,name)) == expected
    assert (Path(__file__).resolve()).is_relative_to(root)
    assert str(Path(__file__).resolve().relative_to(root)) in manifest['files']
    return policy, manifest


def inside(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Evidence escapes point directory')
    return path


def rows(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def quantile(values, p=.9):
    if not values:
        return None
    data = sorted(values)
    position = (len(data) - 1) * p
    lo, hi = math.floor(position), math.ceil(position)
    return data[lo] + (data[hi] - data[lo]) * (position - lo)


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def generated(value):
    for choice in value.get('choices', []):
        if choice.get('text'):
            return True
        delta = choice.get('delta') or {}
        if any(delta.get(key) for key in ('content', 'reasoning', 'reasoning_content', 'tool_calls')):
            return True
    return False


def inspect_stream(path, meta):
    """Classify actual responses without consuming the collector success flag."""
    times, usage, finish = [], None, None
    done = False
    issues = []
    previous = meta['start_monotonic']
    with gzip.open(path, 'rt') as stream:
        for raw in stream:
            item = json.loads(raw)
            instant = item['monotonic']
            assert number(instant) and previous <= instant <= meta['end_monotonic']
            previous = instant
            line = base64.b64decode(item['line_base64'], validate=True)
            if not line.startswith(b'data:'):
                continue
            data = line[5:].strip()
            if not data:
                continue
            if done:
                issues.append('data_after_done')
            if data == b'[DONE]':
                done = True
                continue
            try:
                value = json.loads(data)
            except ValueError:
                issues.append('invalid_sse_json')
                continue
            if not isinstance(value, dict):
                issues.append('non_object_sse')
                continue
            if value.get('error'):
                issues.append('server_stream_error')
            if value.get('usage'):
                usage = value['usage']
            for choice in value.get('choices', []):
                finish = choice.get('finish_reason') or finish
            if generated(value):
                times.append(instant)
    if not done or not times or not finish:
        issues.append('incomplete_generated_stream')
    details = (usage or {}).get('prompt_tokens_details') or {}
    cached = details.get('cached_tokens', (usage or {}).get('prompt_cache_hit_tokens'))
    expected = [meta['expected_input_tokens'], meta['original_output_budget']]
    actual = [(usage or {}).get('prompt_tokens'), (usage or {}).get('completion_tokens')]
    if actual != expected or any(type(x) is not int for x in actual):
        issues.append('native_usage_differs_from_source')
    if type(cached) is not int or not 0 <= cached <= expected[0]:
        issues.append('invalid_native_cache_usage')
    return dict(issues=issues, first=times[0] if times else None,
                last=times[-1] if times else None, events=len(times), done=done,
                usage=usage, finish_reason=finish, cached=cached)


class Source:
    """Independent descriptor and block reconstruction, not the collector Workload."""
    def __init__(self, config):
        assets = config['assets']
        for asset in assets.values():
            checked(asset)
        self.root = checked(assets['source_manifest']).parent
        self.manifest = read(assets['source_manifest']['path'])
        self.sources = {entry['ordinal']: entry for entry in self.manifest['traces']}
        self.recipe = read(assets['target_recipe']['path'])
        self.pool = read(assets['token_pool']['path'])
        assert self.recipe['token_pool_sha256'] == assets['token_pool']['sha256']
        self.graph_root = checked(assets['graph_manifest']).parent
        manifest = read(assets['graph_manifest']['path'])
        proof = read(assets['graph_audit']['path'])
        assert proof['kind'] == 'independent_cpu_recorded_agent_dag_validation'
        assert proof['role'] == 'evaluator' and proof['passed'] and all(proof['checks'].values())
        assert proof['dataset_manifest_sha256'] == assets['graph_manifest']['sha256']
        assert proof['source_manifest_sha256'] == assets['source_manifest']['sha256']
        assert sha(self.graph_root / 'policy.json') == manifest['policy_sha256'] == proof['policy_sha256']
        if 'dataset_policy' in assets:
            assert checked(assets['dataset_policy']) == (self.graph_root/'policy.json').resolve()
            assert assets['dataset_policy']['sha256'] == manifest['policy_sha256']
        assert manifest['source_manifest_sha256'] == assets['source_manifest']['sha256']
        assert manifest['target_recipe_sha256'] == assets['target_recipe']['sha256']
        self.graphs, self.order, self.loaded = {}, [], {}
        for entry in manifest['traces']:
            path = inside(self.graph_root, entry['file'])
            assert sha(path) == entry['sha256']
            if entry['eligible']:
                graph = json.loads(gzip.decompress(path.read_bytes()))
                self.graphs[entry['ordinal']] = graph
                self.order.append(entry['ordinal'])
        assert len(self.order) == proof['counts']['selected_traces']
        random.Random(config['seed']).shuffle(self.order)

    def descriptor(self, ordinal, address):
        if ordinal not in self.loaded:
            entry = self.sources[ordinal]
            path = inside(self.root, entry['file'])
            assert sha(path) == entry['sha256']
            self.loaded[ordinal] = json.loads(gzip.decompress(path.read_bytes()))
        row = self.loaded[ordinal]['requests'][address[0]]
        return row['requests'][address[1]] if len(address) == 2 else row

    def check_payload(self, payload, meta, model):
        row = self.descriptor(meta['trace_ordinal'], meta['source_path'])
        assert row['in'] == meta['expected_input_tokens']
        assert row['out'] == meta['original_output_budget'] > 0
        assert row['in'] + row['out'] <= self.recipe['native_context_tokens']
        assert payload == dict(model=model, prompt=payload['prompt'], max_tokens=row['out'],
                               stream=True, stream_options=dict(include_usage=True),
                               ignore_eos=True, temperature=0, seed=0)
        assert len(payload['prompt']) == row['in'] and all(type(x) is int for x in payload['prompt'])
        alphabet, tokens = self.pool['alphabet'], self.pool['token_ids']
        for index, key in enumerate(row['hash_ids']):
            block_key = meta['trace_ordinal'].to_bytes(2, 'big') + key.to_bytes(8, 'big')
            digest = hashlib.sha256(b'kseo-agentx-qwen-block-v1\x00' + block_key).digest()
            offset = int.from_bytes(digest[16:24], 'big') % len(tokens)
            block = [alphabet[x] for x in digest[:16] + block_key]
            block += [tokens[(offset + n) % len(tokens)] for n in range(38)]
            assert payload['prompt'][index*64:(index+1)*64] == block


def audit_requests(root, config, window, source):
    index = read(root / 'capture_index.json')
    all_metas, actual_rows, ids, handles = [], [], set(), set()
    expected_paths = set()
    for reference in index:
        directory = inside(root, reference['path'])
        expected_paths.add(directory.name)
        meta = read(directory / 'meta.json')
        assert sha(directory / 'meta.json') == reference['meta_sha256']
        assert meta['id'] == reference['record_id'] and meta['posted'] == reference['posted']
        assert meta['id'] not in ids and meta['handle'] not in handles
        ids.add(meta['id']); handles.add(meta['handle'])
        wire = gzip.decompress((directory / 'request.json.gz').read_bytes())
        assert sha(directory / 'request.json.gz') == meta['request_file_sha256']
        assert hashlib.sha256(wire).hexdigest() == meta['request_wire_sha256']
        source.check_payload(json.loads(wire), meta, config['model'])
        all_metas.append(meta)
        if not meta['posted']:
            assert meta['status'] == 'not_sent_window' and meta['end_monotonic'] >= window['deadline_monotonic']
            continue
        start, end = meta['start_monotonic'], meta['end_monotonic']
        assert all(number(x) for x in (start, end)) and window['origin_monotonic'] <= start < window['deadline_monotonic'] and end >= start
        assert meta['kind'] == config['mode'] and meta['wall_start'] >= read(config['cold_start_evidence']['path'])['ready_wall_time']
        dispatch = meta['dispatch_monotonic']
        assert number(dispatch) and start <= dispatch < window['deadline_monotonic'] and dispatch <= end
        status = meta['status']
        if meta['http_status'] == 200:
            assert sha(directory / 'response_lines.jsonl.gz') == meta['response_lines_sha256']
            derived = inspect_stream(directory / 'response_lines.jsonl.gz', meta)
            mime = next((v for k, v in meta['response_headers'].items() if k.lower() == 'content-type'), '')
            valid = not derived['issues'] and mime.split(';', 1)[0].strip() == 'text/event-stream'
            if valid:
                assert status == 'success' and meta['exception'] is None
                assert derived['first'] == meta['first_output_monotonic'] and derived['last'] == meta['last_output_monotonic']
                assert derived['usage'] == meta['usage'] and derived['finish_reason'] == meta['finish_reason']
                assert meta['input_tokens'] == derived['usage']['prompt_tokens']
                assert meta['output_tokens'] == derived['usage']['completion_tokens']
                assert meta['cache_read_tokens'] == derived['cached']
            else:
                assert status in ('transport_or_protocol_error', 'timeout')
        elif type(meta['http_status']) is int:
            body = gzip.decompress((directory / 'error_body.bin.gz').read_bytes())
            assert hashlib.sha256(body).hexdigest() == meta['error_body_sha256']
            assert status == 'http_' + str(meta['http_status']) and meta['http_status'] != 200
        else:
            assert status in ('transport_or_protocol_error', 'timeout') and meta['exception']
        keys = ['id','status','http_status','start_monotonic','first_output_monotonic','end_monotonic','input_tokens','output_tokens','cache_read_tokens','instance_id','node_id','trace_ordinal','source_path','request_wire_sha256','original_output_budget']
        actual_rows.append({**{key: meta.get(key) for key in keys}, 'raw': reference})
    assert {p.name for p in (root / 'raw').iterdir()} == expected_paths
    recorded = rows(root / 'requests.jsonl')
    assert recorded == actual_rows
    return recorded, all_metas


def audit_schedule(root, config, window, source, metas):
    events = rows(root / 'events.jsonl')
    starts, terminals, aborts = {}, {}, set()
    for event in events:
        instance = event['instance_id']
        if event['kind'] == 'tree_start':
            assert instance not in starts
            ordinal = int(instance.removeprefix('tree-'))
            assert ordinal == len(starts) and event['trace_ordinal'] == source.order[ordinal % len(source.order)]
            assert window['origin_monotonic'] <= event['monotonic'] < window['deadline_monotonic']
            starts[instance] = event
        elif event['kind'] == 'node_terminal':
            key = (instance, event['node_id']);assert key not in terminals
            terminals[key] = event
        elif event['kind'] == 'dispatch_aborted_before_post':
            key = (instance, event['node_id']);assert key not in aborts;aborts.add(key)
        else:
            raise ValueError('Unknown scheduler event')
    assert len(starts) >= config['concurrency']
    captured = {(m['instance_id'], m['node_id']): m for m in metas}
    assert len(captured) == len(metas)
    assert all(instance in starts and any(n['id']==node and n['kind']=='request' for n in source.graphs[starts[instance]['trace_ordinal']]['nodes']) for instance,node in captured)
    boundaries = []
    for instance, start in starts.items():
        graph = source.graphs[start['trace_ordinal']]
        nodes = {n['id']: n for n in graph['nodes']}
        incoming = defaultdict(list)
        for edge in graph['edges']:
            incoming[edge['child']].append((edge['parent'], edge['lag_seconds']))
        for node in nodes:
            key = instance, node
            terminal = terminals.get(key)
            meta = captured.get(key)
            if terminal:
                assert terminal['node_kind'] == nodes[node]['kind']
                if node == 'root:start':
                    earliest = start['monotonic']
                else:
                    assert all((instance, parent) in terminals for parent, _ in incoming[node])
                    earliest = max(terminals[(instance, parent)]['monotonic'] + lag for parent, lag in incoming[node])
                assert terminal['monotonic'] + 1e-7 >= earliest
                if nodes[node]['kind'] == 'request':
                    assert meta and meta['posted'] and terminal['status'] == meta['status']
                    assert terminal['monotonic'] == meta['end_monotonic']
                    assert meta['submitted_monotonic'] + 1e-7 >= earliest
            if meta:
                assert meta['trace_ordinal'] == start['trace_ordinal'] and meta['source_path'] == nodes[node]['source_path']
                assert meta['expected_input_tokens'] == nodes[node]['input_tokens'] and meta['original_output_budget'] == nodes[node]['original_output_budget']
                assert all((instance, parent) in terminals for parent, _ in incoming[node])
                earliest = max(terminals[(instance, parent)]['monotonic'] + lag for parent, lag in incoming[node])
                assert meta['ready_monotonic'] == earliest
                assert meta['submitted_monotonic'] >= earliest - 1e-7
                assert bool(terminal) == meta['posted'] and ((key in aborts) == (not meta['posted']))
        done = terminals.get((instance, 'root:done'))
        boundaries.append((start['monotonic'], 1))
        if done:
            boundaries.append((done['monotonic'], -1))
    assert all(instance in starts for instance, _ in terminals)
    active = peak = 0
    for instant, delta in sorted(boundaries, key=lambda x: (x[0], x[1])):
        active += delta;peak = max(peak, active)
        assert 0 <= active <= config['concurrency']
    state = read(root / 'scheduler_state.json')
    assert state['window_closed'] and state['inflight_requests'] == 0 and state['client_saturation_events'] == 0
    assert state['launched_trees'] == len(starts) and state['completed_trees'] == sum(node == 'root:done' for _, node in terminals)
    assert state['submitted_requests'] == len(metas)
    return dict(launched_trees=len(starts), completed_trees=state['completed_trees'], peak_active_trees=peak,
                captured_requests=len(metas), client_saturation_events=0, causal_edges_checked=True)


def statistics(records, window, config):
    successful = [r for r in records if r['status'] == 'success']
    completed = [r for r in successful if r['end_monotonic'] <= window['deadline_monotonic']]
    failures = dict(Counter(r['status'] for r in records if r['status'] != 'success'))
    ttfts = [r['first_output_monotonic'] - r['start_monotonic'] for r in successful]
    tpots = [1000 * (r['end_monotonic'] - r['first_output_monotonic']) / (r['output_tokens'] - 1) for r in successful if r['output_tokens'] >= 2]
    ratio = quantile([(r['end_monotonic'] - r['start_monotonic']) / r['output_tokens'] for r in successful])
    ttft, tpot = quantile(ttfts), quantile(tpots)
    inputs = sum(r['input_tokens'] for r in completed)
    outputs = sum(r['output_tokens'] for r in completed)
    total_inputs = sum(r['input_tokens'] for r in successful)
    return dict(concurrency=config['concurrency'], gpu_count=config['gpu_count'], window_seconds=config['duration_seconds'],
                posted_requests=len(records), valid_requests=len(successful), window_completed_requests=len(completed),
                late_completed_requests=len(successful)-len(completed), failures=failures,
                p90_ttft_seconds=ttft, p90_tpot_ms=tpot,
                mean_ttft_seconds=math.fsum(ttfts)/len(ttfts) if ttfts else None,
                mean_tpot_ms=math.fsum(tpots)/len(tpots) if tpots else None,
                p90_full_request_seconds_per_output_token=ratio,
                p90_interactivity_tokens_s_user=1/ratio if ratio and ratio > 0 else None,
                latency_slo_pass=ttft is not None and tpot is not None and ttft <= 10 and tpot <= 50,
                total_tpgs=(inputs+outputs)/(config['gpu_count']*config['duration_seconds']),
                output_tpgs=outputs/(config['gpu_count']*config['duration_seconds']),
                output_tokens_per_second=outputs/config['duration_seconds'],
                cache_hit_ratio=sum(r['cache_read_tokens'] for r in successful)/total_inputs if total_inputs else None,
                success_rate=len(successful)/len(records) if records else None,
                tpot_samples=len(tpots), output_lt2_excluded=len(successful)-len(tpots))


def overload_counts(root, config, records):
    """Derive normal admission rejection from original HTTP, never row labels.

    The opt-in policy is a pre-point hashed asset. Generic429, duplicate IDs,
    malformed errors,5xx and transport failures remain technical failures.
    """
    asset = config.get('assets', {}).get('audit_policy')
    policy = read(checked(asset)).get('normal_overload_policy', 'stop_on_any_error_v1') if asset else 'stop_on_any_error_v1'
    assert policy in ('stop_on_any_error_v1', 'kseo_admission_429_v1')
    normal = Counter()
    if policy == 'kseo_admission_429_v1':
        for row in records:
            if row['status'] != 'http_429':
                continue
            directory = inside(root, row['raw']['path'])
            meta_path = directory / 'meta.json'
            assert sha(meta_path) == row['raw']['meta_sha256']
            meta = read(meta_path)
            body = gzip.decompress((directory / 'error_body.bin.gz').read_bytes())
            assert hashlib.sha256(body).hexdigest() == meta['error_body_sha256']
            mime = next((v for k, v in meta['response_headers'].items() if k.lower() == 'content-type'), '')
            try:
                value = json.loads(body)
            except (ValueError, UnicodeError):
                continue
            if (mime.split(';', 1)[0].strip().lower() == 'application/json'
                    and isinstance(value, dict) and set(value) == {'type', 'error', 'request_id'}
                    and value['type'] == 'error' and value['request_id'] == meta['id']
                    and value['error'] == dict(type='rate_limit_error', message='admission capacity exceeded')):
                normal['http_429'] += 1
    failures = Counter(row['status'] for row in records if row['status'] != 'success')
    technical = failures-normal
    return dict(failure_policy=policy, normal_overload_rejections=dict(normal), technical_failures=dict(technical))


def audit_core(root, config, source=None):
    root = Path(root).resolve()
    assert read(root / 'task.json') == config
    window = read(root / 'window.json')
    assert number(window['origin_monotonic']) and math.isclose(window['deadline_monotonic']-window['origin_monotonic'],config['duration_seconds'],abs_tol=1e-7,rel_tol=0)
    source = source or Source(config)
    records, metas = audit_requests(root, config, window, source)
    scheduling = audit_schedule(root, config, window, source, metas)
    result = read(root / 'result.json')
    assert result['status'] == 'COLLECTED' and result['measurement_verified'] is False
    assert result['case_id'] == config['case_id'] and result['identity'] == config.get('identity')
    assert result['cache_epoch'] == config.get('cache_epoch') and result['window_seconds'] == config['duration_seconds']
    assert result['requests'] == len(records) and result['retries'] == 0 and result['local_error'] is None
    assert result['request_rows_sha256'] == sha(root/'requests.jsonl') and result['events_sha256'] == sha(root/'events.jsonl')
    assert result['observed_window_close_monotonic'] >= window['deadline_monotonic']
    assert result['drained_monotonic'] >= max([window['deadline_monotonic']]+[m['end_monotonic'] for m in metas])
    numerical = statistics(records, window, config)
    numerical.update(overload_counts(root, config, records))
    return dict(kind=config['mode'], role='evaluator', raw_evidence_valid=True,
                statistics=numerical, scheduling=scheduling,
                measurement_verified=False, physical_evidence_pending=True)


def metric_totals(path):
    values = defaultdict(list)
    for line in Path(path).read_text().splitlines():
        if not line or line.startswith('#'):
            continue
        fields = line.split()
        if len(fields) >= 2:
            name = fields[0].split('{', 1)[0]
            if name in ('vllm:num_requests_running', 'vllm:num_requests_waiting',
                        'vllm:prompt_tokens_total', 'vllm:generation_tokens_total',
                        'vllm:time_to_first_token_seconds_count'):
                value = float(fields[1]);assert math.isfinite(value) and value >= 0
                values[name].append(value)
    assert len(values) == 5
    return {name: math.fsum(data) for name, data in values.items()}


def inspect_process_probe(probe, initial, gpu_uuids):
    assert probe['kind'] == 'measured' and probe['pid'] == initial['pid'] and str(probe['start_ticks']) == str(initial['start_ticks'])
    assert probe['gpu_uuids'] == gpu_uuids
    assert probe['critical_processes'] and all(row['state'] not in ('Z','X') for row in probe['critical_processes'])
    owned = {row['pid']: row for row in probe['owned_processes']}
    assert len(owned) == len(probe['owned_processes']) and initial['pid'] in owned
    assert hashlib.sha256(json.dumps(owned[initial['pid']]['argv']).encode()).hexdigest() == initial['argv_sha256']
    for row in owned.values():
        stat = row['raw_stat'];fields = stat.rsplit(')',1)[1].split()
        assert int(stat.split(' ',1)[0]) == row['pid'] and fields[19] == str(row['start_ticks'])
        assert fields[0] == row['state'] and int(fields[1]) == row['parent_pid']
        digest = hashlib.sha256(json.dumps(row['argv'],ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        assert digest == row['argv_sha256']
        ancestry = set();current = row['pid']
        while current != initial['pid']:
            assert current in owned and current not in ancestry
            ancestry.add(current);current = owned[current]['parent_pid']
    gpu_pids = {int(line.split(',')[1].strip()) for line in probe['compute_apps_raw'].splitlines() if line.strip() and line.split(',')[0].strip() in probe['gpu_uuids']}
    assert gpu_pids and gpu_pids <= owned.keys()
    critical = {pid for pid,row in owned.items() if 'vllm' in (row['comm']+' '+json.dumps(row['argv'])).lower() or pid in gpu_pids} | {initial['pid']}
    assert {row['pid'] for row in probe['critical_processes']} == critical
    assert all(row == owned[row['pid']] for row in probe['critical_processes'])
    return {(row['pid'],str(row['start_ticks']),row['argv_sha256']) for row in probe['critical_processes']}


def physical_clock_evidence(config, contract, samples, metas, window, result, probes, cold):
    """Compare remote sampling with client windows using pre-T0 owned clocks."""
    from .serving_host_clock import paired
    assert contract['service_platform_config'] == config['assets']['service_platform_config']
    platform = read(checked(contract['service_platform_config']))
    host = contract['host_clock_policy']
    assert platform['backend']['health_url'] == host['health_url']
    point_root = checked(contract['point_config']).parent
    for side, item in contract['host_clock_observations'].items():
        assert side in ('before','after') and checked(item) == point_root/('host-clock-'+side+'.json')
    assert set(contract['host_clock_observations']) == {'before','after'}
    clocks = paired(contract['host_clock_observations']['before'],contract['host_clock_observations']['after'],
                    host,max_local_clock_change_seconds=contract['max_wall_clock_offset_change_seconds'])
    offsets = [m['wall_start']-m['start_monotonic'] for m in metas]
    origin_wall = window['origin_monotonic']+min(offsets)
    end_wall = max(max(m['wall_end'] for m in metas),result['drained_monotonic']+max(offsets))
    ready = read(config['observer_ready']['path'])
    assert ready['wall_time']-clocks['lower'] <= origin_wall
    assert samples[0]['wall_time']-clocks['lower'] <= origin_wall
    assert samples[-1]['wall_time']-clocks['upper'] >= end_wall
    remote_offsets = [s['wall_time']-s['monotonic'] for s in samples]
    assert all(number(s['monotonic']) for s in samples)
    assert max(remote_offsets)-min(remote_offsets) <= host['max_offset_change_seconds']
    for side in ('before','after'):
        path = checked(contract['backend_probe_capture'][side])
        assert path == point_root/('backend-probe-'+side+'.json')
        receipt = read(path)
        assert receipt['schema'] == 'agentx_backend_probe_capture_v1' and receipt['side'] == side
        assert receipt['case_id'] == config['case_id'] and receipt['parent_process'] == config['parent_process']
        assert receipt['model_command'] == cold['model_command'] and receipt['probe'] == contract['backend_process_probe'][side]
        terminal = receipt['worker_terminal']
        assert terminal['exit_code'] == terminal['root_exit_code'] == 0 and terminal['owned_group_released'] is True
        assert all(number(receipt[n]) for n in ('started_wall','finished_wall','started_monotonic','finished_monotonic'))
        assert receipt['finished_wall'] >= receipt['started_wall'] and receipt['finished_monotonic'] >= receipt['started_monotonic']
        low, high = clocks[side]
        observed = probes[side]['observed_wall_time']
        assert observed-high <= receipt['finished_wall'] and observed-low >= receipt['started_wall']
        local_offsets = [receipt['started_wall']-receipt['started_monotonic'],receipt['finished_wall']-receipt['finished_monotonic']]
        capture = read(checked(contract['host_clock_observations'][side]))
        local_offsets += [capture['controller_start_wall']-capture['controller_start_monotonic'],capture['controller_end_wall']-capture['controller_end_monotonic']]
        assert max(offsets+local_offsets)-min(offsets+local_offsets) <= contract['max_wall_clock_offset_change_seconds']
        if side == 'before':
            assert capture['controller_start_wall'] >= cold['ready_wall_time'] and capture['controller_end_monotonic'] <= window['origin_monotonic']
            assert receipt['started_wall'] >= cold['ready_wall_time'] and receipt['finished_monotonic'] <= window['origin_monotonic']
        else:
            assert capture['controller_start_monotonic'] >= result['drained_monotonic']
            assert receipt['started_monotonic'] >= result['drained_monotonic']
    return clocks


def physical_evidence(root, config, contract, numerical):
    # These helpers are imported from the externally frozen evaluator export,
    # after the caller has verified their code hashes, never from a live candidate.
    from kseo.serving_cache_evaluator import audit_cache_start
    from kseo.serving_measure import audit_observation
    runtime = read(checked(contract['runtime']))
    for name in ('deployment_id', 'effective_config_sha256', 'gpu_uuids', 'active_gpu_count', 'image'):
        assert config['identity'][name] == runtime[name]
    assert config['identity']['source_sha256'] == contract['runtime_source_sha256']
    assert runtime['active_gpu_count'] == config['gpu_count'] == len(set(runtime['gpu_uuids']))
    assert config['identity']['endpoint'] == runtime['endpoint'] == config['endpoint']
    assert runtime['platform_config_sha256'] == config['assets']['service_platform_config']['sha256']
    policy = read(checked(contract['cache_policy']))
    cold_dir = Path(contract['cold_start_directory']).resolve()
    cold = audit_cache_start(cold_dir, case_id=config['case_id'], runtime=runtime, policy=policy)
    assert cold == read(checked(config['cold_start_evidence']))
    assert cold['epoch'] == config['cache_epoch']
    selection = read(checked(config['selection_evidence']))
    assert selection['role'] == 'evaluator' and selection['passed']
    observer_dir = Path(contract['resource_observation_directory']).resolve()
    assert checked(config['observer_ready']) == (observer_dir/'ready.json').resolve()
    observation = audit_observation(observer_dir, [x.split(':',1)[-1] for x in runtime['gpu_uuids']])
    assert observation['passed']
    samples = rows(observer_dir/'gpu.jsonl')
    clocks = [sample['wall_time'] for sample in samples]
    assert all(number(x) for x in clocks) and all(a <= b for a,b in zip(clocks,clocks[1:]))
    result, window = read(root/'result.json'), read(root/'window.json')
    posted = rows(root/'requests.jsonl')
    metas = [read(inside(root,entry['path'])/'meta.json') for entry in read(root/'capture_index.json') if entry['posted']]
    assert metas
    offsets = [meta['wall_start']-meta['start_monotonic'] for meta in metas]
    assert max(offsets)-min(offsets) <= contract['max_wall_clock_offset_change_seconds']
    origin_wall = window['origin_monotonic']+min(offsets)
    end_wall = max(max(meta['wall_end'] for meta in metas), result['drained_monotonic']+max(offsets))
    gap = max([b-a for a,b in zip(clocks,clocks[1:])],default=0)
    assert gap <= contract['max_resource_gap_seconds']
    metrics = {}
    for side in ('before','after'):
        asset = contract['native_metrics'][side]
        raw, metadata = checked(asset['raw']), read(checked(asset['metadata']))
        assert metadata['http_status'] == 200 and metadata['sha256'] == sha(raw)
        metrics[side] = metric_totals(raw)
        if side == 'before':
            assert cold['ready_wall_time'] <= metadata['wall_end'] <= origin_wall
            assert all(v == 0 for v in metrics[side].values())
        else:
            assert metadata['wall_start'] >= end_wall
            assert metrics[side]['vllm:num_requests_running'] == metrics[side]['vllm:num_requests_waiting'] == 0
    successes = [row for row in posted if row['status'] == 'success']
    targets = {'vllm:prompt_tokens_total': sum(r['input_tokens'] for r in successes),
               'vllm:generation_tokens_total': sum(r['output_tokens'] for r in successes),
               'vllm:time_to_first_token_seconds_count': len(successes)}
    deltas = {name: metrics['after'][name]-metrics['before'][name] for name in targets}
    if not numerical['failures']:
        assert deltas == targets, (deltas, targets)
    else:
        assert all(deltas[name] >= targets[name] for name in targets)
    status = read(checked(contract['backend_status_after']))
    initial = read(cold_dir/'new-status.json')
    assert status['status'] == 'RUNNING'
    for name in ('owner','host','pid','start_ticks','argv_sha256','started_at'):
        assert status[name] == initial[name]
    probes = {side: read(checked(contract['backend_process_probe'][side])) for side in ('before','after')}
    for side, probe in probes.items():
        inspect_process_probe(probe, initial, [key.split(':',1)[-1] for key in runtime['gpu_uuids']])
    host_clocks = physical_clock_evidence(config,contract,samples,metas,window,result,probes,cold)
    identities = lambda value: {(row['pid'],str(row['start_ticks']),row['argv_sha256']) for row in value['critical_processes']}
    assert identities(probes['before']) == identities(probes['after'])
    for side in ('before','after'):
        raw = checked(contract['parent_stat'][side]).read_text()
        fields = raw.rsplit(')',1)[1].split()
        assert int(raw.split(' ',1)[0]) == config['parent_process']['pid']
        assert fields[19] == str(config['parent_process']['start_ticks']) and fields[0] not in ('Z','X')
    return dict(cold_start=cold, resource_observation=observation,
                resource_max_gap_seconds=gap, native_counter_deltas=deltas,
                host_clock=host_clocks,
                same_owned_backend_process=True, same_owned_parent=True,
                all_layer_cold_start_verified=True)


def audit_point(root, contract):
    assert contract['schema'] == 'agentx_point_audit_v1'
    assert contract['auditor_sha256'] == sha(Path(__file__))
    for asset in contract['evaluator_modules']:
        checked(asset)
    config = read(checked(contract['point_config']))
    policy, evaluator_manifest = audit_policy(config)
    for name in ('max_resource_gap_seconds','max_wall_clock_offset_change_seconds'):
        assert contract[name] == policy[name], 'Post-point contract cannot relax the predeclared audit policy'
    assert contract['host_clock_policy'] == policy['host_clock'], 'Host clock bounds must be frozen before the point'
    assert config['mode'] == 'measured' and config['phase'] == 'best_final_curve'
    assert config['duration_seconds'] == 1200 and config['identity']['workflow'] == 'best'
    assert type(config['gpu_count']) is int and config['gpu_count'] > 0
    assert type(config['concurrency']) is int and config['concurrency'] >= 4 and config['concurrency'] % 4 == 0
    core = audit_core(root, config)
    core['physical'] = physical_evidence(Path(root).resolve(), config, contract, core['statistics'])
    evaluator_root = Path(evaluator_manifest['root']).resolve()
    for name, module in list(sys.modules.items()):
        if name == 'kseo' or name.startswith('kseo.'):
            path = getattr(module,'__file__',None)
            if path:
                path = Path(path).resolve();assert path.is_relative_to(evaluator_root)
                assert sha(path) == evaluator_manifest['files'][str(path.relative_to(evaluator_root))]
    core.update(passed=True, model_acceptance=False, measurement_verified=True, physical_evidence_pending=False,
                case_id=config['case_id'], identity=config['identity'], cache_epoch=config['cache_epoch'],
                auditor_sha256=sha(Path(__file__)), point_config_sha256=contract['point_config']['sha256'],
                raw_files={str(path.relative_to(root)): sha(path) for path in sorted(Path(root).rglob('*')) if path.is_file()})
    core['statistics']['measurement_verified'] = True
    core['statistics']['scope'] = 'Independently audited original HTTP/SSE, recorded Agent DAG, physical cold start and all-GPU window'
    return core


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--point',type=Path,required=True)
    p.add_argument('--contract',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    args = p.parse_args()
    assert not args.out.exists()
    contract = read(args.contract)
    result = audit_point(args.point.resolve(), contract)
    result['contract_sha256'] = sha(args.contract)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:result[k] for k in ('case_id','measurement_verified','statistics')}),flush=True)


if __name__ == '__main__':
    main()
