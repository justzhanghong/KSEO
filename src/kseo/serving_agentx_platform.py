"""Bind one AgentX scan point to an owned Platform and an external report writer.

This adapter never selects a model configuration or edits the dispatch gateway.
Only a preselected, separately validated final deployment may be supplied.
"""
from pathlib import Path
import argparse
import hashlib
import json
import os
import time
import uuid

from kseo.serving_platform import Platform
from kseo.serving_cache_evaluator import audit_cache_start
from kseo.serving_agentx_auditor import metric_totals
from kseo.serving_measure import snapshot_metrics
from kseo import serving_host_clock as host_clock


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')


def asset(path):
    path = Path(path).resolve()
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def checked(value):
    assert asset(value['path']) == value, 'Frozen adapter asset changed'
    return Path(value['path'])


def read_verified_probe(path, timeout=180):
    """Wait only for this successful worker output; never requeue work."""
    deadline = time.monotonic() + timeout
    attempts = 0
    while True:
        attempts += 1
        try:
            value = read(path)
            pointer = asset(path)
            return value, pointer, attempts
        except FileNotFoundError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Successful worker probe output did not become readable')
            time.sleep(min(.2, remaining))


def validate(binding):
    assert binding['schema'] == 'agentx_platform_binding_v1'
    assert binding['identity']['workflow'] == 'best'
    for value in binding['assets'].values():
        checked(value)
    for value in binding['point_assets'].values():
        checked(value)
    for value in binding['evaluator_modules']:
        checked(value)
    task = read(binding['assets']['service_task']['path'])
    source = read(binding['assets']['service_source_manifest']['path'])
    runtime = read(binding['assets']['runtime']['path'])
    source_root = Path(source['root']).resolve()
    for name, expected in source['files'].items():
        path = (source_root/name).resolve()
        assert path.is_relative_to(source_root) and asset(path)['sha256'] == expected
    assert source['source_sha256'] == task['inputs']['source_sha256'] == binding['identity']['source_sha256']
    for key in ('deployment_id', 'effective_config_sha256', 'gpu_uuids', 'active_gpu_count', 'image', 'endpoint'):
        assert runtime[key] == binding['identity'][key]
    assert runtime['active_gpu_count'] == len(set(runtime['gpu_uuids'])) > 0
    selection = read(binding['assets']['selection_evidence']['path'])
    assert selection['role'] == 'evaluator' and selection['passed']
    # The external selection receipt must name this exact deployment, rather
    # than a generic CPU/example flag or a different validation deployment.
    assert selection['kind'] == 'measured' and selection['identity'] == binding['identity']
    assert selection['final_configuration_stable'] is True
    assert binding['max_http_inflight'] >= 4
    assert binding['request_timeout_seconds'] > 1200
    assert binding['native_metrics_url'] == runtime['endpoint'].rsplit('/v1/',1)[0]+'/metrics'
    assert binding['point_assets']['service_platform_config'] == binding['assets']['platform_config']
    assert runtime['platform_config_sha256'] == binding['assets']['platform_config']['sha256']
    from kseo.serving_agentx_auditor import audit_policy
    policy, _ = audit_policy(dict(assets=binding['point_assets']))
    host_clock.policy(policy['host_clock'])
    return task, runtime


class BoundPoint:
    def __init__(self, binding, directory, concurrency, parent, *, platform_factory=Platform):
        self.binding = binding
        self.directory = Path(directory).resolve()
        self.case_id = 'agentx-c'+str(concurrency)
        self.concurrency = concurrency
        self.parent = parent
        self.factory = platform_factory
        self.task, self.runtime = validate(binding)
        assert type(concurrency) is int and concurrency >= 4 and concurrency % 4 == 0
        self.record = self.directory/'physical-state.json'
        self.phase = 'final-curve-'+self.case_id+'-'+self.runtime['deployment_id']

    def platform(self, name):
        stage = self.directory/name
        stage.mkdir(exist_ok=True)
        values = dict(KSEO_RUN_DIR=self.binding['service_run_directory'],
                      KSEO_STAGE_DIR=str(stage),
                      KSEO_IDENTITY_PATH=self.binding['assets']['service_identity']['path'],
                      KSEO_RESULT_PATH=str(stage/'result.json'),
                      KSEO_SERVING_CONTRACT=self.binding['assets']['service_task']['path'],
                      KSEO_OBSERVATION_PHASE=self.phase, KSEO_CACHE_POINT=self.case_id)
        os.environ.update(values)
        # Always reload the registry. cache_start replaces model_command;
        # a stale parent Platform must not stop or probe the previous command.
        platform = self.factory(read(self.binding['assets']['platform_config']['path']))
        active = [d for d in platform.state['deployments'] if not d.get('stopped')]
        base = {k:v for k,v in self.runtime.items() if k not in ('candidate_id','platform_config_sha256')}
        assert len(active) == 1 and active[0]['runtime'] == base
        return platform, active[0]

    def parent_stat(self, side):
        raw = (Path('/proc')/str(self.parent['pid'])/'stat').read_text()
        fields = raw.rsplit(')',1)[1].split()
        assert fields[19] == str(self.parent['start_ticks']) and fields[0] not in ('Z','X')
        path = self.directory/('parent-'+side+'.stat')
        assert not path.exists()
        path.write_text(raw)
        return asset(path)

    def probe(self, platform, deployment, side):
        status = read(platform.mailbox/(deployment['model_command']+'.status.json'))
        assert status['status'] == 'RUNNING'
        out = self.directory/('backend-process-'+side+'.json')
        assert not out.exists() and not (self.directory/('backend-probe-'+side+'.json')).exists()
        argv = [self.binding['remote_python'],
                str(checked(self.binding['assets']['process_probe_source'])),
                '--pid', str(status['pid']), '--start-ticks', str(status['start_ticks']),
                '--gpu-uuids', ','.join(key.split(':',1)[-1] for key in self.runtime['gpu_uuids']),
                '--out', str(out)]
        started_wall, started_mono = time.time(), time.monotonic()
        key = platform.queue('agentx-process-'+uuid.uuid4().hex, argv, platform.config['backend']['env'])
        result = platform.wait_json(key, timeout=180)
        assert result['exit_code'] == 0 and result.get('owned_group_released') is True and result.get('root_exit_code') == 0
        from kseo.serving_agentx_auditor import inspect_process_probe
        snapshot, pointer, visibility_attempts = read_verified_probe(out)
        inspect_process_probe(snapshot, status, [key.split(':',1)[-1] for key in self.runtime['gpu_uuids']])
        receipt = dict(schema='agentx_backend_probe_capture_v1',side=side,case_id=self.case_id,
                       parent_process=self.parent,model_command=deployment['model_command'],
                       probe=pointer,output_visibility_attempts=visibility_attempts,worker_terminal=result,
                       started_wall=started_wall,finished_wall=time.time(),
                       started_monotonic=started_mono,finished_monotonic=time.monotonic())
        write(self.directory/('backend-probe-'+side+'.json'),receipt)
        return pointer

    def clock(self, platform, side):
        policy = read(checked(self.binding['point_assets']['audit_policy']))
        configured = host_clock.policy(policy['host_clock'])
        assert platform.config['backend']['health_url'] == configured['health_url']
        item = host_clock.capture(configured['health_url'],self.directory/('host-clock-'+side+'.json'))
        host_clock.bounds(item,configured,max_local_clock_change_seconds=policy['max_wall_clock_offset_change_seconds'])
        return item

    def wait_resource_lead(self, directory, observation):
        policy = read(checked(self.binding['point_assets']['audit_policy']))
        configured = policy['host_clock']
        low, _ = host_clock.bounds(observation,configured,max_local_clock_change_seconds=policy['max_wall_clock_offset_change_seconds'])
        with (Path(directory)/'gpu.jsonl').open() as stream:
            first = json.loads(next(stream))
        target = first['wall_time']-low+configured['max_offset_change_seconds']+configured['max_uncertainty_seconds']
        deadline = time.monotonic()+30
        while time.time() < target:
            assert time.monotonic() < deadline, 'Observer lead not qualified before first request'
            time.sleep(.05)

    def metrics(self, name):
        assert not (self.directory/(name+'.prom')).exists() and not (self.directory/(name+'.json')).exists()
        metadata = snapshot_metrics(self.binding['native_metrics_url'], self.directory, name)
        assert metadata['http_status'] == 200
        raw = self.directory/metadata['path']
        metadata_path = self.directory/(name+'.json')
        assert read(metadata_path) == metadata
        return dict(raw=asset(raw), metadata=asset(metadata_path))

    def prepare(self):
        assert not self.record.exists() and not (self.directory/'point.json').exists()
        platform, _ = self.platform('cold-prepare')
        platform.cache_start()
        cold_dir = self.directory/'cold-prepare/cold-start'
        policy = read(self.binding['assets']['cache_policy']['path'])
        cold = audit_cache_start(cold_dir, case_id=self.case_id, runtime=self.runtime, policy=policy)
        write(self.directory/'cold-audit.json', cold)
        write(self.record, dict(case_id=self.case_id, cold_start_directory=str(cold_dir),
                                cache_epoch=cold['epoch'], parent_process=self.parent))
        platform, deployment = self.platform('observe-start')
        platform.observe_start()
        observation = next(o for o in reversed(platform.state['observations']) if o['phase'] == self.phase and not o['stopped'])
        state = read(self.record)
        state['resource_observation_directory'] = observation['directory']
        write(self.record, state)
        state['native_before'] = self.metrics('native-before')
        assert all(v == 0 for v in metric_totals(state['native_before']['raw']['path']).values())
        state['clock_before'] = self.clock(platform,'before')
        state['process_before'] = self.probe(platform, deployment, 'before')
        state['parent_before'] = self.parent_stat('before')
        self.wait_resource_lead(observation['directory'],state['clock_before'])
        state['native_before'] = self.metrics('native-start')
        assert all(v == 0 for v in metric_totals(state['native_before']['raw']['path']).values())
        write(self.record, state)
        point = dict(schema='agentx_curve_point_v1', mode='measured', phase='best_final_curve',
                     case_id=self.case_id, duration_seconds=1200, concurrency=self.concurrency,
                     gpu_count=self.runtime['active_gpu_count'], identity=self.binding['identity'],
                     model=self.binding['model'], endpoint=self.runtime['endpoint'],
                     seed=self.binding['seed'], max_http_inflight=self.binding['max_http_inflight'],
                     request_timeout_seconds=self.binding['request_timeout_seconds'],
                     cache_epoch=cold['epoch'], parent_process=self.parent,
                     assets=self.binding['point_assets'], cold_start_evidence=asset(self.directory/'cold-audit.json'),
                     observer_ready=asset(Path(observation['directory'])/'ready.json'),
                     selection_evidence=self.binding['assets']['selection_evidence'])
        if self.binding.get('api_key_env'):
            point['api_key_env'] = self.binding['api_key_env']
        from kseo.serving_agentx_point import verify
        verify(point)
        write(self.directory/'point.json', point)
        return point

    def wait_idle(self):
        deadline = time.monotonic()+self.binding.get('native_drain_observation_seconds',3600)
        index = 0
        while True:
            item = self.metrics('native-drain-'+str(index))
            totals = metric_totals(item['raw']['path'])
            if totals['vllm:num_requests_running'] == totals['vllm:num_requests_waiting'] == 0:
                return item
            assert time.monotonic() < deadline, 'Native backend has not drained; no next point'
            index += 1
            time.sleep(1)

    def wait_resource_tail(self, directory, target):
        deadline = time.monotonic()+120
        path = Path(directory)/'gpu.jsonl'
        while True:
            with path.open('rb') as stream:
                stream.seek(max(0,path.stat().st_size-65536))
                tail = stream.read().splitlines()
            try:
                latest = json.loads(tail[-1])
            except (ValueError,IndexError):
                latest = None
            if latest is not None and latest['wall_time'] >= target:
                return
            assert time.monotonic() < deadline, 'Observer did not cover natural drain; no next point'
            time.sleep(.2)

    def finish(self):
        result = dict(passed=False, model_acceptance=False)
        platform, deployment = self.platform('finish')
        observations = [o for o in platform.state.get('observations',[]) if o['phase'] == self.phase and not o['stopped']]
        try:
            state = read(self.record)
            collected = read(self.directory/'raw/result.json')
            assert collected['status'] == 'COLLECTED'
            state['native_after'] = self.wait_idle()
            state['clock_after'] = self.clock(platform,'after')
            state['process_after'] = self.probe(platform, deployment, 'after')
            state['parent_after'] = self.parent_stat('after')
            status_path = platform.mailbox/(deployment['model_command']+'.status.json')
            status = read(status_path)
            assert status['status'] == 'RUNNING'
            write(self.directory/'backend-status-after.json', status)
            state['backend_status_after'] = asset(self.directory/'backend-status-after.json')
            policy = read(checked(self.binding['point_assets']['audit_policy']))
            clocks = host_clock.paired(state['clock_before'],state['clock_after'],policy['host_clock'],
                max_local_clock_change_seconds=policy['max_wall_clock_offset_change_seconds'])
            self.wait_resource_tail(state['resource_observation_directory'],time.time()+clocks['upper'])
            write(self.record, state)
            result['passed'] = True
        finally:
            # Even failed prepare/collection must stop its owned observer, without
            # resetting KV or resending any request. The caller halts on failure.
            if observations:
                result['observer_stop'] = platform.observe_stop()
            write(self.directory/'finish.json', result)
        assert result['passed'] and result['observer_stop']['passed']
        policy = read(self.binding['point_assets']['audit_policy']['path'])
        contract = dict(schema='agentx_point_audit_v1',
                        auditor_sha256=self.binding['point_assets']['auditor_source']['sha256'],
                        point_config=asset(self.directory/'point.json'),
                        evaluator_modules=self.binding['evaluator_modules'],
                        runtime=self.binding['assets']['runtime'],
                        runtime_source_sha256=self.binding['identity']['source_sha256'],
                        cache_policy=self.binding['assets']['cache_policy'],
                        cold_start_directory=state['cold_start_directory'],
                        resource_observation_directory=state['resource_observation_directory'],
                        service_platform_config=self.binding['assets']['platform_config'],
                        host_clock_policy=policy['host_clock'],
                        host_clock_observations=dict(before=state['clock_before'],after=state['clock_after']),
                        backend_probe_capture={side:asset(self.directory/('backend-probe-'+side+'.json')) for side in ('before','after')},
                        max_resource_gap_seconds=policy['max_resource_gap_seconds'],
                        max_wall_clock_offset_change_seconds=policy['max_wall_clock_offset_change_seconds'],
                        native_metrics=dict(before=state['native_before'], after=state['native_after']),
                        backend_process_probe=dict(before=state['process_before'], after=state['process_after']),
                        backend_status_after=state['backend_status_after'],
                        parent_stat=dict(before=state['parent_before'], after=state['parent_after']))
        write(self.directory/'audit-contract.json',contract)
        return contract

    def report(self):
        audit_path = self.directory/'independent-audit.json'
        audit = read(audit_path)
        assert audit['passed'] and audit['measurement_verified'] and audit['case_id'] == self.case_id
        assert audit['identity'] == self.binding['identity']
        inbox = Path(self.binding['report_inbox']).resolve()
        assert inbox.is_dir()
        key = asset(audit_path)['sha256']
        request = dict(schema='agentx_report_request_v1',kind='measured',point_audit=asset(audit_path),
                       point_config=asset(self.directory/'point.json'),case_id=self.case_id,
                       identity=self.binding['identity'])
        path = inbox/(key+'.request.json')
        if path.exists():
            assert read(path) == request
        else:
            temporary = inbox/(key+'.'+uuid.uuid4().hex+'.tmp')
            write(temporary,request)
            temporary.replace(path)
        receipt = inbox/(key+'.ack.json')
        deadline = time.monotonic()+self.binding.get('report_observation_seconds',1800)
        while not receipt.exists():
            assert time.monotonic() < deadline, 'Report acknowledgement pending; retry report only'
            time.sleep(1)
        ack = read(receipt)
        assert ack['point_audit_sha256'] == key
        assert set(ack['files']) == {'md','html','pdf'}
        for value in ack['files'].values():
            checked(value)
        # A receipt must also point at the actual rendered source-data entry.
        data = read(checked(ack['report_data']))
        entries = data['final_curve_evidence']['points']
        assert any(p['point_audit_sha256'] == key and p['statistics'] == audit['statistics'] for p in entries)
        write(self.directory/'report-ack.json',ack)
        return ack


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binding',type=Path,required=True)
    parser.add_argument('--point-directory',type=Path,required=True)
    parser.add_argument('--concurrency',type=int,required=True)
    parser.add_argument('--controller-pid',type=int,required=True)
    parser.add_argument('--controller-start-ticks',required=True)
    parser.add_argument('--stage',choices=['prepare','finish','report'],required=True)
    args = parser.parse_args()
    point = BoundPoint(read(args.binding),args.point_directory,args.concurrency,
                       dict(pid=args.controller_pid,start_ticks=args.controller_start_ticks))
    getattr(point,args.stage)()


if __name__ == '__main__':
    main()
