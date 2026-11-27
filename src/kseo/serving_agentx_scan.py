"""Frozen-adapter coarse-to-fine scan; never reuse a valid concurrency point."""
from pathlib import Path
import argparse,copy,hashlib,json,os,subprocess,time
from contextlib import contextmanager
import fcntl
from kseo.serving_curve import next_concurrency,capacity_observation

read=lambda p:json.loads(Path(p).read_text())
sha=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
def write(p,value):Path(p).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def verify_assets(config):
    for asset in [*config['assets'].values(),*config.get('point_assets',{}).values()]:assert sha(asset['path'])==asset['sha256']

def validate(config):
    assert config['schema']=='agentx_scan_v1' and config['mode'] in ('measured','synthetic')
    assert config['duration_seconds']==1200 if config['mode']=='measured' else 0<config['duration_seconds']<=1
    next_concurrency([],initial_step=config['initial_step'])
    assert set(config['adapters'])=={'prepare','collect','finish','audit','report'}
    for adapter in config['adapters'].values():
        assert isinstance(adapter['argv'],list) and adapter['argv'] and all(isinstance(x,str) for x in adapter['argv'])
        assert Path(adapter['cwd']).is_absolute()
    verify_assets(config)
    if config['mode']=='measured':
        assert config['phase']=='best_final_curve' and config['identity']['workflow']=='best'
        assert config['controller_sha256']==sha(Path(__file__))
        assert type(config['gpu_count'])is int and config['gpu_count']>0
        assert config['gpu_count']==len(set(config['identity']['gpu_uuids']))==config['identity']['active_gpu_count']
        selection=read(config['assets']['selection_evidence']['path']);assert selection['role']=='evaluator' and selection['passed']
        assert config['assets']['auditor_source']['sha256']==read(config['assets']['audit_policy']['path'])['auditor_sha256']

def invoke(stage,context,config):
    verify_assets(config);adapter=config['adapters'][stage]
    def expand(value):
        for name,item in context.items():value=value.replace('{'+name+'}',str(item))
        return value
    argv=[expand(x) for x in adapter['argv']];folder=Path(context['point_directory'])/'control'/stage
    if folder.exists():
        assert stage=='report','Non-report adapter cannot run twice for one concurrency'
        retry=1
        while folder.with_name(stage+'-retry-'+str(retry)).exists():retry+=1
        folder=folder.with_name(stage+'-retry-'+str(retry))
    folder.mkdir(parents=True,exist_ok=False)
    with (folder/'execution.log').open('xb')as log:
        p=subprocess.Popen(argv,cwd=adapter['cwd'],env={**os.environ,**adapter.get('env',{}),'PYTHONDONTWRITEBYTECODE':'1'},stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        fields=(Path('/proc')/str(p.pid)/'stat').read_text().rsplit(')',1)[1].split()
        record=dict(stage=stage,argv=argv,pid=p.pid,start_ticks=fields[19],started_wall=time.time(),status='RUNNING');write(folder/'process.json',record)
        code=p.wait();record.update(status='EXITED',actual_returncode=code,finished_wall=time.time());write(folder/'process.json',record)
    return record

def context_for(root,concurrency):
    parent=Path('/proc')/str(os.getpid())/'stat'
    point=root/('c'+str(concurrency));return dict(concurrency=concurrency,case_id='agentx-c'+str(concurrency),point_directory=str(point),point_config=str(point/'point.json'),point_raw=str(point/'raw'),point_audit_contract=str(point/'audit-contract.json'),point_audit=str(point/'independent-audit.json'),report_ack=str(point/'report-ack.json'),controller_pid=os.getpid(),controller_start_ticks=parent.read_text().rsplit(')',1)[1].split()[19])

def verify_point(config,context):
    point=read(context['point_config']);audit=read(context['point_audit']);assert point['concurrency']==context['concurrency'] and point['duration_seconds']==config['duration_seconds'] and point['mode']==config['mode']
    assert point['identity']==config['identity'] and point['case_id']==context['case_id'] and point['gpu_count']==config['gpu_count']
    assert audit['role']=='evaluator' and audit['kind']==config['mode'] and audit['passed']
    assert audit['case_id']==point['case_id'] and audit['identity']==point['identity'] and audit['cache_epoch']==point['cache_epoch']
    assert audit['point_config_sha256']==sha(context['point_config']) and audit['contract_sha256']==sha(context['point_audit_contract'])
    if config['mode']=='measured':
        assert audit['measurement_verified'] is True and audit['raw_evidence_valid'] and audit['model_acceptance'] is False
        assert audit['auditor_sha256']==config['assets']['auditor_source']['sha256']
        assert point['phase']=='best_final_curve' and point['assets']['audit_policy']==config['assets']['audit_policy']
        assert point['assets']['auditor_source']==config['assets']['auditor_source']
        assert point['selection_evidence']==config['assets']['selection_evidence']
        for name,asset in config['point_assets'].items():assert point['assets'][name]==asset
        raw=Path(context['point_raw']).resolve();actual={str(p.relative_to(raw)):sha(p) for p in raw.rglob('*') if p.is_file()};assert actual==audit['raw_files']
    else:assert audit['measurement_verified'] is False
    stats=audit['statistics'];assert stats['concurrency']==context['concurrency'] and stats['gpu_count']==config['gpu_count'] and stats['window_seconds']==config['duration_seconds']
    return audit

def verify_report(context,audit_sha):
    ack=read(context['report_ack']);assert ack['point_audit_sha256']==audit_sha
    assert set(ack['files'])=={'md','html','pdf'}
    for asset in ack['files'].values():assert sha(asset['path'])==asset['sha256']
    return dict(path=context['report_ack'],sha256=sha(context['report_ack']))

@contextmanager
def controller_lock(root):
    with (root/'controller.lock').open('a') as stream:
        fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:yield
        finally:fcntl.flock(stream,fcntl.LOCK_UN)


def scan(config,root,*,runner=invoke,planner=next_concurrency):
    validate(config);root=Path(root).resolve();root.mkdir(parents=True,exist_ok=False);write(root/'task.json',config)
    state=dict(kind=config['mode'],status='RUNNING',phase=config.get('phase'),initial_step=config['initial_step'],duration_seconds=config['duration_seconds'],identity=config['identity'],accepted_points=[],attempted_concurrencies=[],pending_report=None,model_acceptance=False)
    with controller_lock(root):return continue_scan(config,root,state,runner=runner,planner=planner)


def continue_scan(config,root,state,*,runner=invoke,planner=next_concurrency):
    save=lambda:write(root/'state.json',state)
    state['status']='RUNNING';save()
    while True:
        points=[entry['statistics'] for entry in state['accepted_points']]
        plan=planner(points,initial_step=config['initial_step']);state['next_decision']=plan;save();c=plan.get('next_concurrency')
        if c is None:
            state['status']=plan['status'];state['capacity_observation']=capacity_observation(points);save();return state
        assert type(c)is int and c>=4 and c%4==0 and c not in state['attempted_concurrencies']
        if config['mode']=='synthetic':assert len(state['attempted_concurrencies'])<8
        context=context_for(root,c);Path(context['point_directory']).mkdir(exist_ok=False);state['attempted_concurrencies'].append(c);state['current_context']=context;state['point_stage']='PREPARING';save();records={};exception=None
        try:
            records['prepare']=runner('prepare',context,config);assert records['prepare']['actual_returncode']==0
            point=read(context['point_config']);assert point['concurrency']==c and point['duration_seconds']==config['duration_seconds'] and point['identity']==config['identity']
            state['point_stage']='COLLECTING';save();records['collect']=runner('collect',context,config)
        except Exception as exc:exception=dict(type=type(exc).__name__,message=str(exc))
        finally:
            state['point_stage']='FINISHING';save()
            try:records['finish']=runner('finish',context,config)
            except Exception as exc:exception=exception or dict(type=type(exc).__name__,message=str(exc))
            state['adapter_records']=records;state['point_exception']=exception;save()
        if exception or any(records.get(name,{}).get('actual_returncode')!=0 for name in ('prepare','collect','finish')):
            state['status']='TECHNICAL_FAILURE_NO_RETRY';save();return state
        state['point_stage']='AUDITING';save();records['audit']=runner('audit',context,config);state['adapter_records']=records;save()
        if records['audit']['actual_returncode']!=0:
            state['status']='EVIDENCE_FAILURE_NO_RETRY';save();return state
        try:audit=verify_point(config,context)
        except Exception as exc:
            state.update(status='EVIDENCE_FAILURE_NO_RETRY',point_exception=dict(type=type(exc).__name__,message=str(exc)));save();return state
        entry=dict(concurrency=c,point_audit=context['point_audit'],point_audit_sha256=sha(context['point_audit']),statistics=audit['statistics'],cache_epoch=audit['cache_epoch']);state['accepted_points'].append(entry);state['pending_report']=entry;state['point_stage']='REPORTING';save()
        try:
            records['report']=runner('report',context,config);assert records['report']['actual_returncode']==0;entry['report']=verify_report(context,entry['point_audit_sha256'])
        except Exception as exc:
            state.update(status='REPORT_PENDING_NO_NEW_POINT',point_exception=dict(type=type(exc).__name__,message=str(exc)));save();return state
        state['pending_report']=None;state['point_stage']='REPORTED';state['adapter_records']=records;save()


def recover_report(config,root,*,runner=invoke):
    validate(config);root=Path(root).resolve();assert read(root/'task.json')==config;state=read(root/'state.json');assert state['status']=='REPORT_PENDING_NO_NEW_POINT' and state['pending_report'];context=state['current_context'];entry=state['pending_report'];assert sha(entry['point_audit'])==entry['point_audit_sha256'];verify_point(config,context)
    result=runner('report',context,config);assert result['actual_returncode']==0;entry['report']=verify_report(context,entry['point_audit_sha256']);state['accepted_points'][-1]['report']=entry['report'];state['pending_report']=None;state['status']='REPORT_RECOVERED_SCAN_REVIEW_REQUIRED';write(root/'state.json',state);return state


def resume_report(config,root,*,runner=invoke):
    root=Path(root).resolve()
    with controller_lock(root):return recover_report(config,root,runner=runner)


def resume_scan(config,root,*,runner=invoke,planner=next_concurrency):
    """Resume only after every attempted point has an immutable audit+report.

    A crash in prepare/collect/finish/audit is deliberately not retried. Review
    and finish those physical processes separately; no valid C is run again.
    """
    validate(config);root=Path(root).resolve()
    with controller_lock(root):
        assert read(root/'task.json')==config
        state=read(root/'state.json')
        if state['status']=='REPORT_PENDING_NO_NEW_POINT':
            state=recover_report(config,root,runner=runner)
        assert state['status']=='REPORT_RECOVERED_SCAN_REVIEW_REQUIRED' or (state['status']=='RUNNING' and state['point_stage']=='REPORTED')
        assert state['pending_report'] is None
        assert state['attempted_concurrencies']==[p['concurrency'] for p in state['accepted_points']]
        for entry in state['accepted_points']:
            context=context_for(root,entry['concurrency'])
            assert sha(entry['point_audit'])==entry['point_audit_sha256']
            audit=verify_point(config,context)
            assert audit['statistics']==entry['statistics']
            assert verify_report(context,entry['point_audit_sha256'])==entry['report']
        return continue_scan(config,root,state,runner=runner,planner=planner)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);p.add_argument('--out',type=Path,required=True);group=p.add_mutually_exclusive_group();group.add_argument('--resume-report',action='store_true');group.add_argument('--resume',action='store_true');a=p.parse_args();config=read(a.config);assert config['mode']=='measured'
    state=resume_report(config,a.out) if a.resume_report else resume_scan(config,a.out) if a.resume else scan(config,a.out)
    print(json.dumps(state),flush=True)
    return 0 if state['status'] in ('BRACKETED','NO_PASSING_POINT_AT_MINIMUM','REPORT_RECOVERED_SCAN_REVIEW_REQUIRED') else 2
if __name__=='__main__':raise SystemExit(main())
