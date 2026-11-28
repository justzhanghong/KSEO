"""以指定用户的Claude Code副本真实调用被测服务；代理仅逐字节记录，不转换协议。"""
import argparse
import base64
import datetime
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys

# User-switching launchers may clear PYTHONPATH. Bind helpers to this exact
# frozen export rather than a different installed KSEO package.
sys.dont_write_bytecode = True
_source_root = Path(__file__).resolve().parents[2]
if (_source_root/'src/kseo/__init__.py').is_file():
    sys.path.insert(0,str(_source_root/'src'))
import pwd
import signal
import subprocess
import threading
import time
from urllib.parse import urlsplit
import urllib.request
import uuid


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


class Recorder(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'

    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        with server.counter_lock:
            number = server.counter
            server.counter += 1
        prefix = server.output / ('wire-%03d' % number)
        body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
        headers = {key: value for key, value in self.headers.items()
                   if key.lower() not in {'host', 'connection', 'content-length', 'transfer-encoding'}}
        save(str(prefix) + '-request.json', dict(path=self.path, payload=json.loads(body),
             headers={key: ('[redacted]' if key.lower() in {'authorization', 'x-api-key'} else value)
                      for key, value in headers.items()}, monotonic_start=time.monotonic()))
        upstream = urlsplit(server.upstream)
        connection = http.client.HTTPConnection(upstream.hostname, upstream.port or 80, timeout=180)
        response_info = dict(complete=False, path=self.path)
        try:
            connection.request('POST', upstream.path.rstrip('/') + self.path, body=body, headers=headers)
            response = connection.getresponse()
            response_info.update(status=response.status, headers=dict(response.getheaders()),
                                 monotonic_headers=time.monotonic())
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in {'connection', 'transfer-encoding', 'content-length'}:
                    self.send_header(key, value)
            self.end_headers()
            with Path(str(prefix) + '-response.bin').open('wb') as raw, Path(str(prefix) + '-events.jsonl').open('w') as events:
                while True:
                    line = response.readline()
                    if not line:
                        break
                    stamp = time.monotonic()
                    raw.write(line)
                    raw.flush()
                    events.write(json.dumps(dict(monotonic=stamp, line=line.decode('utf-8', errors='replace'))) + '\n')
                    events.flush()
                    self.wfile.write(line)
                    self.wfile.flush()
            response_info['complete'] = True
        except Exception as error:
            response_info.update(error_type=type(error).__name__, error=str(error))
        finally:
            response_info['monotonic_end'] = time.monotonic()
            save(str(prefix) + '-response.json', response_info)
            connection.close()
            self.close_connection = True


def metrics(base, path):
    try:
        with urllib.request.urlopen(base.rstrip('/') + '/metrics', timeout=20) as response:
            path.write_bytes(response.read())
        return dict(passed=True, sha256=sha(path))
    except Exception as error:
        return dict(passed=False, error_type=type(error).__name__, error=str(error))


def run_client(contract, definition, out, system):
    out.mkdir(exist_ok=False)
    (out / 'tmp').mkdir()
    server = ThreadingHTTPServer(('127.0.0.1', 0), Recorder)
    server.upstream = contract['base_url']
    server.output = out
    server.counter = 0
    server.counter_lock = threading.Lock()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    env = dict(os.environ)
    for name in list(env):
        if name.startswith(('ANTHROPIC_', 'CLAUDE_CODE_')) or name == 'CLAUDECODE':
            env.pop(name)
    env.update(ANTHROPIC_BASE_URL='http://127.0.0.1:' + str(server.server_port),
               ANTHROPIC_API_KEY='kseo-local-authorized-test-placeholder',
               CLAUDE_CONFIG_DIR=str(out / 'config'), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',
               DISABLE_AUTOUPDATER='1', DISABLE_TELEMETRY='1', TMPDIR=str(out / 'tmp'))
    tools = 'Read' if definition['kind'] == 'tool' else ''
    argv = [contract['client_path'], '--bare', '--setting-sources', '', '--strict-mcp-config',
            '--permission-mode', 'dontAsk', '--tools', tools, '--model', contract['model'],
            '--effort', 'low', '--system-prompt', system, '--no-session-persistence',
            '--max-turns', '4' if tools else '1', '--print', '--output-format', 'stream-json',
            '--verbose', '--include-partial-messages']
    if tools:
        position = argv.index('--model')
        argv[position:position] = ['--allowedTools', 'Read']
    payload = None
    if definition['kind'] == 'image':
        argv += ['--input-format', 'stream-json']
        content = [dict(type='image', source=dict(type='base64', media_type='image/png',
                   data=base64.b64encode(Path(contract['image_path']).read_bytes()).decode())),
                   dict(type='text', text=definition['prompt'])]
        payload = (json.dumps(dict(type='user', message=dict(role='user', content=content),
                   session_id=str(uuid.uuid4()), parent_tool_use_id=None)) + '\n').encode()
        (out / 'stdin.jsonl').write_bytes(payload)
    else:
        argv.append(definition['prompt'])
    save(out / 'invocation.json', dict(argv=argv, upstream=contract['base_url'],
         proxy_scope='capture only; no routing or protocol conversion', execution_uid=os.getuid(),
         execution_user=pwd.getpwuid(os.getuid()).pw_name, client_sha256=sha(contract['client_path']),
         system_sha256=hashlib.sha256(system.encode()).hexdigest(), started_at=datetime.datetime.now(datetime.timezone.utc).isoformat()))
    timed_out = False
    observations = dict(before=metrics(contract['base_url'], out / 'metrics-before.txt'))
    try:
        with (out / 'stdout.jsonl').open('wb') as stdout, (out / 'stderr.log').open('wb') as stderr:
            process = subprocess.Popen(argv, cwd=out, env=env,
                  stdin=subprocess.PIPE if payload else subprocess.DEVNULL,
                  stdout=stdout, stderr=stderr, start_new_session=True)
            try:
                process.communicate(input=payload, timeout=contract.get('case_timeout_seconds', 180))
            except subprocess.TimeoutExpired:
                timed_out = True
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
            code = process.returncode
    finally:
        observations['after'] = metrics(contract['base_url'], out / 'metrics-after.txt')
        server.shutdown()
        server.server_close()
    result = dict(exit_code=code, timed_out=timed_out, wire_requests=server.counter,
                  metrics=observations, completed_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
    save(out / 'execution.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--contract', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    contract = json.loads(args.contract.read_text())
    assert pwd.getpwuid(os.getuid()).pw_name == contract['execution_user']
    assert sha(contract['client_path']) == contract['client_sha256']
    assert sha(contract['original_client_path']) == contract['client_sha256']
    assert sha(contract['image_path']) == contract['image_sha256']
    version = subprocess.run([contract['client_path'], '--version'], capture_output=True, text=True, check=True).stdout.strip()
    assert version == contract['client_version']
    args.out.mkdir(exist_ok=False)
    save(args.out / 'contract.json', contract)
    results = []
    for definition in contract['cases']:
        start = datetime.datetime.now(datetime.timezone.utc).isoformat()
        subruns = []
        root = args.out / definition['id']
        root.mkdir()
        from kseo.serving_cache_probe import cache_phases
        for suffix in ([*cache_phases(contract),'control'] if definition['kind'] == 'cache' else ['actual']):
            system = contract['system_prompt']
            if definition['kind'] == 'cache':
                system += '\n' + (contract['cache_nonce_control'] if suffix == 'control' else contract['cache_nonce_shared'])
                system += '\n' + Path(contract['cache_prefix_path']).read_text()
            subruns.append(dict(name=suffix, **run_client(contract, definition, root / suffix, system)))
        case_result = dict(id=definition['id'], kind='measured', started_at=start, subruns=subruns,
                           correctness_status='PENDING_INDEPENDENT_AUDIT')
        save(root / 'capture.json', case_result)
        # 每完成一类即由独立解释器核验并产生机器可读事件，报告watcher逐项消费。
        process = subprocess.run(['python3', contract['auditor'], '--contract', str(args.contract),
                 '--out', str(args.out), '--case', definition['id']], capture_output=True, text=True)
        (root / 'audit.log').write_text(process.stdout + process.stderr)
        result = json.loads((root / 'independent.json').read_text())
        results.append(result)
        save(args.out / 'progress.json', dict(kind='measured', passed=False, cases=results, runtime=contract['runtime'],
             source_sha256=contract['runtime']['source_sha256'], scope='real Claude client; no throughput claim'))
        print(json.dumps(dict(case=definition['id'], passed=result['passed'])), flush=True)
    report = dict(kind='measured', passed=len(results) == len(contract['cases']) and all(row['passed'] for row in results),
                  cases=results, runtime=contract['runtime'], client_version=version,
                  scope='real Claude Code task correctness; not full accuracy or performance benchmark')
    save(args.out / 'report.json', report)
    return 0 if report['passed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
