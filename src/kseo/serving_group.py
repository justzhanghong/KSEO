"""Supervise an explicitly owned argv process group inside one allocation."""
import argparse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import time
import urllib.request


def ready(component):
    """Readiness gates apply only to explicitly configured dependencies."""
    try:
        if component.get('ready_tcp'):
            with socket.create_connection(tuple(component['ready_tcp']),timeout=2):pass
        if component.get('ready_url'):
            with urllib.request.urlopen(component['ready_url'],timeout=2) as response:
                if response.status!=200:return False
        return True
    except OSError:return False


class ComponentStartupError(RuntimeError):
    def __init__(self,name,code,reason):
        super().__init__(name+': '+reason);self.code=code or 1


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True);args=parser.parse_args();config=json.loads(args.config.read_text())
    children=[];stopping=False
    def stop(signum,frame):
        nonlocal stopping
        if stopping:return
        stopping=True
        # The allocation worker signals our entire PGID. Those children have
        # already received this signal; a second TERM can interrupt teardown.
        if signum is not None:return
        for process in children:
            if process.poll() is None:
                try:process.terminate()
                except ProcessLookupError:pass
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    code=0
    try:
        for component in config['components']:
            argv=component['argv']
            if not argv or not all(isinstance(x,str) and x for x in argv):raise ValueError('argv required')
            # Children remain in the worker-owned PGID, so escalation cannot
            # leave detached engines behind. No shell interpolation is used.
            children.append(subprocess.Popen(argv,env={**os.environ,**component.get('env',{})},stdin=subprocess.DEVNULL))
            print(json.dumps(dict(event='component_started',name=component['name'],pid=children[-1].pid)),flush=True)
            if component.get('ready_tcp') or component.get('ready_url'):
                deadline=time.monotonic()+component.get('startup_timeout_seconds',1800)
                while not stopping:
                    if children[-1].poll() is not None:raise ComponentStartupError(component['name'],children[-1].returncode,'exited before readiness')
                    if ready(component):
                        print(json.dumps(dict(event='component_ready',name=component['name'])),flush=True);break
                    if time.monotonic()>deadline:raise ComponentStartupError(component['name'],1,'readiness timeout')
                    time.sleep(.2)
            if stopping:break
        while not stopping:
            finished=[p.returncode for p in children if p.poll() is not None]
            if finished:code=next((c for c in finished if c),1);break
            time.sleep(.2)
    except ComponentStartupError as exc:
        code=exc.code;print(json.dumps(dict(event='component_startup_failed',reason=str(exc))),flush=True)
    finally:
        stop(None,None);deadline=time.monotonic()+8
        for process in children:
            if process.poll() is None:
                try:process.wait(timeout=max(.01,deadline-time.monotonic()))
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=1)
    return code

if __name__=='__main__':raise SystemExit(main())
