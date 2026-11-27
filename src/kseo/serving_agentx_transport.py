"""Explicit-ID source reconstruction and timed real HTTP capture; no acceptance flags."""
from pathlib import Path
from functools import lru_cache
import base64,gzip,hashlib,http.client,json,os,socket,threading,time,urllib.parse,uuid

read=lambda p:json.loads(Path(p).read_text())
sha=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
def write(p,v):Path(p).write_text(json.dumps(v,ensure_ascii=False,indent=2)+'\n')
def gz_bytes(path,data):
    with Path(path).open('xb') as stream:
        with gzip.GzipFile(filename='',mode='wb',fileobj=stream,mtime=0)as gz:gz.write(data)

class Workload:
    def __init__(self,assets):
        self.assets=assets
        for value in assets.values():assert sha(value['path'])==value['sha256']
        self.graph_root=Path(assets['graph_manifest']['path']).resolve().parent;self.graph_manifest=read(assets['graph_manifest']['path']);self.source_root=Path(assets['source_manifest']['path']).resolve().parent;self.source_manifest=read(assets['source_manifest']['path']);self.recipe=read(assets['target_recipe']['path']);self.context_length=self.recipe['native_context_tokens'];proof=read(assets['graph_audit']['path'])
        assert proof['kind']=='independent_cpu_recorded_agent_dag_validation' and proof['role']=='evaluator' and proof['passed'] and all(proof['checks'].values()) and proof['dataset_manifest_sha256']==assets['graph_manifest']['sha256']
        assert self.graph_manifest['source_manifest_sha256']==assets['source_manifest']['sha256'] and self.graph_manifest['target_recipe_sha256']==assets['target_recipe']['sha256'] and self.recipe['token_pool_sha256']==assets['token_pool']['sha256']
        pool=read(assets['token_pool']['path']);self.alphabet=pool['alphabet'];self.tokens=pool['token_ids'];self.reverse={x:i for i,x in enumerate(self.alphabet)};assert len(self.alphabet)==len(self.reverse)==256
        self.sources={x['ordinal']:x for x in self.source_manifest['traces']};self.graphs=[]
        for entry in self.graph_manifest['traces']:
            path=(self.graph_root/entry['file']).resolve();assert path.is_relative_to(self.graph_root) and sha(path)==entry['sha256']
            if entry['eligible']:self.graphs.append(json.loads(gzip.decompress(path.read_bytes())))
        assert self.graphs and len(self.graphs)==proof['counts']['selected_traces']

    @lru_cache(maxsize=64)
    def source(self,ordinal):
        entry=self.sources[ordinal];p=(self.source_root/entry['file']).resolve();assert p.is_relative_to(self.source_root) and sha(p)==entry['sha256'];return json.loads(gzip.decompress(p.read_bytes()))

    @lru_cache(maxsize=65536)
    def block(self,trace_ordinal,hash_id):
        assert type(trace_ordinal) is int and 0<=trace_ordinal<65536
        assert type(hash_id) is int and 0<=hash_id<2**64
        key=trace_ordinal.to_bytes(2,'big')+hash_id.to_bytes(8,'big')
        digest=hashlib.sha256(b'kseo-agentx-qwen-block-v1\x00'+key).digest()
        offset=int.from_bytes(digest[16:24],'big')%len(self.tokens)
        result=[self.alphabet[x] for x in digest[:16]]+[self.alphabet[x] for x in key]
        result.extend(self.tokens[(offset+i)%len(self.tokens)] for i in range(38))
        assert len(result)==64 and bytes(self.reverse[x] for x in result[16:26])==key
        return result

    def payload(self,work,model):
        graph_node=work['node'];trace=self.source(work['trace_ordinal']);address=graph_node['source_path'];row=trace['requests'][address[0]]
        if len(address)==2:row=row['requests'][address[1]]
        assert row['in']==graph_node['input_tokens'] and row['out']==graph_node['original_output_budget']>0 and row['in']+row['out']<=self.context_length
        ids=[token for h in row['hash_ids'] for token in self.block(work['trace_ordinal'],h)];assert len(ids)==row['in']
        return dict(model=model,prompt=ids,max_tokens=row['out'],stream=True,stream_options=dict(include_usage=True),ignore_eos=True,temperature=0,seed=0)

def generated(value):
    for choice in value.get('choices',[]):
        if choice.get('text'):return True
        delta=choice.get('delta') or {}
        if any(delta.get(k)for k in ['content','reasoning','reasoning_content','tool_calls']):return True
    return False

def capture(work,workload,config,directory):
    directory=Path(directory);directory.mkdir(exist_ok=False);request_id='kseo-agentx-'+uuid.uuid4().hex;payload=workload.payload(work,config['model']);wire=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode();gz_bytes(directory/'request.json.gz',wire)
    assert config['mode'] in ('measured','synthetic')
    record=dict(id=request_id,kind=config['mode'],handle=work['handle'],instance_id=work['instance_id'],node_id=work['node_id'],trace_ordinal=work['trace_ordinal'],source_path=work['node']['source_path'],ready_monotonic=work['ready_monotonic'],submitted_monotonic=work['submitted_monotonic'],request_wire_sha256=hashlib.sha256(wire).hexdigest(),request_file_sha256=sha(directory/'request.json.gz'),expected_input_tokens=work['node']['input_tokens'],original_output_budget=work['node']['original_output_budget'],first_output_monotonic=None,last_output_monotonic=None,http_status=None,status='transport_error',posted=False,exception=None,usage=None,finish_reason=None,stream_done=False)
    response=None;connection=None;start=None;timer=None;expired=threading.Event();deadline=work['deadline_monotonic']
    url=urllib.parse.urlsplit(config['endpoint']);assert url.scheme in ('http','https') and url.path.endswith('/v1/completions') and not url.username and not url.password
    headers={'Content-Type':'application/json','X-Request-Id':request_id,'Connection':'close'}
    if config.get('api_key_env'):headers['Authorization']='Bearer '+os.environ[config['api_key_env']]
    try:
        if time.monotonic()>=deadline:
            record.update(status='not_sent_window',dispatch_not_started=True);return record
        cls=http.client.HTTPSConnection if url.scheme=='https' else http.client.HTTPConnection;connection=cls(url.hostname,url.port,timeout=config['request_timeout_seconds'])
        start=time.monotonic();record.update(start_monotonic=start,wall_start=time.time())
        if start>=deadline:
            record.update(status='not_sent_window',dispatch_not_started=True);return record
        def abort_own_connection():
            expired.set()
            candidate=None
            try:candidate=response.fp.raw._sock if response is not None else connection.sock
            except AttributeError:pass
            if candidate is not None:
                try:candidate.shutdown(socket.SHUT_RDWR)
                except OSError:pass
        timer=threading.Timer(config['request_timeout_seconds'],abort_own_connection);timer.daemon=True;timer.start()
        record['dispatch_monotonic']=time.monotonic()
        if record['dispatch_monotonic']>=deadline:
            record.update(status='not_sent_window',dispatch_not_started=True);return record
        record['posted']=True;connection.request('POST',url.path,wire,headers);response=connection.getresponse();record['http_status']=response.status
        record['response_headers']={k:v for k,v in response.headers.items() if k.lower() in ['content-type','x-request-id','request-id','retry-after','server','date','content-length']}
        with (directory/'response_lines.jsonl.gz').open('xb') as raw:
         with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0)as events:
          if response.status!=200:
            body=response.read();gz_bytes(directory/'error_body.bin.gz',body);record.update(error_body_sha256=hashlib.sha256(body).hexdigest(),status='http_'+str(response.status))
          else:
            if response.getheader('Content-Type','').split(';',1)[0].strip()!='text/event-stream':raise ValueError('HTTP200 is not SSE content type')
            done=False;output_count=0
            while True:
                remaining=config['request_timeout_seconds']-(time.monotonic()-start)
                if remaining<=0:raise TimeoutError('Frozen total request deadline reached')
                try:response.fp.raw._sock.settimeout(remaining)
                except AttributeError:pass
                line=response.readline()
                if not line:break
                instant=time.monotonic();events.write((json.dumps(dict(monotonic=instant,line_base64=base64.b64encode(line).decode()),separators=(',',':'))+'\n').encode())
                if not line.startswith(b'data:'):continue
                data=line[5:].strip()
                if not data:continue
                if done:raise ValueError('Native SSE contains data after DONE')
                if data==b'[DONE]':done=True;continue
                value=json.loads(data)
                if value.get('error'):raise ValueError('Native SSE error event')
                if value.get('usage'):record['usage']=value['usage']
                for choice in value.get('choices',[]):record['finish_reason']=choice.get('finish_reason') or record['finish_reason']
                if generated(value):
                    output_count+=1;record['last_output_monotonic']=instant
                    if record['first_output_monotonic']is None:record['first_output_monotonic']=instant
            record.update(stream_done=done,output_events=output_count)
            if not done or record['first_output_monotonic']is None or not record['finish_reason']:raise ValueError('Incomplete real generated SSE')
            usage=record['usage'] or {};details=usage.get('prompt_tokens_details') or {};cached=details.get('cached_tokens',usage.get('prompt_cache_hit_tokens'))
            if type(usage.get('prompt_tokens'))is not int or type(usage.get('completion_tokens'))is not int or usage.get('prompt_tokens')!=record['expected_input_tokens'] or usage.get('completion_tokens')!=record['original_output_budget'] or type(cached)is not int or not 0<=cached<=usage['prompt_tokens']:raise ValueError('Actual native input/output/cache usage differs from frozen source')
            record.update(status='success',input_tokens=usage['prompt_tokens'],output_tokens=usage['completion_tokens'],cache_read_tokens=cached)
    except Exception as exc:
        record.update(exception=dict(type=type(exc).__name__,message=str(exc)),status='timeout'if (expired.is_set() or isinstance(exc,(TimeoutError,socket.timeout)))else'transport_or_protocol_error')
    finally:
        if timer:timer.cancel()
        if response:response.close()
        if connection:connection.close()
        record.update(end_monotonic=time.monotonic(),wall_end=time.time())
        if (directory/'response_lines.jsonl.gz').exists():record['response_lines_sha256']=sha(directory/'response_lines.jsonl.gz')
        write(directory/'meta.json',record)
    return record
