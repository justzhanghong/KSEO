"""Day0 Instance启动入口：固定19181，逐次隔离共享磁盘上的日志与状态。

仅启动显式给出的官方服务命令；不改网关、不占用或清理其他实例。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import uuid

from .util import KSEOError, write_json


GATEWAY_PORT = 19180
INSTANCE_PORT = 19181


def create_layout(task_root):
    root = Path(task_root)
    if not root.is_absolute():
        raise KSEOError('task-root必须为固定绝对路径')
    parent = root.resolve() / 'instances'
    parent.mkdir(parents=True, exist_ok=True)
    identifier = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex
    directory = parent / identifier
    directory.mkdir(exist_ok=False)
    for name in ('logs', 'state', 'config'):
        (directory / name).mkdir()
    record = dict(schema='day0_instance_deployment_v1', instance_id=identifier,
                  created_utc=datetime.now(timezone.utc).isoformat(), host=socket.gethostname(),
                  port=INSTANCE_PORT, directory=str(directory), status='PREPARED')
    write_json(directory / 'state/deployment.json', record)
    return record


def instance_command(argv):
    if not argv or '{port}' not in argv and '--port={port}' not in argv:
        raise KSEOError('启动命令须显式使用--port {port}或--port={port}')
    found = False
    for index, value in enumerate(argv):
        if value == '--port':
            if index + 1 >= len(argv) or argv[index + 1] != '{port}':
                raise KSEOError('Instance端口固定19181，不能覆盖--port')
            found = True
        elif value.startswith('--port='):
            if value != '--port={port}':
                raise KSEOError('Instance端口固定19181，不能覆盖--port')
            found = True
    if not found:
        raise KSEOError('启动命令须显式使用--port {port}或--port={port}')
    return [value.replace('{port}', str(INSTANCE_PORT)) for value in argv]


def check_port():
    # 在实际Instance的网络命名空间执行。只探测，不抢占、换端口或停止服务。
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(('0.0.0.0', INSTANCE_PORT))
        except OSError as exc:
            raise KSEOError('19181已占用或不可绑定；使用独立机器/网络命名空间，不自动换端口') from exc


def launch(task_root, argv):
    command = instance_command(argv)
    record = create_layout(task_root)
    directory = Path(record['directory'])
    state = directory / 'state/deployment.json'
    record['command'] = command
    print(json.dumps(record, ensure_ascii=False), flush=True)
    process = None
    handlers = {}
    try:
        check_port()
        environment = {**os.environ, 'KSEO_INSTANCE_ID': record['instance_id'],
                       'KSEO_INSTANCE_DIR': str(directory),
                       'KSEO_INSTANCE_LOG_DIR': str(directory / 'logs'),
                       'KSEO_INSTANCE_STATE_DIR': str(directory / 'state'),
                       'KSEO_INSTANCE_CONFIG_DIR': str(directory / 'config'),
                       'KSEO_INSTANCE_PORT': str(INSTANCE_PORT)}
        with (directory / 'logs/stdout.log').open('xb') as stdout, (directory / 'logs/stderr.log').open('xb') as stderr:
            process = subprocess.Popen(command, cwd=directory, env=environment,
                                       stdout=stdout, stderr=stderr, stdin=subprocess.DEVNULL)
            record.update(status='RUNNING', pid=process.pid)
            write_json(state, record)
            # 不创建新session，保留现有allocation worker的进程组归属。
            if threading.current_thread() is threading.main_thread():
                def forward(sig, frame):
                    if process.poll() is None:
                        try:
                            process.send_signal(sig)
                        except ProcessLookupError:
                            pass
                for sig in (signal.SIGTERM, signal.SIGINT):
                    handlers[sig] = signal.signal(sig, forward)
            code = process.wait()
        record.update(status='EXITED', exit_code=code)
        write_json(state, record)
        return code if code >= 0 else 128 - code
    except Exception as exc:
        record.update(status='FAILED', error_type=type(exc).__name__)
        write_json(state, record)
        raise
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task-root', type=Path, required=True)
    parser.add_argument('command', nargs=argparse.REMAINDER,
                        help='-- 后接官方服务命令，须包含--port {port}')
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    try:
        return launch(args.task_root, command)
    except (KSEOError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
