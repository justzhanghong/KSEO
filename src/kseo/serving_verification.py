"""文件校验的持久化观测；观测窗口结束不重发或取消仍无终态的原命令。"""
from __future__ import annotations
import hashlib
import json
import math
from pathlib import Path
import time

from .util import KSEOError, digest, read_json, write_json


def positive_seconds(value, name, *, allow_none=False):
    if value is None and allow_none:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise KSEOError(name + '必须为正有限秒数' + ('或None' if allow_none else ''))
    return value


def worker_argv_digest(argv):
    return hashlib.sha256(json.dumps(argv).encode()).hexdigest()


def verification_request(mailbox, worker, stage, argv, env, queue):
    request = dict(owner=worker['owner'], argv=argv, env=env or {}, cwd=str(stage))
    suffix = 'verify-model-' + digest(request)[:32]
    key = 'command-' + suffix
    path = mailbox / (key + '.json')
    if path.exists():
        if read_json(path) != request:
            raise KSEOError('已有文件校验命令与冻结输入不符，不重发')
    elif queue(suffix, argv, env) != key:
        raise KSEOError('文件校验命令标识与持久化身份不符')
    write_json(stage / 'model_verification_command.json', dict(command=key,
        request_sha256=digest(request), request_path=str(path)))
    return key


def wait_verification(mailbox, key, worker, stage, *, observation_seconds=1800,
                      timeout_seconds=None, monotonic=time.monotonic, sleep=time.sleep,
                      poll_seconds=.5):
    observation_seconds = positive_seconds(observation_seconds, '校验观测窗口')
    timeout_seconds = positive_seconds(timeout_seconds, '校验绝对等待上限', allow_none=True)
    positive_seconds(poll_seconds, '轮询间隔')
    if Path(key).name != key or not key.startswith('command-'):
        raise KSEOError('文件校验handle必须属于当前mailbox')
    request = read_json(mailbox / (key + '.json'))
    if request.get('owner') != worker['owner']:
        raise KSEOError('不能观测其他owner的文件校验命令')
    expected_argv = worker_argv_digest(request['argv'])
    started = monotonic()
    next_observation = started + observation_seconds
    pin_path = stage / 'model_verification_process.json'
    pin = read_json(pin_path) if pin_path.exists() else None
    if pin and (pin.get('command') != key or pin.get('request_sha256') != digest(request)):
        raise KSEOError('已登记文件校验进程不属于当前命令/输入')
    pinned_process = (pin['pid'], str(pin['start_ticks'])) if pin else None
    observations = stage / 'model_verification_observations.jsonl'

    def record(event, state, elapsed):
        with observations.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(dict(event=event, command=key, elapsed_seconds=elapsed,
                worker_reported_status=state, verification_complete=event == 'completed'),
                ensure_ascii=False) + '\n')

    while True:
        if read_json(mailbox / (key + '.json')) != request:
            raise KSEOError('观测期间文件校验请求发生变化')
        status_path = mailbox / (key + '.status.json')
        status = read_json(status_path) if status_path.exists() else None
        state = status.get('status') if status else 'NOT_OBSERVED'
        elapsed = monotonic() - started
        if status:
            if status.get('owner') != worker['owner'] or status.get('host') != worker['host']:
                raise KSEOError('文件校验命令的worker归属/主机变化')
            if status.get('argv_sha256') != expected_argv:
                raise KSEOError('文件校验命令argv身份变化')
            if state in ('FAILED', 'REJECTED'):
                record('terminal_failure', state, elapsed)
                raise KSEOError('原文件校验命令失败；保留终态，不自动重发')
            if state not in ('RUNNING', 'COMPLETED'):
                raise KSEOError('未知文件校验状态')
            process = (status.get('pid'), str(status.get('start_ticks')))
            if type(process[0]) is not int or process[0] <= 0 or not process[1].isdigit() or int(process[1]) <= 0:
                raise KSEOError('文件校验缺少真实PID/start身份')
            if pinned_process is not None and pinned_process != process:
                raise KSEOError('同一文件校验handle的进程身份变化，不静默接受重启')
            if pinned_process is None:
                write_json(pin_path, dict(command=key, request_sha256=digest(request),
                    pid=process[0], start_ticks=process[1]))
            pinned_process = process
            if state == 'COMPLETED':
                if type(status.get('exit_code')) is not int or status['exit_code'] != 0:
                    raise KSEOError('文件校验完成状态与退出码矛盾')
                record('completed', state, elapsed)
                return status
        if timeout_seconds is not None and elapsed >= timeout_seconds:
            record('explicit_wait_limit', state, elapsed)
            raise KSEOError('达到显式校验等待上限；原命令未重发或取消，需继续核对同handle')
        if monotonic() >= next_observation:
            record('observation_window_elapsed', state, elapsed)
            next_observation = monotonic() + observation_seconds
        sleep(poll_seconds)


def lifecycle_timeout(profile, stage):
    value = profile.get('preflight_timeout_seconds') if stage == 'preflight' else 3600
    return positive_seconds(value, '生命周期操作等待上限', allow_none=stage == 'preflight')
