"""CPU反例：观测窗口不能变成校验成功、重发或进程重启。"""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from kseo.serving_verification import (
    lifecycle_timeout, positive_seconds, verification_request,
    wait_verification, worker_argv_digest,
)
from kseo.util import KSEOError, read_json, write_json


class VerificationContinuationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.mailbox = self.root / 'mailbox'
        self.stage = self.root / 'stage'
        self.mailbox.mkdir()
        self.stage.mkdir()
        self.worker = dict(owner='test-owner', host='test-worker')
        self.argv = ['python3', '校验.py', '--out', str(self.stage / 'verified.json')]
        self.queued = []
        self.now = 0
        self.tick = lambda: None
        self.key = self.request()

    def queue(self, suffix, argv, env):
        self.queued.append(suffix)
        key = 'command-' + suffix
        write_json(self.mailbox / (key + '.json'), dict(
            owner=self.worker['owner'], argv=argv, env=env or {}, cwd=str(self.stage)))
        return key

    def request(self):
        return verification_request(self.mailbox, self.worker, self.stage,
                                    self.argv, None, self.queue)

    def status(self, **extra):
        value = dict(status='RUNNING', owner=self.worker['owner'], host=self.worker['host'],
                     pid=123, start_ticks='456', argv_sha256=worker_argv_digest(self.argv))
        value.update(extra)
        write_json(self.mailbox / (self.key + '.status.json'), value)

    def sleep(self, seconds):
        self.now += seconds
        self.tick()

    def wait(self, **kwargs):
        return wait_verification(self.mailbox, self.key, self.worker, self.stage,
            observation_seconds=1, monotonic=lambda: self.now, sleep=self.sleep,
            poll_seconds=.5, **kwargs)

    def events(self):
        return [json.loads(x) for x in (self.stage / 'model_verification_observations.jsonl').read_text().splitlines()]

    def test_deterministic_request_reuses_original(self):
        self.assertEqual(self.request(), self.key)
        self.assertEqual(len(self.queued), 1)
        ticket = read_json(self.stage / 'model_verification_command.json')
        self.assertEqual(ticket['command'], self.key)

    def test_changed_existing_request_rejected(self):
        path = self.mailbox / (self.key + '.json')
        request = read_json(path)
        request['owner'] = 'foreign'
        write_json(path, request)
        with self.assertRaises(KSEOError): self.request()
        self.assertEqual(len(self.queued), 1)

    def test_observation_windows_follow_same_process_until_terminal(self):
        self.status()
        self.tick = lambda: self.status(status='COMPLETED', exit_code=0) if self.now >= 3 else None
        result = self.wait()
        self.assertEqual(result['pid'], 123)
        self.assertGreaterEqual(sum(x['event'] == 'observation_window_elapsed' for x in self.events()), 2)
        self.assertFalse(any(x['verification_complete'] for x in self.events()[:-1]))
        self.assertEqual(len(self.queued), 1)
        self.assertFalse(list(self.mailbox.glob('*.cancel')))

    def test_missing_status_never_passes_and_limit_preserves_request(self):
        with self.assertRaises(KSEOError): self.wait(timeout_seconds=2)
        self.assertTrue((self.mailbox / (self.key + '.json')).exists())
        self.assertFalse(any(x['verification_complete'] for x in self.events()))
        self.assertFalse(list(self.mailbox.glob('*.cancel')))

    def test_running_explicit_limit_can_resume_same_process(self):
        self.status()
        with self.assertRaises(KSEOError): self.wait(timeout_seconds=2)
        self.status(status='COMPLETED', exit_code=0)
        self.assertEqual(self.wait()['status'], 'COMPLETED')
        self.assertEqual(len(self.queued), 1)

    def test_resumed_observer_rejects_process_restart(self):
        self.status()
        with self.assertRaises(KSEOError): self.wait(timeout_seconds=1)
        self.status(pid=124, status='COMPLETED', exit_code=0)
        with self.assertRaises(KSEOError): self.wait()

    def test_process_restart_inside_observer_rejected(self):
        self.status()
        self.tick = lambda: self.status(pid=124, status='COMPLETED', exit_code=0)
        with self.assertRaises(KSEOError): self.wait()

    def test_worker_argv_uses_actual_ascii_and_space_encoding(self):
        expected = hashlib.sha256(json.dumps(self.argv).encode()).hexdigest()
        self.assertEqual(worker_argv_digest(self.argv), expected)
        compact = hashlib.sha256(json.dumps(self.argv, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
        self.assertNotEqual(expected, compact)

    def test_wrong_owner_host_argv_and_pid_rejected(self):
        for change in [dict(owner='foreign'), dict(host='other'), dict(argv_sha256='0'*64),
                       dict(pid=0), dict(pid=True), dict(start_ticks='0'), dict(start_ticks='unknown')]:
            with self.subTest(change=change):
                self.status(**change)
                with self.assertRaises(KSEOError): self.wait()

    def test_request_changes_during_observation_rejected(self):
        self.status()
        def mutate():
            path = self.mailbox / (self.key + '.json')
            value = read_json(path)
            value['argv'] = ['changed']
            write_json(path, value)
        self.tick = mutate
        with self.assertRaises(KSEOError): self.wait()

    def test_failed_rejected_unknown_terminal_never_pass(self):
        for value in ['FAILED', 'REJECTED', 'UNKNOWN']:
            with self.subTest(status=value):
                self.status(status=value)
                with self.assertRaises(KSEOError): self.wait()

    def test_bad_completed_exit_codes_rejected(self):
        for code in [None, 1, False, True, '0']:
            with self.subTest(code=code):
                self.status(status='COMPLETED', exit_code=code)
                with self.assertRaises(KSEOError): self.wait()

    def test_completed_zero_requires_no_sleep(self):
        self.status(status='COMPLETED', exit_code=0)
        self.assertEqual(self.wait()['exit_code'], 0)
        self.assertEqual(self.now, 0)

    def test_invalid_timing_values(self):
        for value in [0, -1, True, '1', float('inf'), float('nan')]:
            with self.subTest(value=value):
                with self.assertRaises(KSEOError): positive_seconds(value, 'test')
        self.assertIsNone(positive_seconds(None, 'test', allow_none=True))

    def test_preflight_unbounded_by_default_other_stages_bounded(self):
        self.assertIsNone(lifecycle_timeout({}, 'preflight'))
        self.assertIsNone(lifecycle_timeout(dict(preflight_timeout_seconds=None), 'preflight'))
        self.assertEqual(lifecycle_timeout(dict(preflight_timeout_seconds=6000), 'preflight'), 6000)
        for stage in ['deploy', 'cleanup', 'observe_start', 'api']:
            self.assertEqual(lifecycle_timeout(dict(preflight_timeout_seconds=None), stage), 3600)

    def test_invalid_explicit_preflight_limit_rejected(self):
        for value in [0, False, -1, 'none', float('inf')]:
            with self.subTest(value=value):
                with self.assertRaises(KSEOError): lifecycle_timeout(dict(preflight_timeout_seconds=value), 'preflight')


if __name__ == '__main__':
    unittest.main()
