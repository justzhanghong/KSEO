"""从实际HTTP/SSE和Prometheus原文独立审计补充API检查。"""
import argparse,hashlib,json,math,re
from pathlib import Path
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def prometheus(raw):
 values={};buckets={};types={}
 for line in raw.splitlines():
  if line.startswith('# TYPE '):
   _,_,name,kind=line.split();types[name]=kind
  if not line or line.startswith('#'):continue
  match=re.match(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{.*\})?\s+([^\s]+)',line)
  if not match:raise ValueError('invalid metric sample')
  name,labels,value=match.groups();number=float(value)
  values[name]=values.get(name,0)+number
  if name.endswith('_bucket'):
   bound=re.search(r'\ble="([^"]+)"',labels or '')
   if bound:buckets[(name,bound[1])]=buckets.get((name,bound[1]),0)+number
 return values,buckets,types
def events(raw):
 rows=[]
 for line in raw.decode().splitlines():
  if line.startswith('data:') and line[5:].strip()!='[DONE]':rows.append(json.loads(line[5:]))
 return rows
def stream_message(raw):
 rows=events(raw);blocks={};parts={};stopped=set();message=None;final=None
 for row in rows:
  kind=row.get('type')
  if kind=='message_start':message=row['message']
  elif kind=='content_block_start':
   i=row['index']
   if i in blocks:raise ValueError('duplicate content block')
   blocks[i]=dict(row['content_block']);parts[i]=[]
  elif kind=='content_block_delta':
   i=row['index'];delta=row['delta'];part=delta.get('text',delta.get('thinking',delta.get('partial_json')))
   if i not in blocks or not isinstance(part,str):raise ValueError('invalid content delta')
   parts[i].append(part)
  elif kind=='content_block_stop':stopped.add(row['index'])
  elif kind=='message_delta':final=row
 if not rows or rows[-1].get('type')!='message_stop' or not message or not final or set(blocks)!=stopped:raise ValueError('incomplete Message stream')
 result={**message,**final['delta'],'usage':final['usage'],'content':[]}
 for i,block in sorted(blocks.items()):
  text=''.join(parts[i]);kind=block['type']
  if kind=='tool_use':block['input']=json.loads(text) if text.strip() else block.get('input',{})
  elif kind=='thinking':block['thinking']=block.get('thinking','')+text
  elif kind=='text':block['text']=block.get('text','')+text
  result['content'].append(block)
 return result
def audit(config_path,out):
 c=json.loads(config_path.read_text());capture=json.loads((out/'capture.json').read_text());issues=[];records=capture['records']
 if capture.get('config_sha256')!=sha(config_path) or capture.get('identity')!=c['identity']:issues.append('identity')
 def body(name):
  meta=records[name];path=(out/meta['body']).resolve()
  if not path.is_relative_to(out.resolve()) or sha(path)!=meta['body_sha256']:raise ValueError('raw integrity')
  if meta.get('http_status')!=200 or meta.get('error_type') or meta['end_monotonic']<meta['start_monotonic'] or not meta['url'].startswith(c['base_url'].rstrip('/')+'/'):issues.append('HTTP')
  return path.read_bytes()
 required=['input_tokens','output_tokens','cache_creation_input_tokens','cache_read_input_tokens']
 tool_answer=json.loads(body('tool-nonstream'));first_tools=[b for b in tool_answer.get('content',[]) if b.get('type')=='tool_use']
 for name in ['tool-nonstream','tool-stream','tool-roundtrip','reasoning-nonstream','reasoning-stream']:
  value=stream_message(body(name)) if name.endswith('stream') and not name.endswith('nonstream') else json.loads(body(name))
  usage=value.get('usage',{})
  payload=records[name].get('payload',{})
  if records[name]['method']!='POST' or records[name]['url']!=c['base_url'].rstrip('/')+'/v1/messages' or payload.get('model')!=c['model']:issues.append('Messages_request_identity')
  if value.get('type')!='message' or value.get('role')!='assistant' or value.get('model')!=c['model'] or not value.get('content') or any(type(usage.get(k)) is not int or usage[k]<0 for k in required) or usage.get('output_tokens',0)<1:issues.append('Messages_schema')
  if name in ['tool-nonstream','tool-stream']:
   tools=[b for b in value['content'] if b.get('type')=='tool_use']
   if len(tools)!=1 or tools[0].get('name')!='report_color' or not tools[0].get('id') or tools[0].get('input')!={'color':'blue'} or value.get('stop_reason')!='tool_use':issues.append('real_tool_semantics')
   if payload.get('tool_choice')!={'type':'tool','name':'report_color'} or [t.get('name') for t in payload.get('tools',[])]!=['report_color']:issues.append('forced_tool_request')
  elif name=='tool-roundtrip':
   if value.get('stop_reason') not in ['end_turn','max_tokens'] or not any('DONE' in b.get('text','') for b in value['content']):issues.append('tool_roundtrip')
   messages=payload.get('messages',[])
   if len(first_tools)!=1 or len(messages)!=3 or messages[-2].get('role')!='assistant' or messages[-2].get('content')!=tool_answer.get('content') or messages[-1].get('role')!='user' or len(messages[-1].get('content',[]))!=1 or messages[-1]['content'][0].get('type')!='tool_result' or messages[-1]['content'][0].get('tool_use_id')!=first_tools[0]['id']:issues.append('tool_result_request_link')
  else:
   if not any(b.get('type')=='thinking' and b.get('thinking') for b in value['content']) or not any(b.get('type')=='text' and b.get('text') for b in value['content']) or value.get('stop_reason') not in ['end_turn','max_tokens']:issues.append('real_reasoning_and_content')
 for i in range(3):
  rows=events(body('load-request-'+str(i)));usage=next((r['usage'] for r in reversed(rows) if r.get('usage')),{});meta=records['load-request-'+str(i)]
  if usage.get('completion_tokens')!=512 or b'[DONE]' not in body('load-request-'+str(i)) or meta.get('payload',{}).get('prompt')[:len(c['load_probe_prefix_ids'])]!=c['load_probe_prefix_ids']:issues.append('actual_generation_load')
 samples=capture.get('load_samples',0);active=False;phase_values={}
 for phase in ['idle',*['load-'+str(i) for i in range(samples)],'completed']:
  parsed=[prometheus(body(phase+'-'+suffix).decode()) for suffix in ['primary','alias','primary-after']];first,alias,last=[v[0] for v in parsed]
  if set(first)!=set(alias) or set(alias)!=set(last) or parsed[0][2]!=parsed[1][2] or parsed[1][2]!=parsed[2][2]:issues.append('dual_metrics_schema')
  for key in ['vllm:time_to_first_token_seconds_count','vllm:inter_token_latency_seconds_count']:
   if any(key not in v or not math.isfinite(v[key]) or v[key]<0 for v in [first,alias,last]):issues.append('dual_metrics_real_counters')
  if phase.startswith('load-') and any(v.get('vllm:num_requests_running',0)>0 or v.get('vllm:num_requests_waiting',0)>0 for v in [first,alias,last]):active=True
  phase_values[phase]=parsed[1]
 if not active:issues.append('observed_load_missing')
 before,after=phase_values['idle'],phase_values['completed']
 for key in ['vllm:time_to_first_token_seconds_count','vllm:time_to_first_token_seconds_sum','vllm:inter_token_latency_seconds_count','vllm:inter_token_latency_seconds_sum']:
  if after[0].get(key,0)<=before[0].get(key,0):issues.append('timing_counter_delta')
 for base in ['vllm:time_to_first_token_seconds_bucket','vllm:inter_token_latency_seconds_bucket']:
  if not any(name==base and value>before[1].get((name,bound),0) for (name,bound),value in after[1].items()):issues.append('timing_bucket_delta')
 if any(after[0].get(key)!=0 for key in ['vllm:num_requests_running','vllm:num_requests_waiting']):issues.append('drain')
 return dict(kind='measured',passed=not issues,issues=sorted(set(issues)),identity=c['identity'],scope='supplementary real model Messages/tools and dual metrics at three phases; not full accuracy',load_samples=samples)
def main():
 p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--report',type=Path,required=True);a=p.parse_args();report=audit(a.config,a.out);a.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');print(json.dumps(report));raise SystemExit(0 if report['passed'] else 2)
if __name__=='__main__':main()
