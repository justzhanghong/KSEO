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


def process_identity(pid):
    try:
        fields=Path('/proc/'+str(pid)+'/stat').read_text().rsplit(')',1)[1].split()
        return dict(pid=int(pid),state=fields[0],pgid=int(fields[2]),sid=int(fields[3]),start_ticks=fields[19])
    except (OSError,IndexError,ValueError):return None


def ticks(pid):
    identity=process_identity(pid)
    return identity['start_ticks'] if identity else None


def owned_group(record):
    """A new-session group remains owned after its original leader has exited.

    Linux reserves its PGID while members exist. A present leader must still
    match the recorded start time; never signal a reused PID or another session.
    Zombies hold no GPU resources and cannot be killed again.
    """
    pid=record['pid'];leader=process_identity(pid)
    if leader and (leader['start_ticks']!=record['start_ticks'] or leader['pgid']!=pid or leader['sid']!=pid):
        raise ValueError('owned command leader identity changed')
    members=[]
    for entry in Path('/proc').glob('[0-9]*'):
        row=process_identity(entry.name)
        if not row or row['pgid']!=pid or row['state'] in ('Z','X'):continue
        if row['sid']!=pid or int(row['start_ticks'])<int(record['start_ticks']):
            raise ValueError('owned command group identity changed')
        members.append(row)
    return sorted(members,key=lambda row:row['pid'])


def signal_owned_group(record,sig):
    members=owned_group(record)
    if members:
        try:os.killpg(record['pid'],sig)
        except ProcessLookupError:pass
    return members


def advance(process,record,cancel=False):
    """Terminal means the root has exited AND its owned group has no live member."""
    code=process.poll()
    try:
        if cancel:
            first=record.get('cancel_requested_at') is None
            if first:record['cancel_requested_at']=time.time()
            if code is None and (first or time.time()-record['cancel_requested_at']>10):
                sig=signal.SIGTERM if first else signal.SIGKILL
                signal_owned_group(record,sig);record['last_cancel_signal']=sig.name
        if code is None:return False
        record['root_exit_code']=code
        members=owned_group(record)
        if members:
            # The parent can exit successfully on TERM before its ranks exit.
            # Do not drop this command and thereby lose the remaining group.
            record['group_cleanup_pending']=True
            record['remaining_group_members']=members
            signal_owned_group(record,signal.SIGKILL)
            return False
    except ValueError as exc:
        record.update(status='FAILED',exit_code=-999,reason=str(exc),ownership_verified=False,finished_at=time.time())
        return True
    record.update(status='COMPLETED' if code==0 else 'FAILED',exit_code=code,
                  group_cleanup_pending=False,remaining_group_members=[],owned_group_released=True,finished_at=time.time())
    return True


class Adopted:
    def __init__(self,pid,start):self.pid,self.start=pid,start
    def poll(self):
        row=process_identity(self.pid)
        return None if row and row['start_ticks']==self.start and row['state'] not in ('Z','X') else -999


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
    stopping=False
    def request_stop(signum,frame):
        nonlocal stopping
        stopping=True
    signal.signal(signal.SIGTERM,request_stop);signal.signal(signal.SIGINT,request_stop)
    try:
        while active or not stopping:
            stopping=stopping or (a.directory/'stop_worker').exists()
            for request in ([] if stopping else sorted(a.directory.glob('command-*.json'))):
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
                before=json.dumps(record,sort_keys=True)
                done=advance(process,record,stopping or (a.directory/(key+'.cancel')).exists())
                if before!=json.dumps(record,sort_keys=True):write(a.directory/(key+'.status.json'),record)
                if done:log.close();del active[key]
            time.sleep(.2)
    finally:
        for key,(process,log,record) in active.items():
            try:signal_owned_group(record,signal.SIGKILL)
            except ValueError:pass
            log.close()
        worker_lock.close()

if __name__=='__main__':main()
