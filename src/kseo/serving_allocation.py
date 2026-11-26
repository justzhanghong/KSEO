"""Owned allocation argv worker. No credentials or platform-specific addresses."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import time


def write(path,data):
    tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2));tmp.replace(path)


def ticks(pid):
    try:return Path('/proc/'+str(pid)+'/stat').read_text().rsplit(')',1)[1].split()[19]
    except (OSError,IndexError):return None


class Adopted:
    def __init__(self,pid,start):self.pid,self.start=pid,start
    def poll(self):return None if ticks(self.pid)==self.start else -999


def main():
    p=argparse.ArgumentParser();p.add_argument('--directory',type=Path,required=True);p.add_argument('--owner',required=True);a=p.parse_args()
    a.directory.mkdir(parents=True,exist_ok=True)
    worker_lock=(a.directory/'worker.lock').open('a+')
    fcntl.flock(worker_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    write(a.directory/'worker.json',dict(owner=a.owner,pid=os.getpid(),host=socket.gethostname(),uid=os.getuid(),started_at=time.time(),start_ticks=ticks(os.getpid())))
    active={}
    # Adopt only precisely identified process groups from this owner. Unknown exit
    # status never becomes success and never causes an automatic duplicate launch.
    for status in a.directory.glob('command-*.status.json'):
        row=json.loads(status.read_text())
        if row.get('status')!='RUNNING' or row.get('owner')!=a.owner:continue
        key=status.name[:-len('.status.json')];pid=row.get('pid');start=row.get('start_ticks')
        if start and row.get('host')==socket.gethostname() and ticks(pid)==start and os.getpgid(pid)==pid:
            active[key]=(Adopted(pid,start),(a.directory/(key+'.log')).open('ab',buffering=0),row)
        else:
            row.update(status='FAILED',exit_code=-999,reason='worker_restart_exit_status_unknown',finished_at=time.time());write(status,row)
    try:
        while not (a.directory/'stop_worker').exists():
            for request in sorted(a.directory.glob('command-*.json')):
                if request.name.endswith('.status.json'):continue
                key=request.stem;status=a.directory/(key+'.status.json')
                if status.exists():continue
                try:
                    data=json.loads(request.read_text());argv=data['argv']
                    if data.get('owner')!=a.owner or not isinstance(argv,list) or not argv or not all(isinstance(s,str) and s for s in argv):raise ValueError('owner/argv mismatch')
                    env=os.environ.copy();env.update(data.get('env',{}))
                except (ValueError,KeyError,TypeError):
                    write(status,dict(status='REJECTED',reason='invalid owner/argv/json'));continue
                log=(a.directory/(key+'.log')).open('ab',buffering=0)
                try:process=subprocess.Popen(argv,stdout=log,stderr=subprocess.STDOUT,env=env,cwd=data.get('cwd',str(a.directory)),start_new_session=True)
                except OSError as exc:
                    log.close();write(status,dict(status='FAILED',error_type=type(exc).__name__));continue
                record=dict(status='RUNNING',owner=a.owner,host=socket.gethostname(),pid=process.pid,start_ticks=ticks(process.pid),argv_sha256=hashlib.sha256(json.dumps(argv).encode()).hexdigest(),started_at=time.time())
                write(status,record);active[key]=(process,log,record)
            for key,(process,log,record) in list(active.items()):
                if (a.directory/(key+'.cancel')).exists() and process.poll() is None:
                    first=record.get('cancel_requested_at') is None
                    if first:record['cancel_requested_at']=time.time()
                    if first or time.time()-record['cancel_requested_at']>10:
                        try:os.killpg(process.pid,signal.SIGTERM if first else signal.SIGKILL)
                        except ProcessLookupError:pass
                code=process.poll()
                if code is not None:
                    record.update(status='COMPLETED' if code==0 else 'FAILED',exit_code=code,finished_at=time.time());write(a.directory/(key+'.status.json'),record);log.close();del active[key]
            time.sleep(.2)
    finally:
        for key,(process,log,record) in active.items():
            if process.poll() is None:
                try:os.killpg(process.pid,signal.SIGTERM)
                except ProcessLookupError:pass
            log.close()
        worker_lock.close()

if __name__=='__main__':main()
