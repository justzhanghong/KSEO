"""仅CPU synthetic HTTP/SSE证据fixture，不能证明真实模型。"""
import copy,hashlib,importlib.util,json,tempfile,unittest
from pathlib import Path
R=Path(__file__).resolve().parents[1];spec=importlib.util.spec_from_file_location('supplement_audit',R/'examples/adapters/serving_audit_api_supplement.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
def save(path,value):path.write_text(json.dumps(value)+'\n')
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def fixture(root):
 out=root/'out';out.mkdir();config_path=root/'config.json';config=dict(base_url='http://fixture',model='synthetic',identity=dict(run_id='synthetic'),load_probe_prefix_ids=[7]);save(config_path,config);records={}
 usage=dict(input_tokens=10,output_tokens=3,cache_creation_input_tokens=0,cache_read_input_tokens=0)
 tool=dict(type='tool_use',id='tool-1',name='report_color',input=dict(color='blue'))
 payload=dict(model='synthetic',tools=[dict(name='report_color')],tool_choice=dict(type='tool',name='report_color'),messages=[dict(role='user',content='synthetic')])
 def message(blocks,stop):return dict(type='message',id='synthetic',model='synthetic',role='assistant',content=blocks,stop_reason=stop,usage=usage)
 def raw(name,body,url,payload=None):
  path=out/(name+'.body');path.write_bytes(body);records[name]=dict(body=path.name,body_sha256=sha(path),http_status=200,start_monotonic=1,end_monotonic=2,url='http://fixture'+url,method='POST' if payload else 'GET',payload=payload)
 def stream(blocks,stop):
  rows=[dict(type='message_start',message=message([],None))]
  for i,block in enumerate(blocks):
   initial=copy.deepcopy(block);kind=initial['type']
   if kind=='tool_use':text=json.dumps(initial['input']);initial['input']={};delta=dict(type='input_json_delta',partial_json=text)
   elif kind=='thinking':text=initial['thinking'];initial['thinking']='';delta=dict(type='thinking_delta',thinking=text)
   else:text=initial['text'];initial['text']='';delta=dict(type='text_delta',text=text)
   rows.extend([dict(type='content_block_start',index=i,content_block=initial),dict(type='content_block_delta',index=i,delta=delta),dict(type='content_block_stop',index=i)])
  rows.extend([dict(type='message_delta',delta=dict(stop_reason=stop),usage=usage),dict(type='message_stop')]);return ''.join('data: '+json.dumps(row)+'\n\n' for row in rows).encode()
 raw('tool-nonstream',json.dumps(message([tool],'tool_use')).encode(),'/v1/messages',payload)
 raw('tool-stream',stream([tool],'tool_use'),'/v1/messages',{**payload,'stream':True})
 follow=copy.deepcopy(payload);follow['messages'] += [dict(role='assistant',content=[tool]),dict(role='user',content=[dict(type='tool_result',tool_use_id='tool-1',content='blue recorded')])]
 raw('tool-roundtrip',json.dumps(message([dict(type='text',text='DONE')],'end_turn')).encode(),'/v1/messages',follow)
 reasoning=[dict(type='thinking',thinking='multiply'),dict(type='text',text='323')]
 raw('reasoning-nonstream',json.dumps(message(reasoning,'end_turn')).encode(),'/v1/messages',dict(model='synthetic'))
 raw('reasoning-stream',stream(reasoning,'end_turn'),'/v1/messages',dict(model='synthetic',stream=True))
 for i in range(3):raw('load-request-'+str(i),b'data: {"usage":{"completion_tokens":512}}\n\ndata: [DONE]\n\n','/v1/completions',dict(prompt=[7,1],model='synthetic'))
 for phase,count,running in [('idle',1,0),('load-0',3,1),('completed',10,0)]:
  text='vllm:num_requests_running '+str(running)+'\nvllm:num_requests_waiting 0\nvllm:unavailable_gauge NaN\n'
  for base in ['vllm:time_to_first_token_seconds','vllm:inter_token_latency_seconds']:
   text+='# TYPE '+base+' histogram\n'+base+'_count '+str(count)+'\n'+base+'_sum '+str(count*.1)+'\n'+base+'_bucket{le="+Inf"} '+str(count)+'\n'
  for suffix in ['primary','alias','primary-after']:raw(phase+'-'+suffix,text.encode(),'/v1/metrics' if suffix=='alias' else '/metrics')
 save(out/'capture.json',dict(config_sha256=sha(config_path),identity=config['identity'],records=records,load_samples=1));return config_path,out
def mutate_body(out,name,body):
 capture=json.loads((out/'capture.json').read_text());meta=capture['records'][name];path=out/meta['body'];path.write_bytes(body);meta['body_sha256']=sha(path);save(out/'capture.json',capture)
class Tests(unittest.TestCase):
 def test_valid_synthetic_protocol_and_nan_schema(self):
  with tempfile.TemporaryDirectory() as temp:
   config,out=fixture(Path(temp));self.assertTrue(module.audit(config,out)['passed'])
 def test_actual_tool_arguments_required_in_stream(self):
  with tempfile.TemporaryDirectory() as temp:
   config,out=fixture(Path(temp));path=out/'tool-stream.body';mutate_body(out,'tool-stream',path.read_bytes().replace(b'blue',b'red'));report=module.audit(config,out);self.assertFalse(report['passed']);self.assertIn('real_tool_semantics',report['issues'])
 def test_tool_result_id_must_match_actual_response(self):
  with tempfile.TemporaryDirectory() as temp:
   config,out=fixture(Path(temp));capture=json.loads((out/'capture.json').read_text());capture['records']['tool-roundtrip']['payload']['messages'][-1]['content'][0]['tool_use_id']='wrong';save(out/'capture.json',capture);self.assertIn('tool_result_request_link',module.audit(config,out)['issues'])
 def test_alias_under_load_must_not_lose_metrics(self):
  with tempfile.TemporaryDirectory() as temp:
   config,out=fixture(Path(temp));mutate_body(out,'load-0-alias',b'vllm:num_requests_running 1\n');report=module.audit(config,out);self.assertFalse(report['passed']);self.assertIn('dual_metrics_schema',report['issues'])
if __name__=='__main__':unittest.main()
