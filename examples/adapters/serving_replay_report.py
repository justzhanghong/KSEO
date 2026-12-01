"""三小时回放报告桥接：独立重读原件，核对真实三格式后确认；不发送推理。"""
from pathlib import Path
import argparse,hashlib,json,math,os,subprocess,sys,uuid
from bisect import bisect_right
from collections import Counter
from html.parser import HTMLParser
from kseo.serving_business import context_error_body_verified

REPLAY_DISTRIBUTIONS = 'actual_usage_16k_v1'
TOKEN_BIN_WIDTH = 16 * 1024
TTFT_EDGES_MS = (100, 250, 500, 1000, 2000, 5000, 10000, 20000, 30000, 60000)
TPOT_EDGES_MS = (5, 10, 20, 30, 40, 50, 75, 100, 150, 200)
DISTRIBUTION_SCOPE = (
    '分布基于回放窗口内发送、经审计确认有真实后端用量的成功请求，含窗口后排空完成的请求。'
    '输入和输出各以 16K（16,384 token）分桶，所有区间左闭右开。'
    'TPOT 只统计输出至少 2 token 的请求。实际命中率使用后端缓存读 token，'
    '理论命中率使用同会话相邻两条成功请求的最长公共输入前缀。两者均以同一批请求的总输入 token 为分母。'
)

def read(p):return json.loads(Path(p).read_text())
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def digest(v):return hashlib.sha256(json.dumps(v,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
def asset(p):return dict(path=str(Path(p).resolve()),sha256=sha(p))
def checked(a):
 p=Path(a['path']);assert p.is_absolute() and asset(p)==a,'Frozen replay report asset changed';return p.resolve()
def write(p,v):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);q=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp');q.write_text(json.dumps(v,ensure_ascii=False,indent=2)+'\n');q.replace(p)

def registration(path):
 p=Path(path).resolve();v=read(p);assert v['schema']=='serving_replay_report_registration_v1' and v['workflow'] in ('day0','best')
 assert checked(v['consumer_source'])==Path(__file__).resolve()
 task=read(checked(v['parent_task']));root=Path(v['parent_run']).resolve();assert read(root/'task.json')==task
 assert task['workflow']==v['workflow'] and task['mode']=='measured' and task.get('execution_phase','full')=='full'
 outer=read(checked(v['operator_contract']));assert outer['schema']=='selected_replay_operator_v1' and Path(outer['parent_run']).resolve()==root
 assert outer['files']['parent_task']==v['parent_task'] and outer['files']['external_manifest']==v['validator_manifest']
 assert outer['files']['report_consumer']==v['consumer_source'];checked(outer['files']['operator'])
 source=read(checked(v['validator_manifest']));evaluator=Path(source['root']).resolve()
 assert digest(source['files'])==source['source_sha256']==outer['collector_source_sha256']
 for name,h in source['files'].items():
  q=(evaluator/name).resolve();assert q.is_relative_to(evaluator) and sha(q)==h
 stage=Path(v['replay_directory']).resolve();assert stage==Path(outer['replay_directory']).resolve()
 assert stage in {root/'steps/business_acceptance/delivery/replay',root/'steps/launch_conclusion_tests/delivery/replay'}
 assert [len(h) for h in read(checked(v['report_columns']))['headers']]==[9,8,10]
 return p,v,task,outer,stage,evaluator

def verify_closed(original,fresh,original_directory,fresh_directory,run):
 assert original==fresh,'Independent replay report audit differs from original whole-run audit'
 assert {a['path'] for a in original['evidence']}=={'requests.jsonl','source_evidence.json'}
 for folder in (original_directory,fresh_directory):
  for a in original['evidence']:assert sha(folder/a['path'])==a['sha256']
  proof=read(folder/'source_evidence.json');assert Path(proof['run']).resolve()==run.resolve()
  checked(proof['contract'])
  for name,h in proof['files'].items():
   p=(run/name).resolve();assert p.is_relative_to(run.resolve()) and sha(p)==h,'Replay original evidence changed'
 assert sha(original_directory/'requests.jsonl')==sha(fresh_directory/'requests.jsonl')==original['requests']['sha256']

def snapshot(registration_path,audit_directory):
 p,v,task,outer,stage,evaluator=registration(registration_path);original_path=stage/'independent/audit.json'
 if not original_path.exists():return dict(status='NOT_READY',points=[],model_requests_sent=0)
 state=read(v['operator_state']);assert state['outer_contract_sha256']==sha(checked(v['operator_contract']))
 assert state.get('replay_contract')==asset(stage/'contract/task.json')
 for label in ('execution','independent_audit'):
  terminal=Path(v['operator_state']).parent/(label+'-process.json')
  if not terminal.exists():return dict(status='WAIT_ORIGINAL_AUDITOR_EXIT',points=[],model_requests_sent=0)
  assert read(terminal)['actual_returncode']==0
 config=read(checked(state['replay_contract']));original=read(original_path);identity=read(checked(config['files']['identity']))
 assert config['schema']=='service_replay_load_v1' and config['workflow']==v['workflow'] and config['mode']=='measured' and config['concurrency']==read(checked(config['files']['business_contract']))['replay']['concurrency'] and config['duration_seconds']==10800
 assert config['files']['parent_task']==v['parent_task'] and original['identity']==identity==state['identity']
 assert original['schema']=='replay_whole_run_audit_v1' and original['kind']=='measured' and original['role']=='evaluator' and original['raw_evidence_valid']
 assert original['contract_sha256']==digest(config) and original['auditor_sha256']==config['files']['whole_run_auditor_source']['sha256']
 assert checked(config['files']['whole_run_auditor_source'])==evaluator/'src/kseo/serving_replay_audit.py'
 parent=read(checked(config['files']['parent_state_snapshot']));runtime=parent
 for field in config['parent_binding']['runtime_path']:runtime=runtime[field]
 for k in ('deployment_id','image','effective_config_sha256','gpu_uuids'):assert identity[k]==runtime[k]
 for k in ('source_sha256','model_revision'):assert identity[k]==task['inputs'][k]
 parent_run_id=parent
 for field in config['parent_binding']['run_id_path']:parent_run_id=parent_run_id[field]
 assert identity['workflow']==v['workflow'] and identity['parent_run_id']==parent_run_id
 key=sha(original_path);folder=Path(audit_directory).resolve()/key;receipt=folder/'audit.json';process_record=folder.parent/(key+'-process.json')
 if not receipt.exists():
  assert not folder.exists() and not process_record.exists(),'Preserve incomplete report audit; do not repeat model requests'
  folder.parent.mkdir(parents=True,exist_ok=True)
  argv=[sys.executable,'-m','kseo.serving_replay_audit','--config',str(stage/'contract/task.json'),'--run',str(stage/'raw-run'),'--out',str(folder)]
  with (folder.parent/(key+'.log')).open('x') as log:
   child=subprocess.Popen(argv,cwd=evaluator,env={**os.environ,'PYTHONPATH':str(evaluator/'src'),'PYTHONDONTWRITEBYTECODE':'1'},stdout=log,stderr=subprocess.STDOUT)
   record=dict(status='RUNNING',pid=child.pid,argv=argv);write(process_record,record);code=child.wait();write(process_record,{**record,'status':'EXITED','actual_returncode':code})
  assert code==0,'Replay report raw audit failed; preserve data and recover reports only'
 assert read(process_record)['actual_returncode']==0
 fresh=read(receipt);verify_closed(original,fresh,original_path.parent,folder,stage/'raw-run')
 source=read(checked(config['files']['source_manifest']))
 point=dict(native_context_tokens=read(checked(config['files']['business_contract']))['standard']['context_tokens'],case_id=f"replay-c{config['concurrency']}-3h",audit=asset(original_path),audit_sha256=key,report_independent_audit=asset(receipt),registration=asset(p),identity=identity,
            statistics=original['independent_statistics'],schedule=original['schedule'],native_accounting=original['native_accounting'],resource_observation=original['resource_observation'],verdict=original['replay_verdict'],canonical_requests=asset(original_path.parent/'requests.jsonl'),report_columns=v['report_columns'],source_cutoff_utc=source['source_cutoff_utc'],data_requests=original['schedule']['planned'])
 if v['workflow']=='day0':
  point['replay_distributions']=REPLAY_DISTRIBUTIONS
 return dict(status='INDEPENDENTLY_VERIFIED',points=[point],model_requests_sent=0)

def distribution(values):
 a=sorted(values)
 if not a:return dict(mean=None,p50=None,p90=None,p99=None)
 def q(p):x=(len(a)-1)*p;lo=math.floor(x);hi=math.ceil(x);return a[lo]+(a[hi]-a[lo])*(x-lo)
 return dict(mean=math.fsum(a)/len(a),p50=q(.5),p90=q(.9),p99=q(.99))

def exempt_context_rejection(row,context):
 return (row.get('status')=='context_rejected' and type(context) is int and context>0
  and type(row.get('input_tokens')) is int and row['input_tokens']>0 and row.get('tokenizer_verified') is True
  and type(row.get('output_budget')) is int and row['output_budget']>0
  and row['input_tokens']+row['output_budget']>context and context_error_body_verified(row))

def canonical_rows(point):
 rows=[json.loads(line) for line in checked(point['canonical_requests']).read_text().splitlines() if line.strip()]
 assert len(rows)==point['schedule']['attempted'] and len({r['id'] for r in rows})==len(rows) and all(r['identity']==point['identity'] for r in rows)
 context=point['native_context_tokens'];assert type(context) is int and context>0
 assert sum(exempt_context_rejection(row,context) for row in rows)==(point['statistics'] or {}).get('expected_context_rejections',0),'Only byte-verified original-budget context refusals may be exempted'
 return rows

def speed_tables(point, rows=None):
 if rows is None: rows=canonical_rows(point)
 headers=read(checked(point['report_columns']))['headers'];assert [len(h) for h in headers]==[9,8,10]
 concurrency=int(point['case_id'].split('-c',1)[1].split('-',1)[0])
 buckets=[[],[],[],[],[],[]];edges=(8192,32768,65536,131072,262144)
 for row in rows:
  if type(row.get('input_tokens')) is int:buckets[sum(row['input_tokens']>=e for e in edges)].append(row)
 groups=[('全部长度',rows),*zip(('<8K','8–32K','32–64K','64–128K','128–256K','≥256K'),buckets)]
 unknown=[r for r in rows if type(r.get('input_tokens')) is not int]
 if unknown:groups.append(('未知长度',unknown))
 columns=[[],[],[]];window=point['schedule']['load_window_seconds'];gpus=len(set(point['identity']['gpu_uuids']))
 early=point['schedule'].get('completion_reason')=='all_requests_completed'
 assert gpus>0 and (0<window<10800 if early else math.isclose(window,10800,rel_tol=0,abs_tol=1e-6))
 for label,group in groups:
  good=[r for r in group if r['status']=='success'];done=[r for r in good if r['end_seconds']<=window]
  tt=distribution([r['ttft_seconds']*1000 for r in good]);tp=distribution([(r['e2e_seconds']-r['ttft_seconds'])*1000/(r['output_tokens']-1) for r in good if r['output_tokens']>1]);ee=distribution([r['e2e_seconds'] for r in good]);quant=len(good)>=100
  mean_sla='' if tt['mean'] is None or tp['mean'] is None else '是' if tt['mean']<=10000 and tp['mean']<=50 else '否'
  columns[0].append([label,concurrency,tt['mean'],tt['p90'] if quant else None,tp['mean'],tp['p90'] if quant else None,ee['mean'],ee['p90'] if quant else None,mean_sla])
  columns[1].append([label,concurrency,tt['p50'] if quant else None,tt['p99'] if quant else None,tp['p50'] if quant else None,tp['p99'] if quant else None,ee['p50'] if quant else None,ee['p99'] if quant else None])
  inputs=sum(r['input_tokens'] for r in good);cache=sum(r['cache_read_tokens'] for r in good);out=sum(r['output_tokens'] for r in done);total=out+sum(r['input_tokens'] for r in done)
  columns[2].append([label,concurrency,len(group),len(good),sum(r['output_tokens']==256 for r in good),len(group)-len(good)-sum(exempt_context_rejection(row,point['native_context_tokens']) for row in group),f'{100*cache/inputs:.2f}%' if inputs else None,out/window,total/window,total/window/gpus])
 return [dict(headers=h,rows=r) for h,r in zip(headers,columns)]

def histogram(label, values, edges):
    counts = Counter(bisect_right(edges, value) for value in values)
    bounds = (0, *edges)
    rows = []
    for index, lower in enumerate(bounds):
        upper = edges[index] if index < len(edges) else None
        interval = f'[{lower}, {upper})' if upper is not None else f'≥{lower}'
        count = counts[index]
        rows.append([interval, count, 100 * count / len(values) if values else None])
    return dict(headers=[label, '请求数', '占比（%）'], rows=rows)


def replay_distribution_tables(rows, window):
    successful = [row for row in rows if row['status'] == 'success']
    input_lengths = [row['input_tokens'] for row in successful]
    output_lengths = [row['output_tokens'] for row in successful]
    ttft_ms = [row['ttft_seconds'] * 1000 for row in successful]
    tpot_ms = [(row['e2e_seconds'] - row['ttft_seconds']) * 1000 / (row['output_tokens'] - 1)
               for row in successful if row['output_tokens'] > 1]
    total_input = sum(input_lengths)
    actual = sum(row['cache_read_tokens'] for row in successful)
    theoretical_values = [row.get('theoretical_cache_read_tokens') for row in successful]
    known_theoretical = [value for value in theoretical_values if value is not None]
    theoretical = sum(known_theoretical) if len(known_theoretical) == len(successful) else None
    scope = dict(headers=['实测分布统计范围', '请求数'], rows=[
        ['实际发送', len(rows)], ['成功且有完整后端用量', len(successful)],
        ['未纳入分布的失败或拒绝', len(rows) - len(successful)],
        ['窗口后排空并纳入的成功请求', sum(row['end_seconds'] > window for row in successful)],
        ['TPOT有效样本', len(tpot_ms)], ['不足2个输出token的成功请求', len(successful) - len(tpot_ms)],
    ])
    cache = dict(headers=['缓存命中口径', '可核对请求数', '输入token数', '命中token数', '命中率（%）'], rows=[
        ['实际缓存读取', len(successful), total_input, actual if successful else None,
         100 * actual / total_input if total_input else None],
        ['理论同会话前缀复用', len(known_theoretical), total_input, theoretical if successful else None,
         100 * theoretical / total_input if total_input and theoretical is not None else None],
    ])
    def length_table(label, lengths):
        # The final displayed bin stays 16K wide, even when the maximum sits on its lower edge.
        highest = max(lengths, default=0) // TOKEN_BIN_WIDTH
        table = histogram(label, lengths, tuple((index + 1) * TOKEN_BIN_WIDTH for index in range(highest + 1)))
        table['rows'].pop()
        return table
    return [
        scope, length_table('实际输入长度区间（token）', input_lengths),
        length_table('实际输出长度区间（token）', output_lengths),
        histogram('TTFT区间（ms）', ttft_ms, TTFT_EDGES_MS),
        histogram('TPOT区间（ms/token）', tpot_ms, TPOT_EDGES_MS), cache,
    ]


def case_anchor(point):return point['case_id']+'；证据编号 '+point['audit_sha256'][:16]+'。'
def expected_tables(point):
 s=point['statistics'];q=point['schedule'];r=point['resource_observation'];percentage=lambda v:None if v is None else 100*v
 rows=canonical_rows(point)
 summary=[['已证实超限拒绝（不计失败）',(s or {}).get('expected_context_rejections',0)],['回放结论',point['verdict']],['冻结源截点（UTC）',point['source_cutoff_utc']],['计划／实际发送／未发送','／'.join(str(q[k]) for k in ('planned','attempted','unsent'))],['成功请求',s['counts'].get('success',0) if s else 0],['全部发送成功率（%）',percentage(s['success_rate_all']) if s else None],['可验收分母成功率（%）',percentage(s['success_rate']) if s else None],['最差小时成功率（%）',percentage(s['worst_hour_success_rate']) if s else None],['负载窗口（s）',q['load_window_seconds']],['含在途排空时长（s）',q['drained_seconds']],['实际峰值并发',q['peak_inflight']],['发送覆盖完整源计划','是' if q['coverage_complete'] else '否'],['原生计数一致','是' if point['native_accounting']['complete'] else '否'],['资源原件完整','是' if r['complete'] else '否'],*[['OOM' if k=='oom' else '进程重启' if k=='process_restarts' else '卡死' if k=='hangs' else '请求资源泄漏',r.get(k)] for k in ('oom','process_restarts','hangs','leaks')]]
 if 'completion_reason' in q:
  reason={'all_requests_completed':'全部样本已完成','deadline_reached':'已运行至三小时截止'}[q['completion_reason']]
  summary.insert(2,['回放结束条件',reason])
  summary.insert(5,['请求覆盖率（%）',100*q['attempted']/q['planned']])
 hourly=[[h['hour'],h['total'],h['denominator'],h['success'],percentage(h['success_rate'])] for h in s['hourly_requests']] if s else []
 tables=[dict(headers=['回放项目','实测结果'],rows=summary),dict(headers=['小时','全部请求','可验收分母','成功','成功率（%）'],rows=hourly),*speed_tables(point,rows)]
 if point.get('replay_distributions') == REPLAY_DISTRIBUTIONS:
  tables.extend(replay_distribution_tables(rows,q['load_window_seconds']))
 return tables

def display(value):return '' if value is None else f'{value:.2f}' if isinstance(value,float) else str(value)
def markdown_section(point):
    parts = [case_anchor(point)]
    for table in expected_tables(point):
        headers = table['headers']
        if headers[0] == '实测分布统计范围':
            parts.extend(['#### 回放实测分布与缓存命中率', DISTRIBUTION_SCOPE])
        lines = ['| ' + ' | '.join(headers) + ' |', '| ' + ' | '.join(['---'] * len(headers)) + ' |']
        lines.extend('| ' + ' | '.join(map(display, row)) + ' |' for row in table['rows'])
        parts.append('\n'.join(lines))
    return '\n\n'.join(parts) + '\n'

def verify_visible_tables(point,markdown,html):
 anchor=case_anchor(point);assert markdown.count(anchor)==1
 expected=[[[str(x) for x in t['headers']],*[list(map(display,row)) for row in t['rows']]] for t in expected_tables(point)]
 found=[]
 for block in markdown.split(anchor,1)[1].split('\n\n'):
  lines=[line.strip() for line in block.splitlines() if line.strip()]
  if len(lines)>=2 and all(line.startswith('|') for line in lines):found.append([[cell.strip() for cell in line.strip('|').split('|')] for line in lines if not set(line)<=set('|-: ')])
  if len(found)==len(expected):break
 assert found==expected,'Markdown replay columns or values differ from independent original'
 class Tables(HTMLParser):
  def __init__(self):super().__init__();self.text='';self.seen=False;self.skip=0;self.tables=[];self.current=None;self.row=None;self.cell=None
  def handle_starttag(self,tag,attrs):
   if tag in ('script','style'):self.skip+=1
   if self.seen and not self.skip and len(self.tables)<len(expected):
    if tag=='table':self.current=[]
    elif tag=='tr' and self.current is not None:self.row=[]
    elif tag in ('th','td') and self.row is not None:self.cell=''
  def handle_data(self,data):
   if self.skip:return
   self.text=(self.text+data)[-4096:]
   if anchor in self.text:self.seen=True
   if self.cell is not None:self.cell+=data
  def handle_endtag(self,tag):
   if tag in ('script','style'):self.skip-=1
   if self.skip:return
   if tag in ('th','td') and self.cell is not None:self.row.append(self.cell.strip());self.cell=None
   elif tag=='tr' and self.row is not None:self.current.append(self.row);self.row=None
   elif tag=='table' and self.current is not None:self.tables.append(self.current);self.current=None
 parser=Tables();parser.feed(html);assert parser.tables==expected,'HTML replay columns or values differ from independent original'

def acknowledge(value,report_data,files,path):
 assert value['status']=='INDEPENDENTLY_VERIFIED' and len(value['points'])==1 and set(files)=={'md','html','pdf'}
 point=value['points'][0];assert checked(point['audit']) and point['audit']['sha256']==point['audit_sha256']
 for a in [report_data,*files.values()]:checked(a)
 published=read(checked(report_data))['business_current_replay_evidence']
 keys=('audit_sha256','identity','native_context_tokens','statistics','schedule','native_accounting','resource_observation','verdict','canonical_requests','report_columns')
 for key in keys:assert published[key]==point[key],'Published replay proof differs from independent snapshot'
 assert published.get('replay_distributions')==point.get('replay_distributions'),'Published replay distribution version differs'
 assert checked(files['pdf']).read_bytes().startswith(b'%PDF-')
 verify_visible_tables(point,checked(files['md']).read_text(),checked(files['html']).read_text())
 receipt=dict(schema='replay_business_report_ack_v1',audit=point['audit'],report_data=report_data,files=files,scope='Coherent current artifacts and visible tables; complete PDF visual QA remains separate')
 path=Path(path)
 if path.exists():
  old=read(path);assert old['schema']==receipt['schema'] and old['audit']==point['audit'] and set(old['files'])=={'md','html','pdf'}
  for a in [old['report_data'],*old['files'].values()]:checked(a)
  prior=read(checked(old['report_data']))['business_current_replay_evidence']
  for key in keys:assert prior[key]==point[key]
  assert prior.get('replay_distributions')==point.get('replay_distributions')
  assert checked(old['files']['pdf']).read_bytes().startswith(b'%PDF-')
  verify_visible_tables(point,checked(old['files']['md']).read_text(),checked(old['files']['html']).read_text())
  return old
 write(path,receipt)
 return receipt

def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--registration',type=Path,required=True)
 p.add_argument('--audit-directory',type=Path,required=True)
 p.add_argument('--out',type=Path,required=True)
 p.add_argument('--markdown-out',type=Path,help='审计就绪后导出回放报告章节（Markdown）')
 a=p.parse_args()
 assert not a.out.exists()
 assert a.markdown_out is None or (a.markdown_out.resolve()!=a.out.resolve() and not a.markdown_out.exists())
 value=snapshot(a.registration,a.audit_directory)
 if a.markdown_out is not None and value['status']=='INDEPENDENTLY_VERIFIED':
  section=markdown_section(value['points'][0])
  a.markdown_out.parent.mkdir(parents=True,exist_ok=True)
  with a.markdown_out.open('x',encoding='utf-8') as stream:stream.write(section)
 write(a.out,value)
if __name__=='__main__':main()
