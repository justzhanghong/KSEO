"""外部标准负载报告桥接：独立原件复算、真实三格式与统计确认；不发送推理。"""
from pathlib import Path
import argparse,hashlib,json,os,subprocess,sys,uuid
from html.parser import HTMLParser

def read(p):return json.loads(Path(p).read_text())
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def asset(p):return dict(path=str(Path(p).resolve()),sha256=sha(p))
def checked(a):
 p=Path(a['path']);assert p.is_absolute() and asset(p)==a,'Frozen report asset changed';return p.resolve()
def write(p,v):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);t=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp');t.write_text(json.dumps(v,ensure_ascii=False,indent=2)+'\n');t.replace(p)

def registration(path):
 p=Path(path).resolve();v=read(p);assert v['schema']=='serving_standard_report_registration_v1' and v['workflow'] in ('day0','best')
 assert checked(v['consumer_source'])==Path(__file__).resolve()
 task=read(checked(v['parent_task']));root=Path(v['parent_run']).resolve();assert read(root/'task.json')==task
 assert task['workflow']==v['workflow'] and task['mode']=='measured' and task.get('execution_phase','full')=='full'
 outer=read(checked(v['operator_contract']));assert outer['schema'] in ('selected_standard_operator_v1','standard_operator_v1') and Path(outer['parent_run']).resolve()==root
 assert outer['files']['parent_task']==v['parent_task'] and outer['files']['external_manifest']==v['validator_manifest']
 checked(outer['files']['operator'])
 source=read(checked(v['validator_manifest']));evaluator=Path(source['root']).resolve()
 assert hashlib.sha256(json.dumps(source['files'],sort_keys=True,separators=(',',':')).encode()).hexdigest()==source['source_sha256']==outer['collector_source_sha256']
 for name,h in source['files'].items():
  q=(evaluator/name).resolve();assert q.is_relative_to(evaluator) and sha(q)==h
 stage=Path(v['standard_directory']).resolve()
 allowed={root/'steps/business_acceptance/delivery/standard-load'}
 if task['workflow']=='day0':allowed.add(root/'steps/launch_conclusion_tests/delivery/standard-load')
 assert stage in allowed
 headers=read(checked(v['report_columns']))['headers'];assert [len(h) for h in headers]==[9,8,10]
 return p,v,task,outer,stage,evaluator

def verify_closed(original,independent):
 keys=('schema','kind','role','identity','raw_evidence_valid','protocol_evidence_valid','request_audit_issues','status','passed','thresholds_passed','contract_sha256','auditor_sha256','load_window_seconds','concurrency_target_verified','monitoring_covered','native_accounting','resource_observation','independent_statistics','all_source_attempts_accounted','actual_http_requests','not_dispatched_at_deadline','payload_reuse_policy','evidence','scope')
 assert all(original[k]==independent[k] for k in keys),'Report must reproduce independently audited statistics and physical evidence'
 assert original['requests']['sha256']==independent['requests']['sha256'],'Independent canonical raw rows differ'
 checked(original['requests']);checked(independent['requests'])
 for a in original['evidence']:checked(a)


def window_statistics(receipt):
 rows=[json.loads(s) for s in checked(receipt['requests']).read_text().splitlines() if s.strip()]
 assert len(rows)==receipt['actual_http_requests'] and len({r['id'] for r in rows})==len(rows)
 assert all(r['identity']==receipt['identity'] for r in rows)
 successful=[r for r in rows if r['status']=='success'];window=receipt['load_window_seconds']
 completed=[r for r in successful if r['end_seconds']<=window]
 gpus=len(set(receipt['identity']['gpu_uuids']));assert gpus>0
 inputs=sum(r['input_tokens'] for r in completed);outputs=sum(r['output_tokens'] for r in completed)
 return dict(window_seconds=window,gpu_count=gpus,window_completed_requests=len(completed),late_completed_requests=len(successful)-len(completed),all_successful_requests=len(successful),fixed256_requests=sum(r['output_tokens']==256 for r in successful),fixed768_requests=sum(r['input_tokens']==100000 and r['output_tokens']==768 for r in successful),input_tokens_window=inputs,output_tokens_window=outputs,output_tokens_per_second=outputs/window,total_tokens_per_second=(inputs+outputs)/window,total_tpgs=(inputs+outputs)/(gpus*window))


def snapshot(registration_path,audit_directory):
 p,v,task,outer,stage,evaluator=registration(registration_path)
 audit=stage/'independent/audit.json';control=Path(v['operator_state'])
 if not audit.exists():return dict(status='NOT_READY',points=[],model_requests_sent=0)
 state=read(control);assert state['outer_contract_sha256']==sha(checked(v['operator_contract']))
 assert state.get('standard_contract')==asset(stage/'contract/task.json')
 terminal=control.parent/'independent_audit-process.json'
 if not terminal.exists():return dict(status='WAIT_ORIGINAL_AUDITOR_EXIT',points=[],model_requests_sent=0)
 assert read(terminal)['actual_returncode']==0 and read(control.parent/'execution-process.json')['actual_returncode']==0
 config=read(checked(state['standard_contract']));original=read(audit)
 assert original['kind']=='measured' and original['role']=='evaluator' and original['raw_evidence_valid']
 assert config['workflow']==v['workflow'] and config['mode']=='measured' and config['concurrency']==read(checked(config['files']['business_contract']))['standard']['concurrency'] and config['duration_seconds']>=900
 identity=read(checked(config['files']['identity']));assert original['identity']==identity==state['identity']
 parent_state=read(checked(config['files']['parent_state_snapshot']));selected=parent_state
 for field in config['parent_binding']['runtime_path']:selected=selected[field]
 for k in ('deployment_id','image','effective_config_sha256','gpu_uuids'):assert identity[k]==selected[k]
 for k in ('source_sha256','model_revision'):assert identity[k]==task['inputs'][k]
 assert checked(config['files']['whole_run_auditor_source'])==evaluator/'src/kseo/serving_standard_audit.py'
 key=sha(audit);folder=Path(audit_directory).resolve()/key;receipt=folder/'audit.json';process_record=folder.parent/(key+'-process.json')
 if not receipt.exists():
  assert not folder.exists() and not process_record.exists(),'Incomplete prior report audit: preserve its original process; no automatic duplicate audit'
  folder.parent.mkdir(parents=True,exist_ok=True)
  argv=[sys.executable,'-m','kseo.serving_standard_audit','--config',str(stage/'contract/task.json'),'--run',str(stage/'raw-run'),'--out',str(folder)]
  with (folder.parent/(key+'.log')).open('x') as log:
   child=subprocess.Popen(argv,cwd=evaluator,env={**os.environ,'PYTHONPATH':str(evaluator/'src'),'PYTHONDONTWRITEBYTECODE':'1'},stdout=log,stderr=subprocess.STDOUT)
   started=dict(status='RUNNING',pid=child.pid,argv=argv);write(process_record,started)
   code=child.wait();write(process_record,{**started,'status':'EXITED','actual_returncode':code})
  assert code==0,'Independent standard report audit failed; do not acknowledge or rerun model requests'
 assert read(process_record)['actual_returncode']==0
 independent=read(receipt);verify_closed(original,independent)
 return dict(status='INDEPENDENTLY_VERIFIED',points=[dict(case_id=f"standard-i100000-o768-c{config['concurrency']}",concurrency=config['concurrency'],audit=asset(audit),audit_sha256=key,report_independent_audit=asset(receipt),registration=asset(p),identity=identity,statistics=original['independent_statistics'],window_performance=window_statistics(independent),native_accounting=original['native_accounting'],resource_observation=original['resource_observation'],verdict=original['status'],report_columns=v['report_columns'],raw_directory=str(stage/'raw-run'))],model_requests_sent=0)


def case_anchor(point):
 return point['case_id']+'；证据编号 '+point['audit_sha256'][:16]+'。'

def speed_tables(point):
 headers=read(checked(point['report_columns']))['headers']
 assert [len(h) for h in headers]==[9,8,10]
 stats=point['statistics'];d=stats['statistics'];w=point['window_performance']
 t=d['ttft_seconds'];p=d['tpot_ms'];e=d['e2e_seconds'];scale=lambda n:1000*n if n is not None else None
 concurrency=int(point['case_id'].rsplit('-c',1)[1])
 assert point.get('concurrency',concurrency)==concurrency
 sla='是' if t['mean'] is not None and p['mean'] is not None and t['mean']<10 and p['mean']<50 else '否'
 row0=['100000',concurrency,scale(t['mean']),scale(t['p90']),p['mean'],p['p90'],e['mean'],e['p90'],sla]
 row1=['100000',concurrency,scale(t['p50']),scale(t['p99']),p['p50'],p['p99'],e['p50'],e['p99']]
 ratio=stats['cache_hit_ratio_total'];success=stats['counts'].get('success',0)
 row2=['100000',concurrency,stats['sent'],success,w['fixed256_requests'],stats['sent']-success,f'{100*ratio:.2f}%' if ratio is not None else None,w['output_tokens_per_second'],w['total_tokens_per_second'],w['total_tpgs']]
 return [dict(headers=h,rows=[r]) for h,r in zip(headers,[row0,row1,row2])]

def display(value):
 return '' if value is None else f'{value:.2f}' if isinstance(value,float) else str(value)

def verify_visible_tables(point,markdown,html):
 anchor=case_anchor(point);assert anchor in markdown
 section=markdown.split(anchor,1)[1];found=[]
 for block in section.split('\n\n'):
  lines=[line.strip() for line in block.splitlines() if line.strip()]
  if len(lines)>=3 and all(line.startswith('|') for line in lines):
   found.append([[cell.strip() for cell in line.strip('|').split('|')] for line in lines if not set(line)<=set('|-: ')])
  if len(found)==3:break
 expected=[[[str(x) for x in item['headers']],*[list(map(display,row)) for row in item['rows']]] for item in speed_tables(point)]
 assert found==expected,'Markdown standard table columns or values differ from original audit'
 class Tables(HTMLParser):
  def __init__(self):super().__init__();self.text='';self.seen=False;self.skip=0;self.tables=[];self.current=None;self.row=None;self.cell=None
  def handle_starttag(self,tag,attrs):
   if tag in ('script','style'):self.skip+=1
   if self.seen and not self.skip and len(self.tables)<3:
    if tag=='table':self.current=[]
    elif tag=='tr' and self.current is not None:self.row=[]
    elif tag in ('th','td') and self.row is not None:self.cell=''
  def handle_data(self,data):
   if self.skip:return
   self.text=(self.text+data)[-max(4096,len(anchor)*2):]
   if anchor in self.text:self.seen=True
   if self.cell is not None:self.cell+=data
  def handle_endtag(self,tag):
   if tag in ('script','style'):self.skip-=1
   if self.skip:return
   if tag in ('th','td') and self.cell is not None:self.row.append(self.cell.strip());self.cell=None
   elif tag=='tr' and self.row is not None:self.current.append(self.row);self.row=None
   elif tag=='table' and self.current is not None:self.tables.append(self.current);self.current=None
 parser=Tables();parser.feed(html);assert parser.tables==expected,'HTML standard table columns or values differ from original audit'


def acknowledge(value,report_data,files,ack_path):
 assert value['status']=='INDEPENDENTLY_VERIFIED' and len(value['points'])==1
 point=value['points'][0];assert set(files)=={'md','html','pdf'}
 assert checked(point['audit']) and point['audit']['sha256']==point['audit_sha256']
 for a in [report_data,*files.values()]:checked(a)
 data=read(checked(report_data))['business_current_standard_evidence']
 for key in ('audit_sha256','identity','statistics','window_performance','native_accounting','resource_observation','verdict','report_columns'):assert data[key]==point[key],'Published standard evidence does not match the independent snapshot'
 marker=point['audit_sha256'][:16].encode()
 assert marker in checked(files['md']).read_bytes() and marker in checked(files['html']).read_bytes()
 assert checked(files['pdf']).read_bytes().startswith(b'%PDF-')
 verify_visible_tables(point,checked(files['md']).read_text(),checked(files['html']).read_text())
 receipt=dict(schema='standard_business_report_ack_v1',audit=point['audit'],report_data=report_data,files=files)
 path=Path(ack_path)
 if path.exists():
  old=read(path);assert old['schema']==receipt['schema'] and old['audit']==point['audit'] and set(old['files'])=={'md','html','pdf'}
  for a in [old['report_data'],*old['files'].values()]:checked(a)
  prior=read(checked(old['report_data']))['business_current_standard_evidence']
  for key in ('audit_sha256','identity','statistics','window_performance','native_accounting','resource_observation','verdict','report_columns'):assert prior[key]==point[key]
  assert checked(old['files']['pdf']).read_bytes().startswith(b'%PDF-')
  verify_visible_tables(point,checked(old['files']['md']).read_text(),checked(old['files']['html']).read_text())
  return old
 write(path,receipt)
 return receipt


def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--registration',type=Path,required=True);p.add_argument('--audit-directory',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();assert not a.out.exists();write(a.out,snapshot(a.registration,a.audit_directory))
if __name__=='__main__':main()
