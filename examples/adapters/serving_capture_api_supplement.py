"""真实HTTP补充验收采集：双metrics三阶段和模型工具/思考语义。"""
import argparse,concurrent.futures,gzip,hashlib,json,threading,time,urllib.error,urllib.request,uuid
from pathlib import Path
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def save(path,value):path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
class Capture:
 def __init__(self,config,out):
  self.c=config;self.out=out;out.mkdir(parents=True,exist_ok=False);self.raw=out/'raw';self.raw.mkdir();self.records={};self.lock=threading.Lock();self.nonce=uuid.uuid4().hex
 def call(self,name,path,payload=None):
  request=urllib.request.Request(self.c['base_url'].rstrip('/')+path,data=json.dumps(payload,ensure_ascii=False).encode() if payload is not None else None,headers={'Content-Type':'application/json','X-Request-Id':self.nonce+'-'+name})
  meta=dict(name=name,url=request.full_url,method=request.get_method(),request_id=self.nonce+'-'+name,payload=payload,start_monotonic=time.monotonic(),http_status=None)
  body=b''
  try:
   try:response=urllib.request.urlopen(request,timeout=900)
   except urllib.error.HTTPError as error:response=error
   with response:meta.update(http_status=response.status,headers=dict(response.headers));body=response.read()
  except Exception as error:meta.update(error_type=type(error).__name__,error=str(error))
  meta['end_monotonic']=time.monotonic();path=self.raw/(name+'.body');path.write_bytes(body);meta.update(body=str(path.relative_to(self.out)),body_sha256=sha(path));save(self.raw/(name+'.meta.json'),meta)
  with self.lock:
   self.records[name]=meta
   save(self.out/'partial_capture.json',dict(kind='measured',passed=False,scope='incomplete supplementary capture',identity=self.c['identity'],config_sha256=self.c['_sha256'],records=self.records))
  if meta['http_status']!=200:raise RuntimeError('HTTP probe failed, raw retained: '+name)
  return body
 def pair(self,phase):
  self.call(phase+'-primary','/metrics');self.call(phase+'-alias','/v1/metrics');self.call(phase+'-primary-after','/metrics')
 def run(self):
  self.pair('idle')
  model=self.c['model'];tool=dict(name='report_color',description='Record the provided color.',input_schema=dict(type='object',properties=dict(color=dict(type='string',enum=['blue'])),required=['color'],additionalProperties=False))
  text=self.nonce+' Call report_color with color blue. Use the tool; do not explain.'
  payload=dict(model=model,max_tokens=512,temperature=0,messages=[dict(role='user',content=text)],tools=[tool],tool_choice=dict(type='tool',name='report_color'))
  raw=self.call('tool-nonstream','/v1/messages',payload);answer=json.loads(raw)
  self.call('tool-stream','/v1/messages',{**payload,'stream':True})
  calls=[x for x in answer.get('content',[]) if x.get('type')=='tool_use']
  if len(calls)!=1:raise RuntimeError('model did not produce one actual named tool call')
  follow={**payload,'tool_choice':dict(type='none'),'messages':payload['messages']+[dict(role='assistant',content=answer['content']),dict(role='user',content=[dict(type='tool_result',tool_use_id=calls[0]['id'],content='Color blue recorded successfully. Reply DONE.')])]}
  self.call('tool-roundtrip','/v1/messages',follow)
  reasoning=dict(model=model,max_tokens=4096,temperature=0,messages=[dict(role='user',content=self.nonce+' Work out 17 times 19 briefly, then give the answer.')])
  self.call('reasoning-nonstream','/v1/messages',reasoning);self.call('reasoning-stream','/v1/messages',{**reasoning,'stream':True})
  source=Path(self.c['short_payload_file'])
  with gzip.open(source,'rt') as stream:item=json.loads(next(stream))['payload']
  prefix=self.c['load_probe_prefix_ids'];prompt=(item['prompt']*((8192+len(item['prompt'])-1)//len(item['prompt'])))[:8192-len(prefix)]
  load=dict(model=model,prompt=prefix+prompt,max_tokens=512,min_tokens=512,ignore_eos=True,skip_special_tokens=False,temperature=0,stream=True,stream_options=dict(include_usage=True))
  with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
   futures=[pool.submit(self.call,'load-request-'+str(i),'/v1/completions',load) for i in range(3)]
   samples=0
   while not all(f.done() for f in futures):
    self.pair('load-'+str(samples));samples+=1
    if samples>=300:raise RuntimeError('load metric observation exceeded fault guard')
    time.sleep(.05)
   for future in futures:future.result()
  self.pair('completed')
  save(self.out/'capture.json',dict(kind='measured',scope='supplementary API HTTP capture; independent audit required',identity=self.c['identity'],config_sha256=self.c['_sha256'],records=self.records,load_samples=samples))
def main():
 parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True);parser.add_argument('--out',type=Path,required=True);args=parser.parse_args();config=json.loads(args.config.read_text());config['_sha256']=sha(args.config);Capture(config,args.out).run()
if __name__=='__main__':main()
