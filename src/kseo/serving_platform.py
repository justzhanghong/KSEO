"""AIHub owned-allocation lifecycle adapter for the two serving workflows.

All organization-specific URLs, IDs, credentials references and ports are external.
The mailbox executes only argv arrays in this task's explicitly owned allocation.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import uuid

from .aihub import Client,read_token
from .executor import process_start_ticks
from .serving_measure import run_case
from .util import KSEOError,digest,file_digest,read_json,write_json


def validate_acceptance_targets(config,acceptance,expected_input_scope=None):
    """在任何故障注入前，将API与管理地址绑定到本部署拥有的前端。"""
    from urllib.parse import urlsplit
    if expected_input_scope is not None:
        from .serving_execution_policy import validate_api_input_scope
        validate_api_input_scope(acceptance,expected_input_scope)
    front=config['frontend']
    if acceptance['base_url'].rstrip('/')!=front['base_url'].rstrip('/'):
        raise KSEOError('API验收地址不属于本部署')
    if front.get('gateway_config'):
        gateway=front['gateway_config']['router']['gateway'];admin=urlsplit(acceptance['gateway_admin_url'])
        allowed={'127.0.0.1','localhost',gateway.get('external_host')}
        if admin.scheme!='http' or admin.hostname not in allowed or admin.port!=gateway['port']:
            raise KSEOError('故障注入管理地址不属于本部署网关')


def provider_release_scope(pool_keys,hardware):
    """一次GPU查询只能证明本节点释放，不能冒充其他provider的查询。"""
    prefix=hardware['hostname']+':'
    local=sorted(key for key in pool_keys if key.startswith(prefix))
    available={prefix+line.split(',')[2].strip() for line in hardware['nvidia_smi']['stdout'].splitlines() if line.strip()}
    if not local or not set(local)<=available:raise KSEOError('释放查询节点与冻结资源池不符')
    return local,sorted(set(pool_keys)-set(local))


class Platform:
    def __init__(self,config):
        self.config=config
        self.root=Path(os.environ['KSEO_RUN_DIR']).resolve()
        self.stage=Path(os.environ['KSEO_STAGE_DIR']).resolve()
        self.identity=read_json(Path(os.environ['KSEO_IDENTITY_PATH']))
        self.task=read_json(Path(os.environ['KSEO_SERVING_CONTRACT']))
        self.resources=config.get('resources',self.task['resources'])
        if not set(self.resources['keys'])<=set(self.task['resources']['keys']):raise KSEOError('candidate GPUs outside frozen resource pool')
        self.client=Client(config['aihub']['url'],read_token(config['aihub']['token_file']))
        self.allocation=read_json(Path(config['allocation_ledger']))
        if self.allocation['owner']!=config['allocation_owner'] or self.allocation['training_id']!=config['allocation_id']:raise KSEOError('allocation ledger is not the frozen provider')
        self.client.assert_owned(self.allocation)
        self.mailbox=Path(config['mailbox']);self.worker=read_json(self.mailbox/'worker.json')
        if self.worker['owner']!=config['worker_owner']:raise KSEOError('allocation worker owner mismatch')
        self.registry=self.root/'platform_state.json'
        self.state=read_json(self.registry) if self.registry.exists() else dict(deployments=[])

    def save(self):write_json(self.registry,self.state)

    def emit(self,passed,**extra):
        result=dict(kind='measured',identity=self.identity,passed=bool(passed),accuracy_status='not_evaluated',**extra)
        write_json(Path(os.environ['KSEO_RESULT_PATH']),result)
        return result

    def queue(self,key,argv,env=None):
        request=self.mailbox/('command-'+key+'.json')
        if request.exists():raise KSEOError('refusing to overwrite allocation command')
        write_json(request,dict(owner=self.worker['owner'],argv=argv,env=env or {},cwd=str(self.stage)))
        return request.stem

    def cancel(self,key,timeout=90):
        request=self.mailbox/(key+'.json')
        if not request.exists() or read_json(request).get('owner')!=self.worker['owner']:raise KSEOError('cannot cancel unknown/foreign command')
        (self.mailbox/(key+'.cancel')).touch()
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            path=self.mailbox/(key+'.status.json')
            if path.exists() and read_json(path)['status'] in ('COMPLETED','FAILED','REJECTED'):return
            time.sleep(.5)
        raise KSEOError('owned allocation command did not stop')

    def wait_json(self,key,timeout=300):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            path=self.mailbox/(key+'.status.json')
            if path.exists():
                status=read_json(path)
                if status['status']=='COMPLETED':return status
                if status['status'] in ('FAILED','REJECTED'):raise KSEOError('allocation command failed; see owned mailbox logs')
            time.sleep(.5)
        raise KSEOError('allocation command observation timeout')

    def alive(self,record):
        if process_start_ticks(record['pid'])!=record['start_ticks']:return False
        try:return digest([x.decode() for x in Path('/proc/'+str(record['pid'])+'/cmdline').read_bytes().split(b'\0') if x])==record['argv_sha256']
        except OSError:return False

    def local_start(self,name,argv,env,port):
        probe=socket.socket()
        try:probe.bind(('0.0.0.0',port))
        except OSError:raise KSEOError('requested service port is already owned elsewhere') from None
        finally:probe.close()
        path=self.stage/(name+'.log')
        with path.open('ab') as stream:
            process=subprocess.Popen(argv,cwd=str(self.stage),env={**os.environ,**env},stdout=stream,stderr=subprocess.STDOUT,start_new_session=True,stdin=subprocess.DEVNULL)
        return dict(name=name,pid=process.pid,start_ticks=process_start_ticks(process.pid),port=port,log=str(path),argv_sha256=digest(argv))

    def stop_deployment(self,deployment):
        if deployment.get('stopped'):return
        for local in reversed(deployment.get('local_processes',[])):
            if self.alive(local):
                if local.get('name')=='gateway':os.kill(local['pid'],signal.SIGCONT)
                os.killpg(local['pid'],signal.SIGTERM)
        if deployment.get('model_command'):self.cancel(deployment['model_command'])
        deployment['stopped']=True;deployment['stopped_at']=time.time();self.save()

    def stop_all(self):
        for record in self.state.get('observations',[]):
            if record.get('stopped'):continue
            directory=Path(record['directory']);(directory/'stop.request').touch()
            try:self.wait_json(record['key'],timeout=120)
            except KSEOError:self.cancel(record['key'],timeout=120)
            record['stopped']=True;self.save()
        for deployment in self.state['deployments']:self.stop_deployment(deployment)

    def health(self,url,*,timeout=3):
        try:
            with urllib.request.urlopen(url,timeout=timeout) as response:return response.status==200
        except Exception:return False

    def backend_ready(self):
        backend=self.config['backend']
        return all(self.health(url) for url in backend.get('health_urls',[backend['health_url']]))

    def preflight(self):
        if self.config.get('benchmark_cache_start'):
            from .serving_cache_start import frozen_parent_group
            frozen_parent_group(self.config, self.task)
        validate_acceptance_targets(self.config,read_json(Path(self.config['api_acceptance_config'])),expected_input_scope=self.task.get('execution_phase','full'))
        actual=self.client.assert_owned(self.allocation)
        if actual['status']!=2:raise KSEOError('AIHub allocation is not running')
        if actual['image']!=self.task['inputs']['image']:raise KSEOError('AIHub image differs from frozen digest')
        write_json(self.stage/'inventory.json',self.client.inventory())
        write_json(self.stage/'allocation.json',actual)
        hardware=read_json(Path(self.config['hardware_manifest']))
        available={hardware['hostname']+':'+line.split(',')[2].strip() for line in hardware['nvidia_smi']['stdout'].splitlines()}
        if not set(self.resources['keys'])<=available:raise KSEOError('frozen GPU identities do not belong to this hardware snapshot')
        model=read_json(Path(self.config['model_manifest']))
        index=read_json(Path(model['resolved_path'])/'model.safetensors.index.json')
        names={row['path'] for row in model['files']}
        if not set(index['weight_map'].values())<=names:raise KSEOError('missing model shards')
        if file_digest(Path(self.config['model_manifest']))!=self.task['inputs']['model_revision']:raise KSEOError('model identity mismatch')
        for row in model['files']:
            path=Path(model['resolved_path'])/row['path']
            if not path.is_file() or path.stat().st_size!=row['bytes']:raise KSEOError('model file size mismatch')
        verification=self.stage/'model_files_verified.json'
        verification_argv=self.config['model_verify_argv']+['--manifest',self.config['model_manifest'],'--out',str(verification)]
        if self.config.get('runtime_patch_manifest'):verification_argv+=['--runtime-patch-manifest',self.config['runtime_patch_manifest']]
        if self.config.get('runtime_overlay_manifest'):
            overlay=read_json(Path(self.config['runtime_overlay_manifest']))
            if overlay.get('integrity_manifest'):
                inventory=Path(overlay['integrity_manifest'])
                if file_digest(inventory)!=overlay['integrity_manifest_sha256']:raise KSEOError('runtime inventory identity drift')
                verification_argv+=['--runtime-inventory',str(inventory)]
        from .serving_verification import verification_request, wait_verification
        key=verification_request(self.mailbox,self.worker,self.stage,verification_argv,self.config['backend']['env'],self.queue)
        wait_verification(self.mailbox,key,self.worker,self.stage,
            observation_seconds=self.config.get('model_verification_observation_seconds',1800),
            timeout_seconds=self.config.get('model_verification_timeout_seconds'))
        if read_json(verification).get('passed') is not True:raise KSEOError('model full-file SHA256 verification failed')

        return self.emit(True,checks=dict(all_accessible_clusters_discovered=True,hardware_identity=True,model_shards_present=True),runtime=dict(allocation_id=self.allocation['training_id'],active_gpu_count=self.resources['gpu_count'],allocated_gpu_count=actual['sku_cnt']*actual['instances']))

    def deploy(self,*,reproduction=False):
        validate_acceptance_targets(self.config,read_json(Path(self.config['api_acceptance_config'])),expected_input_scope=self.task.get('execution_phase','full'))
        self.stop_all()
        identifier=uuid.uuid4().hex
        backend=self.config['backend'];front=self.config['frontend']
        patch_sha=file_digest(Path(self.config['runtime_patch_manifest'])) if self.config.get('runtime_patch_manifest') else None
        overlay_sha=file_digest(Path(self.config['runtime_overlay_manifest'])) if self.config.get('runtime_overlay_manifest') else None
        effective=digest(dict(backend=backend,frontend=front,runtime_patch_sha256=patch_sha,runtime_overlay_sha256=overlay_sha))
        deployment=dict(id=identifier,model_command=None,local_processes=[],stopped=False,created_at=time.time(),effective_config_sha256=effective)
        self.state['deployments'].append(deployment);self.save()
        model_command=self.queue('model-'+identifier,backend['argv'],backend['env']);deployment['model_command']=model_command;self.save()
        deadline=time.monotonic()+backend.get('startup_timeout_seconds',1800)
        while not self.backend_ready():
            status=self.mailbox/(model_command+'.status.json')
            if status.exists() and read_json(status)['status'] in ('FAILED','COMPLETED','REJECTED'):raise KSEOError('model process exited before readiness')
            if time.monotonic()>deadline:raise KSEOError('model readiness timeout')
            time.sleep(1)
        deployment_dir=self.stage/('deployment-'+identifier);deployment_dir.mkdir(parents=True,exist_ok=True)
        variables={'{deployment_dir}':str(deployment_dir),'{run_dir}':str(self.root)}
        def expand(value):
            for key,replacement in variables.items():value=value.replace(key,replacement)
            return value
        def expand_tree(value):
            if isinstance(value,str):return expand(value)
            if isinstance(value,list):return [expand_tree(item) for item in value]
            if isinstance(value,dict):return {key:expand_tree(item) for key,item in value.items()}
            return value
        for name,value in front.get('configs',{}).items():
            if Path(name).name!=name:raise KSEOError('frontend configuration name must be a basename')
            write_json(deployment_dir/name,expand_tree(value))
        if front.get('gateway_config'):
            gateway_dir=deployment_dir/'gateway/config';gateway_dir.mkdir(parents=True,exist_ok=True)
            write_json(gateway_dir/'router.yaml',front['gateway_config']['router'])
            write_json(gateway_dir/'backends.yaml',front['gateway_config']['backends'])
        if front.get('api_config'):
            api=dict(front['api_config']);api['log']=str(deployment_dir/'api_requests.jsonl')
            write_json(deployment_dir/'api_config.json',api)
        for component in front['components']:
            record=self.local_start(component['name'],[expand(x) for x in component['argv']],{k:expand(v) for k,v in component['env'].items()},component['port']);deployment['local_processes'].append(record);self.save()
        deadline=time.monotonic()+120
        while not self.health(front['base_url'].rstrip('/')+'/v1/models') or not self.health(front['base_url'].rstrip('/')+'/metrics'):
            if time.monotonic()>deadline:raise KSEOError('frontend readiness timeout')
            if not all(self.alive(p) for p in deployment['local_processes']):raise KSEOError('frontend process exited')
            time.sleep(.5)
        runtime=dict(deployment_id=identifier,endpoint=front['base_url'].rstrip('/')+'/v1/completions',image=self.task['inputs']['image'],gpu_uuids=self.resources['keys'],effective_config_sha256=effective,active_gpu_count=self.resources['gpu_count'],allocation_id=self.allocation['training_id'],runtime_patch_sha256=patch_sha,runtime_overlay_sha256=overlay_sha)
        deployment['runtime']=runtime;self.save()
        if not reproduction:return self.emit(True,runtime=runtime)
        manifest_path=Path(self.task['dataset_manifest']);manifest=read_json(manifest_path)
        case=next(c for c in manifest['cases'] if c['capability']=='SUPPORTED' and c['body_tokens']==1024 and c['concurrency']==1 and c['shared_prefix_ratio']==0)
        independent_id='evaluator-'+uuid.uuid4().hex
        independent_identity={**self.identity,'run_id':independent_id,'parent_run_id':self.identity['run_id'],'role':'evaluator'}
        write_json(self.stage/'reproduction_identity.json',independent_identity)
        api_out=self.stage/'reproduction-api';api_out.mkdir(exist_ok=True)
        environment={**os.environ,'PYTHONPATH':str(Path(__file__).resolve().parents[1]),'KSEO_IDENTITY_PATH':str(self.stage/'reproduction_identity.json'),'KSEO_RESULT_PATH':str(api_out/'result.json')}
        with (api_out/'execution.log').open('wb') as log:
            check=subprocess.run([sys.executable,'-m','kseo.serving_acceptance','--config',self.config['api_acceptance_config'],'--out',str(api_out)],env=environment,cwd=str(self.stage),stdout=log,stderr=subprocess.STDOUT,timeout=3600)
        if check.returncode!=0:raise KSEOError('independent redeployment API acceptance failed')
        out=self.stage/'reproduction-case'
        cold_details={}
        if self.task.get('workflow')=='best':
            from .serving_reproduction import run_cold_reproduction
            result,cold_details=run_cold_reproduction(self,case,manifest_path,runtime,independent_identity)
        else:
            result=run_case(case,manifest_path.parent,out,runtime['endpoint'],gpu_count=self.resources['gpu_count'],identity=dict(run_id=independent_id,trial_id='independent-reproduction',deployment_id=identifier),metrics_url=runtime['endpoint'].rsplit('/v1/',1)[0]+'/metrics')
        return self.emit(result['passed'],role='evaluator',runtime=runtime,reproduction=dict(independent_run_id=independent_id,case_id=case['id'],directory='reproduction-case',raw_sha256=result['raw_sha256'],api_directory='reproduction-api',**cold_details))

    def observe_start(self):
        deployment=next(d for d in reversed(self.state['deployments']) if not d.get('stopped'))
        phase=os.environ['KSEO_OBSERVATION_PHASE'];identifier=uuid.uuid4().hex
        directory=self.stage/'observation';directory.mkdir(exist_ok=True)
        devices=','.join(k.split(':',1)[1] for k in self.resources['keys'])
        argv=self.config['observer_argv']+['--out',str(directory),'--stop-file',str(directory/'stop.request'),'--devices',devices,'--model-log',str(self.mailbox/(deployment['model_command']+'.log'))]
        key=self.queue('observe-'+identifier,argv,self.config['backend']['env'])
        record=dict(phase=phase,key=key,directory=str(directory),stopped=False)
        self.state.setdefault('observations',[]).append(record);self.save()
        deadline=time.monotonic()+120
        while not (directory/'ready.json').exists():
            status=self.mailbox/(key+'.status.json')
            if status.exists() and read_json(status)['status'] in ('FAILED','COMPLETED'):raise KSEOError('GPU observer exited before first sample')
            if time.monotonic()>deadline:raise KSEOError('GPU observer did not become ready')
            time.sleep(.2)
        return self.emit(True,runtime=record)

    def observe_stop(self):
        phase=os.environ['KSEO_OBSERVATION_PHASE']
        observation=next(r for r in reversed(self.state['observations']) if r['phase']==phase and not r['stopped'])
        directory=Path(observation['directory']);(directory/'stop.request').touch()
        self.wait_json(observation['key'],timeout=120)
        summary=read_json(directory/'summary.json');observation['stopped']=True;observation['summary']=summary;self.save()
        return self.emit(summary['passed'],observation=summary,runtime=observation)

    def cleanup(self):
        self.stop_all()
        deadline=time.monotonic()+120
        while any(self.alive(p) for d in self.state['deployments'] for p in d.get('local_processes',[])):
            if time.monotonic()>deadline:raise KSEOError('owned frontend process remains after cleanup')
            time.sleep(.2)
        backend=self.config['backend']
        if any(self.health(url) for url in backend.get('health_urls',[backend['health_url']])):raise KSEOError('backend is still serving after cleanup')
        release_verification=None
        if self.config.get('release_verify_argv'):
            batch=uuid.uuid4().hex;queries=[];deadline=time.monotonic()+self.config.get('release_timeout_seconds',120)
            while True:
                path=self.stage/('gpu_release-'+batch+'-'+str(len(queries)+1)+'.json')
                key=self.queue('verify-release-'+uuid.uuid4().hex,self.config['release_verify_argv']+['--out',str(path)],self.config['backend']['env'])
                self.wait_json(key,timeout=180)
                hardware=read_json(path);apps=hardware['compute_apps']
                if apps['returncode']!=0:raise KSEOError('GPU release query failed')
                local_keys,other_keys=provider_release_scope(self.task['resources']['keys'],hardware)
                active={k.split(':',1)[1] for k in local_keys}
                processes=[line for line in apps['stdout'].splitlines() if line.strip() and line.split(',')[0].strip() in active]
                queries.append(dict(path=str(path),sha256=file_digest(path),active_gpu_compute_processes=len(processes)))
                write_json(self.stage/('gpu_release_poll-'+batch+'.json'),dict(passed=not processes,queries=queries,scope='read-only polling; all observations retained'))
                if not processes:break
                if time.monotonic()>=deadline:raise KSEOError('active GPU still has compute processes after cleanup; read-only observations retained')
                time.sleep(.5)
            release_verification=dict(path=str(path),sha256=file_digest(path),queries=queries,queried_pool_gpu_count=len(active),queried_gpu_keys=local_keys,scope='provider_node',other_provider_gpu_keys=other_keys,active_gpu_compute_processes=0)
        release=self.config.get('release_allocation_on_cleanup',True)
        if not release and not self.config.get('allocation_retention_reason'):raise KSEOError('保留分配必须明确后续资源交接原因')
        if release:
            self.client.stop(Path(self.config['allocation_ledger']),self.allocation['owner'])
        return self.emit(True,checks=dict(owned_services_stopped=True),runtime=dict(gpu_release_verification=release_verification,allocation_retained=not release,retention_reason=self.config.get('allocation_retention_reason')))

    def resume_health(self):
        deployment=next((d for d in reversed(self.state['deployments']) if not d.get('stopped')),None)
        if not deployment or not self.backend_ready() or not all(self.alive(p) for p in deployment['local_processes']):raise KSEOError('paused service state lost; start a new formal round, retaining previous raw')
        return self.emit(True,runtime=deployment['runtime'])

    def cache_start(self):
        from .serving_cache_start import restart_point
        return restart_point(self, os.environ.get('KSEO_CACHE_POINT'))


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--stage',choices=('preflight','deploy','reproduce','cleanup','resume_health','observe_start','observe_stop','cache_start'));a=p.parse_args()
    platform=Platform(read_json(a.config));stage=a.stage or os.environ['KSEO_SERVING_STAGE']
    if stage=='reproduce':platform.deploy(reproduction=True)
    elif stage=='deploy':platform.deploy()
    else:getattr(platform,stage)()

if __name__=='__main__':main()
