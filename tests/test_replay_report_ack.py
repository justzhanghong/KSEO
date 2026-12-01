"""CPU report artifact fixtures only; no model/GPU/PDF visual validation credit."""
from pathlib import Path
import base64,copy,hashlib,html,json,tempfile,unittest,sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'examples/adapters'))
import serving_replay_report as report

def write(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2))

def fixture(root):
 headers=[['输入长度','并发','TTFT均值（ms）','TTFT P90（ms）','TPOT均值（ms/token）','TPOT P90（ms/token）','完整耗时均值（s）','完整耗时P90（s）','满足均值SLA'],['输入长度','并发','TTFT P50（ms）','TTFT P99（ms）','TPOT P50（ms/token）','TPOT P99（ms/token）','完整耗时P50（s）','完整耗时P99（s）'],['输入长度','并发','请求数','完成数','固定256数','失败/未完成','实际缓存命中率','整机输出（tok/s）','总处理（tok/s）','每GPU总吞吐（tok/(GPU·s)）']]
 columns=root/'columns.json';write(columns,dict(headers=headers));identity=dict(deployment_id='CPU_SYNTHETIC',source_sha256='a'*64,gpu_uuids=['CPU_GPU0','CPU_GPU1'])
 canonical=root/'requests.jsonl';rows=[]
 for n in range(102):
  rows.append(dict(id='CPU-'+str(n),identity=identity,input_tokens=9000,output_tokens=256,cache_read_tokens=1000,status='success',ttft_seconds=2.,e2e_seconds=5.,start_seconds=float(n),end_seconds=n+5.))
 rows.append(dict(id='CPU-late',identity=identity,input_tokens=100000,output_tokens=768,cache_read_tokens=0,status='success',ttft_seconds=3.,e2e_seconds=900.,start_seconds=10500.,end_seconds=11400.))
 error=json.dumps(dict(type='error',error=dict(type='invalid_request_error',code='context_length_exceeded',message='original context budget exceeded'))).encode()
 rows.append(dict(id='CPU-rejected',identity=identity,input_tokens=262145,output_budget=1,tokenizer_verified=True,http_status=400,http_error_content_type='application/json',http_error_body_base64=base64.b64encode(error).decode(),http_error_body_sha256=hashlib.sha256(error).hexdigest(),status='context_rejected'))
 canonical.write_text(''.join(json.dumps(r)+'\n' for r in rows));audit=root/'audit.json';write(audit,dict(kind='CPU_SYNTHETIC_FIXTURE'))
 stats=dict(expected_context_rejections=1,counts=dict(success=103,context_rejected=1),success_rate_all=103/104,success_rate=1.,worst_hour_success_rate=None,hourly_requests=[dict(hour=0,total=102,denominator=102,success=102,success_rate=1.),dict(hour=2,total=2,denominator=1,success=1,success_rate=1.)])
 point=dict(native_context_tokens=262144,case_id='replay-c52-3h',audit=report.asset(audit),audit_sha256=report.sha(audit),identity=identity,statistics=stats,schedule=dict(planned=46848,attempted=104,unsent=46744,load_window_seconds=10800,drained_seconds=11400.,peak_inflight=52,coverage_complete=False),native_accounting=dict(complete=True),resource_observation=dict(complete=False,oom=0,process_restarts=None,hangs=None,leaks=None),verdict='证据不足',canonical_requests=report.asset(canonical),report_columns=report.asset(columns),source_cutoff_utc='CPU_FROZEN_CUTOFF')
 return point

def artifacts(root,point):
 tables=report.expected_tables(point);markdown=report.case_anchor(point)+'\n\n';body='<p>'+html.escape(report.case_anchor(point))+'</p>'
 for t in tables:
  allrows=[t['headers'],*t['rows']]
  markdown+='| '+' | '.join(t['headers'])+' |\n|'+'|'.join('---' for _ in t['headers'])+'|\n'+''.join('| '+' | '.join(map(report.display,r))+' |\n' for r in t['rows'])+'\n'
  body+='<table>'+''.join('<tr>'+''.join('<'+('th' if n==0 else 'td')+'>'+html.escape(report.display(c))+'</'+('th' if n==0 else 'td')+'>' for c in r)+'</tr>' for n,r in enumerate(allrows))+'</table>'
 paths={}
 for ext,text in [('md',markdown),('html',body),('pdf','%PDF-CPU-FIXTURE-NOT-A-REAL-RENDER')]:
  p=root/('report.'+ext);p.write_text(text);paths[ext]=report.asset(p)
 data=root/'data.json';write(data,dict(business_current_replay_evidence=point))
 return report.asset(data),paths

class ReplayReportTests(unittest.TestCase):
 def test_actual_replay_histograms_and_theoretical_cache_are_visible_and_audited(self):
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);point=fixture(root)
   point['replay_distributions']=report.REPLAY_DISTRIBUTIONS
   path=Path(point['canonical_requests']['path'])
   rows=[json.loads(line) for line in path.read_text().splitlines()]
   rows[0].update(input_tokens=16383,output_tokens=1,ttft_seconds=.25,theoretical_cache_read_tokens=0)
   rows[1].update(input_tokens=16384,output_tokens=16384,ttft_seconds=10,e2e_seconds=10+16383*.125,
       theoretical_cache_read_tokens=8000)
   rows[1]['end_seconds']=rows[1]['start_seconds']+rows[1]['e2e_seconds']
   for row in rows[2:-1]:row['theoretical_cache_read_tokens']=0
   path.write_text(''.join(json.dumps(row)+'\n' for row in rows))
   point['canonical_requests']=report.asset(path)
   summary,inputs,outputs,ttft,tpot,cache=report.expected_tables(point)[-6:]
   self.assertEqual(dict(summary['rows'])['未纳入分布的失败或拒绝'],1)
   self.assertEqual(dict(summary['rows'])['窗口后排空并纳入的成功请求'],1)
   self.assertEqual(inputs['rows'][0][:2],['[0, 16384)',101])
   self.assertEqual(inputs['rows'][1][:2],['[16384, 32768)',1])
   self.assertEqual(outputs['rows'][1][:2],['[16384, 32768)',1])
   self.assertIn(['[250, 500)',1,100/103],ttft['rows'])
   self.assertEqual(sum(row[1] for row in tpot['rows']),102)
   total_input=sum(r['input_tokens'] for r in rows[:-1])
   self.assertAlmostEqual(cache['rows'][0][-1],100*102000/total_input)
   self.assertAlmostEqual(cache['rows'][1][-1],100*8000/total_input)
   markdown=report.markdown_section(point)
   self.assertIn('#### 回放实测分布与缓存命中率',markdown)
   self.assertIn('理论同会话前缀复用',markdown)
   data,files=artifacts(root,point)
   report.acknowledge(dict(status='INDEPENDENTLY_VERIFIED',points=[point]),data,files,root/'ack.json')
   visible=Path(files['html']['path']).read_text()
   with self.assertRaisesRegex(AssertionError,'HTML'):
    report.verify_visible_tables(point,markdown,visible.replace('理论同会话前缀复用','错误口径'))

 def test_missing_theoretical_prefix_is_not_counted_as_zero_hits(self):
  row=dict(status='success',input_tokens=17000,output_tokens=1,cache_read_tokens=8500,
      ttft_seconds=.5,e2e_seconds=1,end_seconds=1)
  cache=report.replay_distribution_tables([row],2)[-1]['rows']
  self.assertEqual(cache[0][-1],50)
  self.assertEqual(cache[1][1:], [0,17000,None,None])

 def test_exact_three_formats_unknown_fields_and_latency_throughput_windows(self):
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);point=fixture(root);tables=report.speed_tables(point)
   self.assertEqual([len(x['headers']) for x in tables],[9,8,10]);self.assertEqual(tables[0]['rows'][4][3],None)
   self.assertEqual(tables[2]['rows'][0][8],102*(9000+256)/10800)
   self.assertEqual(tables[2]['rows'][0][9],102*(9000+256)/10800/2)
   self.assertEqual(tables[2]['rows'][0][4],102)
   data,files=artifacts(root,point);value=dict(status='INDEPENDENTLY_VERIFIED',points=[point]);ack=root/'ack.json'
   report.acknowledge(value,data,files,ack);self.assertEqual(report.read(ack)['schema'],'replay_business_report_ack_v1')
   summary=report.expected_tables(point)[0]['rows'];self.assertEqual(dict(summary)['最差小时成功率（%）'],None);self.assertEqual(dict(summary)['进程重启'],None)

 def test_verified_context_refusal_is_neither_success_nor_failure(self):
  with tempfile.TemporaryDirectory() as t:
   point=fixture(Path(t));table=report.speed_tables(point)[2]['rows'][0]
   self.assertEqual(table[2:6],[104,103,102,0])
   self.assertEqual(dict(report.expected_tables(point)[0]['rows'])['已证实超限拒绝（不计失败）'],1)

 def test_early_completion_report_uses_the_actual_window(self):
  with tempfile.TemporaryDirectory() as t:
   point=fixture(Path(t))
   point['schedule'].update(completion_reason='all_requests_completed',planned=104,
       unsent=0,coverage_complete=True,load_window_seconds=1500,drained_seconds=1500)
   # Bring the synthetic late request inside the shortened load window.
   path=Path(point['canonical_requests']['path']);rows=[json.loads(x) for x in path.read_text().splitlines()]
   rows[-2].update(start_seconds=500,end_seconds=1400)
   path.write_text(''.join(json.dumps(x)+'\n' for x in rows));point['canonical_requests']=report.asset(path)
   tables=report.expected_tables(point)
   summary=dict(tables[0]['rows'])
   self.assertEqual(summary['回放结束条件'],'全部样本已完成')
   self.assertEqual(summary['请求覆盖率（%）'],100)
   self.assertAlmostEqual(tables[-1]['rows'][0][8],(102*(9000+256)+100000+768)/1500)

 def test_capacity429_remains_failure_alongside_exempt_context_refusal(self):
  with tempfile.TemporaryDirectory() as t:
   point=fixture(Path(t));path=Path(point['canonical_requests']['path']);rows=[json.loads(x) for x in path.read_text().splitlines()]
   rows.append(dict(id='CPU-429',identity=point['identity'],input_tokens=9000,status='http_429'))
   path.write_text(''.join(json.dumps(x)+'\n' for x in rows));point['canonical_requests']=report.asset(path);point['schedule']['attempted']=105
   self.assertEqual(report.speed_tables(point)[2]['rows'][0][2:6],[105,103,102,1])

 def test_untyped_ordinary400_or_changed_budget_never_receives_context_exemption(self):
  for change in ('body','budget','tokenizer','context'):
   with self.subTest(change=change),tempfile.TemporaryDirectory() as t:
    point=fixture(Path(t));path=Path(point['canonical_requests']['path']);rows=[json.loads(x) for x in path.read_text().splitlines()];row=rows[-1]
    if change=='body':row['http_error_body_base64']=base64.b64encode(b'{}').decode()
    elif change=='budget':row['input_tokens']=10
    elif change=='tokenizer':row['tokenizer_verified']=False
    else:point['native_context_tokens']=None
    path.write_text(''.join(json.dumps(x)+'\n' for x in rows));point['canonical_requests']=report.asset(path)
    with self.assertRaises(AssertionError):report.speed_tables(point)

 def test_visible_value_or_approved_header_cannot_be_changed(self):
  for mutation in ('number','column','html'):
   with self.subTest(mutation=mutation),tempfile.TemporaryDirectory() as t:
    root=Path(t);point=fixture(root);data,files=artifacts(root,point)
    if mutation=='html':p=Path(files['html']['path']);p.write_text(p.read_text().replace('46744','99999',1));files['html']=report.asset(p)
    else:
     p=Path(files['md']['path']);text=p.read_text();text=text.replace('46744','99999',1) if mutation=='number' else text.replace('TTFT均值（ms）','自定义速度列',1);p.write_text(text);files['md']=report.asset(p)
    with self.assertRaises(AssertionError):report.acknowledge(dict(status='INDEPENDENTLY_VERIFIED',points=[point]),data,files,root/'ack.json')
    self.assertFalse((root/'ack.json').exists())

 def test_wrong_identity_or_missing_artifact_is_rejected(self):
  for mutation in ('identity','canonical','pdf'):
   with self.subTest(mutation=mutation),tempfile.TemporaryDirectory() as t:
    root=Path(t);point=fixture(root);data,files=artifacts(root,point)
    if mutation=='identity':v=report.read(data['path']);v['business_current_replay_evidence']['identity']['deployment_id']='OTHER';write(Path(data['path']),v);data=report.asset(data['path'])
    elif mutation=='canonical':
     p=Path(point['canonical_requests']['path']);rows=[json.loads(s) for s in p.read_text().splitlines()];rows[0]['identity']['deployment_id']='OTHER';p.write_text(''.join(json.dumps(r)+'\n' for r in rows));point['canonical_requests']=report.asset(p);write(Path(data['path']),dict(business_current_replay_evidence=point));data=report.asset(data['path'])
    else:files.pop('pdf')
    with self.assertRaises(AssertionError):report.acknowledge(dict(status='INDEPENDENTLY_VERIFIED',points=[point]),data,files,root/'ack.json')

 def test_reaudit_pass_flags_cannot_hide_raw_mutation(self):
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);run=root/'run';run.mkdir();raw=run/'raw.json';raw.write_text('CPU original raw');contract=root/'config.json';write(contract,dict(cpu_fixture=True));folders=[root/'first',root/'second'];proof=None
   for d in folders:
    d.mkdir();(d/'requests.jsonl').write_text('CPU canonical');write(d/'source_evidence.json',dict(run=str(run),files={'raw.json':report.sha(raw)},contract=report.asset(contract)))
    value=dict(raw_evidence_valid=True,evidence=[dict(path=n,sha256=report.sha(d/n)) for n in ('requests.jsonl','source_evidence.json')],requests=dict(path='requests.jsonl',sha256=report.sha(d/'requests.jsonl')))
    if proof is None:proof=value
    else:self.assertEqual(proof,value)
   report.verify_closed(proof,copy.deepcopy(proof),*folders,run)
   raw.write_text('CPU altered raw')
   with self.assertRaises(AssertionError):report.verify_closed(proof,copy.deepcopy(proof),*folders,run)

 def test_later_generation_retains_first_ack_and_verifies_its_original_documents(self):
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);point=fixture(root);data,files=artifacts(root,point);value=dict(status='INDEPENDENTLY_VERIFIED',points=[point]);ack=root/'ack.json'
   first=report.acknowledge(value,data,files,ack);original=ack.read_bytes();later=root/'later';later.mkdir();newfiles={}
   for ext,a in files.items():
    p=later/('report.'+ext);p.write_bytes(Path(a['path']).read_bytes()+b'\nLater case material');newfiles[ext]=report.asset(p)
   p=later/'data.json';p.write_bytes(Path(data['path']).read_bytes());newdata=report.asset(p)
   self.assertEqual(report.acknowledge(value,newdata,newfiles,ack),first);self.assertEqual(ack.read_bytes(),original)
   Path(files['pdf']['path']).write_text('Mutated old PDF')
   with self.assertRaises(AssertionError):report.acknowledge(value,newdata,newfiles,ack)

if __name__=='__main__':unittest.main()
