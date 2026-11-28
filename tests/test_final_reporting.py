"""CPU synthetic metadata/GPU fixtures only; no model, AIHub, or real GPU operations."""
import copy
import email.utils
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import sys
SOURCE = Path(__file__).resolve().parents[1]
HERE = SOURCE/'examples/adapters'
sys.path.insert(0, str(HERE))
import serving_final_evidence as e
import serving_final_report_bridge as bridge
import serving_final_report_consumer as consumer
SOURCE_FILES = {str(p.relative_to(SOURCE)): e.sha(p) for p in sorted((SOURCE/'src').rglob('*.py'))}
SOURCE_SHA = e.digest(SOURCE_FILES)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2))


POLICY = dict(max_gpu_sample_gap_seconds=30, max_gpu_boundary_gap_seconds=5,
              max_abs_host_clock_offset_seconds=5, max_host_clock_offset_change_seconds=2,
              max_controller_clock_shift_seconds=2)


class Fixture:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.root = self.directory/'run'
        self.root.mkdir()
        self.task_path = self.directory/'task.json'
        self.inbox = self.directory/'inbox'
        self.inbox.mkdir()
        self.reg = self.directory/'registration.json'
        self.source_manifest = self.directory/'source-manifest.json'
        save(self.source_manifest, dict(root=str(SOURCE), files=SOURCE_FILES, source_sha256=SOURCE_SHA))
        self.registration = dict(schema='serving_final_report_registration_v1', workflow='best', mode='measured',
            run_directory=str(self.root), task_path=str(self.task_path), source_manifest=e.asset(self.source_manifest),
            bridge_source=e.asset(HERE/'serving_final_report_bridge.py'), auditor_source=e.asset(HERE/'serving_final_evidence.py'),
            consumer_source=e.asset(HERE/'serving_final_report_consumer.py'), inbox_directory=str(self.inbox), observation_policy=POLICY)
        save(self.reg, self.registration)
        self.data = self.directory/'manifest.json'
        save(self.data, dict(cases=[dict(id='cpu', capability='SUPPORTED')], stability=dict(id='stability-1200', requests=1200)))
        self.dispatch = self.directory/'dispatch.json'
        save(self.dispatch, dict(execution_phase='final_validation'))
        self.task = dict(workflow='best', mode='measured', execution_phase='full', final_handoff_asset='cpu-stub',
            source_dir=str(SOURCE), inputs=dict(source_sha256=SOURCE_SHA),
            dataset_manifest=str(self.data), search_contract=str(self.dispatch),
            assets={key: self.registration[key] for key in ('bridge_source', 'auditor_source', 'consumer_source')})
        self.task['assets']['registration'] = e.asset(self.reg)
        self.config_path = self.directory/'bridge-config.json'
        self.config = dict(registration=e.asset(self.reg), lifecycle_command=['python3', '-m', 'kseo.serving_search', '--config', str(self.dispatch)])
        save(self.config_path, self.config)
        self.task['assets']['bridge_config'] = e.asset(self.config_path)
        self.save_task()

    def save_task(self):
        save(self.task_path, self.task)
        save(self.root/'task.json', self.task)

    def request(self, case='cpu', epoch='epoch1'):
        stage = self.root/'steps'/('observe_stop-benchmark-'+case)
        raw = self.root/('raw-'+case+'.txt')
        raw.write_text('CPU fixture, not model evidence\n')
        audit = dict(kind='measured', role='evaluator', passed=True, registration=e.asset(self.reg),
            auditor_source_sha256=self.registration['auditor_source']['sha256'],
            identity=dict(run_id='CPU_SYNTHETIC_ONLY', source_sha256=self.task['inputs']['source_sha256']),
            runtime=dict(deployment_id='CPU_SYNTHETIC_ONLY'), case_kind='benchmark', case_id=case,
            case=dict(id=case), statistics=dict(terminal=2), summary=dict(passed=True), physical=dict(fixture_only=True),
            cache_start=dict(epoch=epoch, model_command='command-'+epoch), api_passed=True,
            raw_directory=str(raw.parent), evidence={str(raw.relative_to(self.root)): e.sha(raw)},
            task_file_sha256=e.sha(self.task_path), source_sha256=self.task['inputs']['source_sha256'], final_model_acceptance=False)
        path = stage/'reporting/case-audit.json'
        save(path, audit)
        request = dict(schema='serving_final_report_request_v1', kind='measured', registration=e.asset(self.reg),
                       case_audit=e.asset(path), stop_stage=str(stage), case_kind='benchmark', case_id=case, identity=audit['identity'])
        target = self.inbox/(e.sha(path)+'.request.json')
        save(target, request)
        return target, audit, raw


class RegistrationTests(unittest.TestCase):
    def test_frozen_registration_and_sources_are_required(self):
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            registration, task, root, source = e.validate_registration(f.reg)
            self.assertEqual(root, f.root)
            self.assertEqual(source, SOURCE)
            f.task['inputs']['source_sha256'] = '0'*64
            f.save_task()
            with self.assertRaises(AssertionError): e.validate_registration(f.reg)

    def test_missing_external_consumer_asset_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            f.task['assets'].pop('consumer_source')
            f.save_task()
            with self.assertRaises(AssertionError): e.validate_registration(f.reg)

    def test_synthetic_fixture_cannot_launch_the_model_workflow(self):
        from kseo.workflows.serving import validate_contract
        from kseo.util import KSEOError
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            with self.assertRaises(KSEOError): validate_contract(f.task)

    def test_phase_cannot_turn_arbitrary_case_into_current_benchmark(self):
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            self.assertEqual(bridge.case_for_phase(f.task, 'benchmark-cpu'), ('benchmark', 'cpu'))
            self.assertEqual(bridge.case_for_phase(f.task, 'stability'), ('stability', 'stability-1200'))
            with self.assertRaises(AssertionError): bridge.case_for_phase(f.task, 'benchmark-unknown')


class ConsumerTests(unittest.TestCase):
    def test_request_is_bound_to_registered_inbox_and_original_audit(self):
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            path, audit, _ = f.request()
            self.assertEqual(consumer.verify_request(path, e.asset(f.reg))[1], audit)
            clone = f.directory/path.name
            clone.write_bytes(path.read_bytes())
            with self.assertRaises(AssertionError): consumer.verify_request(clone, e.asset(f.reg))

    def test_independent_report_reaudit_must_match_exact_original(self):
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            path, audit, _ = f.request()
            def run(argv, **kwargs):
                value = copy.deepcopy(audit)
                value['statistics']['terminal'] = 99
                save(Path(argv[argv.index('--out')+1]), value)
                return Mock(returncode=0)
            with patch.object(consumer.subprocess, 'run', side_effect=run):
                with self.assertRaisesRegex(AssertionError, 'recomputation disagrees'):
                    consumer.proof(path, e.asset(f.reg), f.directory/'reaudit')

    def test_cached_report_proof_rechecks_raw_sha(self):
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            path, audit, raw = f.request()
            out = f.directory/'reaudit'
            save(out/(e.sha(Path(e.read(path)['case_audit']['path']))+'.json'), audit)
            result = consumer.proof(path, e.asset(f.reg), out)
            self.assertEqual(result['statistics'], audit['statistics'])
            raw.write_text('Changed CPU fixture\n')
            with self.assertRaises(AssertionError): consumer.proof(path, e.asset(f.reg), out)

    def test_one_new_point_per_publication_and_duplicate_cold_epoch_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            requests = [f.request('case'+str(i), 'e'+str(i)) for i in range(3)]
            def proof(path, *args):
                audit = e.read(e.read(path)['case_audit']['path'])
                return {**audit, 'case_audit_sha256': e.read(path)['case_audit']['sha256']}
            with patch.object(consumer, 'proof', side_effect=proof):
                first = consumer.snapshot(e.asset(f.reg), [], f.directory/'audits')
                self.assertEqual(len(first['points']), 1)
                second = consumer.snapshot(e.asset(f.reg), first['point_keys'], f.directory/'audits')
                self.assertEqual(len(second['points']), 2)
            repeated = [dict(identity=dict(run_id='same'), runtime=dict(deployment_id='same'), case_kind='benchmark',
                             case_id='c'+str(i), cache_start=dict(epoch='same', model_command='same')) for i in range(2)]
            with patch.object(consumer, 'proof', side_effect=repeated):
                with self.assertRaises(AssertionError): consumer.snapshot(e.asset(f.reg), first['point_keys'], f.directory/'audits')

    def published(self, f):
        path, audit, _ = f.request()
        point = {**audit, 'case_audit_sha256': e.read(path)['case_audit']['sha256']}
        value = dict(points=[point])
        data = f.directory/'published-data.json'
        save(data, dict(final_deployment_evidence=value))
        files = {}
        for kind, body in [('md', audit['case_id']+' '+point['case_audit_sha256'][:16]),
                           ('html', '<html>'+audit['case_id']+' '+point['case_audit_sha256'][:16]+'</html>'),
                           ('pdf', '%PDF-CPU-fixture-only')]:
            target = f.directory/('report.'+kind)
            target.write_text(body)
            files[kind] = e.asset(target)
        return path, audit, value, data, files

    def test_ack_requires_three_artifacts_and_producer_checks_current_statistics(self):
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            path, audit, value, data, files = self.published(f)
            with self.assertRaises(AssertionError): consumer.acknowledge(value, data, {k:v for k,v in files.items() if k != 'pdf'}, f.inbox)
            consumer.acknowledge(value, data, files, f.inbox)
            key = e.read(path)['case_audit']['sha256']
            ack = f.inbox/(key+'.ack.json')
            original = ack.read_bytes()
            bridge.verify_ack(ack, Path(e.read(path)['case_audit']['path']), f.reg, 'benchmark', audit['case_id'])
            changed = e.read(data)
            changed['final_deployment_evidence']['points'][0]['statistics']['terminal'] = 90
            save(data, changed)
            receipt = e.read(ack)
            receipt['report_data'] = e.asset(data)
            save(ack, receipt)
            with self.assertRaises(AssertionError): bridge.verify_ack(ack, Path(e.read(path)['case_audit']['path']), f.reg, 'benchmark', audit['case_id'])
            self.assertNotEqual(ack.read_bytes(), original)

    def test_ack_does_not_accept_stale_markdown_or_mutated_pdf(self):
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            _, _, value, data, files = self.published(f)
            target = Path(files['md']['path'])
            original = target.read_text()
            target.write_text('stale report')
            files['md'] = e.asset(target)
            with self.assertRaises(AssertionError): consumer.acknowledge(value, data, files, f.inbox)
            target.write_text(original)
            files['md'] = e.asset(target)
            consumer.acknowledge(value, data, files, f.inbox)
            Path(files['pdf']['path']).write_text('%PDF-mutated')
            with self.assertRaises(AssertionError): consumer.acknowledge(value, data, files, f.inbox)

    def test_report_only_does_not_restart_observation_or_backend(self):
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            stage = f.root/'steps/observe_stop-benchmark-cpu'
            save(stage/'physical/proof.json', dict(cpu_fixture=True))
            cfg = {**f.config, 'config_path': str(f.config_path)}
            env = dict(KSEO_RUN_DIR=str(f.root), KSEO_STAGE_DIR=str(stage), KSEO_SERVING_STAGE='observe_stop', KSEO_OBSERVATION_PHASE='benchmark-cpu')
            with patch.dict(os.environ, env), patch.object(bridge, 'report', return_value=dict(ack=True)) as report:
                with patch.object(bridge.subprocess, 'run', side_effect=AssertionError('No lifecycle retry')):
                    bridge.run(cfg, report_only=True)
            report.assert_called_once()


class ObservationTests(unittest.TestCase):
    def fixture(self, directory):
        root = Path(directory)
        start = root/'steps/start/selected-platform'
        stop = root/'steps/stop/selected-platform'
        phase = 'benchmark-cpu'
        identity = dict(run_id='CPU_SYNTHETIC_ONLY')
        runtime = dict(gpu_uuids=['node:GPU-synthetic'])
        for name, path, begin, end in [('observe_start', start, 98., 99.), ('observe_stop', stop, 104., 105.)]:
            save(path/'result.json', dict(kind='measured', passed=True, identity=identity,
                runtime=dict(key='observer-cpu', phase=phase, stopped=name == 'observe_stop', directory=str(start/'observation'))))
            save(path/'lifecycle_timing.json', dict(identity=identity, stage=name, phase=phase, returncode=0,
                platform_config_sha256='f'*64, started_wall_time=begin, finished_wall_time=end,
                started_monotonic=begin, finished_monotonic=end))
        gpu = start/'observation/gpu.jsonl'
        samples = [dict(wall_time=t, monotonic=t-50, returncode=0, devices=[dict(uuid='GPU-synthetic', memory_used_mib=20)]) for t in (99., 101., 103.5)]
        gpu.parent.mkdir(parents=True)
        gpu.write_text(''.join(json.dumps(row)+'\n' for row in samples))
        log = gpu.parent/'model_log_fragment.txt'
        log.write_text('CPU synthetic fixture; no model or GPU operation\n')
        save(gpu.parent/'summary.json', dict(gpu_raw_sha256=e.sha(gpu), model_log_fragment_sha256=e.sha(log),
             sampled_peak_memory_mib={'GPU-synthetic':20}, passed=False))
        raw_stat = Path('/proc/self/stat').read_text()
        parent = dict(pid=os.getpid(), start_ticks=raw_stat.rsplit(')',1)[1].split()[19],
                      stat=raw_stat, argv=['CPU_SYNTHETIC_ONLY'], argv_sha256=e.digest(['CPU_SYNTHETIC_ONLY']))
        paths = []
        for name, begin, end in [('before', 99.3, 99.5), ('after', 104., 104.2)]:
            folder = root/name
            save(folder/'probe.json', dict(observed_wall_time=(begin+end)/2, host='CPU-fixture'))
            save(folder/'status.json', dict(status='RUNNING', pid=1, start_ticks='fixture'))
            save(folder/'parent.json', parent)
            save(folder/'clock.json', dict(url='http://CPU-fixture/health', http_status=200,
                headers=[['Date', email.utils.formatdate(int((begin+end)/2), usegmt=True)]],
                body_base64='', body_sha256=e.hashlib.sha256(b'').hexdigest(),
                controller_start_wall=begin, controller_end_wall=end,
                controller_start_monotonic=begin, controller_end_monotonic=end))
            value = dict(schema='serving_final_physical_v1', phase=phase, runtime=runtime, model_command='CPU-fixture',
                clock_url='http://CPU-fixture/health', clock_observation=e.asset(folder/'clock.json'),
                probe=e.asset(folder/'probe.json'), model_status=e.asset(folder/'status.json'), parent=e.asset(folder/'parent.json'),
                controller_start_wall=begin, controller_end_wall=end, controller_start_monotonic=begin, controller_end_monotonic=end)
            save(folder/'proof.json', value)
            paths.append(folder/'proof.json')
        rows = [dict(wall_start=100., start_monotonic=100., wall_end=103., end_monotonic=103.)]
        return dict(start=start, stop=stop, before=paths[0], after=paths[1], rows=rows,
                    root=root, runtime=runtime, phase=phase, profile_sha='f'*64, identity=identity, policy=POLICY)

    def call(self, kwargs, process_sets=None):
        with patch('kseo.serving_agentx_auditor.inspect_process_probe',
                   side_effect=process_sets or [{('CPU-synthetic', '1', 'hash')}, {('CPU-synthetic', '1', 'hash')}]):
            return e.audit_observers(**kwargs)

    def test_actual_raw_observation_math_ignores_saved_pass_flag(self):
        with tempfile.TemporaryDirectory() as temp:
            kwargs = self.fixture(temp)
            result = self.call(kwargs)
            self.assertTrue(result['passed'])
            self.assertEqual(result['maximum_sample_gap_seconds'], 2.5)

    def test_wrong_or_incomplete_windows_and_clock_drift_are_rejected(self):
        for mode in ('late-start', 'early-stop', 'clock', 'phase'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                kwargs = self.fixture(temp)
                path = kwargs['before'] if mode in ('late-start','clock','phase') else kwargs['after']
                value = e.read(path)
                if mode == 'late-start': value['controller_end_monotonic'] = 101
                elif mode == 'early-stop': value['controller_start_monotonic'] = 102
                elif mode == 'clock':
                    probe_path = Path(value['probe']['path'])
                    probe = e.read(probe_path)
                    probe['observed_wall_time'] += 20
                    save(probe_path, probe)
                    value['probe'] = e.asset(probe_path)
                else: value['phase'] = 'other-case'
                save(path, value)
                with self.assertRaises(AssertionError): self.call(kwargs)

    def test_backend_process_identity_change_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            kwargs = self.fixture(temp)
            with self.assertRaisesRegex(AssertionError, 'processes changed'):
                self.call(kwargs, [{('CPU', '1', 'hash')}, {('CPU', '2', 'hash')}])

    def test_parent_cpu_accounting_changes_do_not_look_like_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            kwargs = self.fixture(temp)
            proof = e.read(kwargs['after'])
            path = Path(proof['parent']['path'])
            value = e.read(path)
            prefix, tail = value['stat'].rsplit(')', 1)
            fields = tail.split()
            fields[11] = str(int(fields[11])+100)
            value['stat'] = prefix+') '+' '.join(fields)+'\n'
            save(path, value)
            proof['parent'] = e.asset(path)
            save(kwargs['after'], proof)
            self.assertTrue(self.call(kwargs)['passed'])

    def test_worker_status_visibility_delay_does_not_expand_clock_bounds(self):
        with tempfile.TemporaryDirectory() as temp:
            kwargs = self.fixture(temp)
            value = e.read(kwargs['after'])
            value['controller_end_wall'] += 30
            value['controller_end_monotonic'] += 30
            save(kwargs['after'], value)
            result = self.call(kwargs)
            self.assertTrue(result['passed'])
            low, high = result['clock_offset_bounds_seconds']
            self.assertLess(high-low, 3)

    def test_gpu_gap_and_missing_expected_gpu_are_rejected(self):
        for mode in ('gap','device'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                kwargs = self.fixture(temp)
                gpu = kwargs['start']/'observation/gpu.jsonl'
                rows = [json.loads(line) for line in gpu.read_text().splitlines()]
                if mode == 'gap':
                    rows[1]['wall_time'] += 40
                    rows[1]['monotonic'] += 40
                else: rows[0]['devices'][0]['uuid'] = 'GPU-other'
                gpu.write_text(''.join(json.dumps(row)+'\n' for row in rows))
                path = gpu.parent/'summary.json'
                saved = e.read(path)
                saved['gpu_raw_sha256'] = e.sha(gpu)
                save(path, saved)
                with self.assertRaises(AssertionError): self.call(kwargs)


class CaptureFailureTests(unittest.TestCase):
    def test_failed_pretest_clock_gate_preserves_original_capture_and_timing(self):
        with tempfile.TemporaryDirectory() as temp:
            f = Fixture(temp)
            stage = f.root/'steps/observe_start-benchmark-cpu'
            stage.mkdir(parents=True)
            mailbox = f.directory/'mailbox'
            mailbox.mkdir()
            profile = f.directory/'profile.json'
            save(profile, dict(backend=dict(env={}, health_url='http://CPU-fixture/health')))
            selected = dict(platform_config=str(profile), platform_sha256=e.sha(profile))
            save(f.root/'search_selection.json', selected)
            base = dict(deployment_id='CPU_SYNTHETIC_ONLY', gpu_uuids=['node:GPU-synthetic'])
            runtime = {**base, 'candidate_id':'baseline', 'platform_config_sha256':selected['platform_sha256']}
            save(f.root/'state.json', dict(results=dict(deploy=dict(runtime=runtime))))
            save(mailbox/'current-after-cold.status.json', dict(status='RUNNING', pid=100, start_ticks='1'))
            probe = e.asset(SOURCE/'src/kseo/serving_process_probe.py')
            f.task['assets']['probe'] = probe
            raw_stat = Path('/proc/self/stat').read_text()
            argv = ['python3','-m','kseo','best',str(f.task_path),'--run-dir',str(f.root)]
            parent = dict(pid=os.getpid(), start_ticks=raw_stat.rsplit(')',1)[1].split()[19],
                          stat=raw_stat, argv=argv, argv_sha256=e.digest(argv))
            platform = Mock()
            platform.mailbox = mailbox
            platform.state = dict(deployments=[dict(model_command='current-after-cold', runtime=base)])
            def queue(key, args, env):
                save(Path(args[args.index('--out')+1]), dict(observed_wall_time=time.time()+100, host='CPU-fixture'))
                return 'CPU-synthetic-probe'
            platform.queue.side_effect = queue
            platform.wait_json.return_value = dict(exit_code=0, owned_group_released=True, root_exit_code=0)
            def clock(url, path):
                now = time.time()
                save(path, dict(url=url, http_status=200,
                    headers=[['Date',email.utils.formatdate(now+100,usegmt=True)]], body_base64='',
                    body_sha256=e.hashlib.sha256(b'').hexdigest(), controller_start_wall=now,
                    controller_end_wall=now, controller_start_monotonic=time.monotonic(),
                    controller_end_monotonic=time.monotonic()))
                return e.asset(path)
            with patch.object(bridge, 'parent_snapshot', return_value=parent), patch.object(bridge, 'observe_clock', side_effect=clock):
                with patch('kseo.serving_agentx_auditor.inspect_process_probe', return_value={('CPU', '1', 'hash')}):
                    with self.assertRaisesRegex(AssertionError, 'clock bounds'):
                        bridge.physical(dict(process_probe_source=probe, remote_python='CPU_NO_EXECUTION'),
                                        f.registration, f.task, f.root, stage, 'benchmark-cpu',
                                        platform_factory=lambda _:platform)
            capture = e.read(stage/'physical/proof.json')
            self.assertEqual(capture['model_command'], 'current-after-cold')
            self.assertGreaterEqual(capture['controller_end_wall'], capture['controller_start_wall'])
            self.assertTrue(Path(capture['probe']['path']).exists())
            platform.queue.assert_called_once()


if __name__ == '__main__': unittest.main()

class FinalInventoryTests(unittest.TestCase):
    def test_private_inventory_excludes_only_client_settings_and_scratch(self):
        from kseo.serving_replay_load import api_evidence_files
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)
            for name in ['clients/text/actual/config/.claude.json','clients/text/actual/tmp/scratch',
                         'clients/text/actual/wire-response.bin','api_raw/response.bin','config/response.bin']:
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('CPU fixture')
            actual=[str(p.relative_to(root)) for p in e.api_evidence_files(root)]
            self.assertEqual(actual,['api_raw/response.bin','clients/text/actual/wire-response.bin','config/response.bin'])
            self.assertEqual(e.api_evidence_files(root),api_evidence_files(root))
            (root/'external').symlink_to(root/'api_raw',target_is_directory=True)
            with self.assertRaises(AssertionError):e.api_evidence_files(root)
