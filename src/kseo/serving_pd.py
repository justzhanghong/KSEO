"""NIXL P/D bridge with phase metrics and actual prefill cache accounting.

The default outer gateway still performs routing. A decoder's transferred prompt
is not reported as a user prefix-cache hit. No failed transfer is retried here.
"""
from __future__ import annotations
import argparse
import copy
import http.client
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
from pathlib import Path
import select
import socket
import threading
import time
from urllib.parse import urlsplit
import uuid

from .serving_metrics import collect


def merge_usage(decode,prefill):
    """Preserve real P-side APC reads; N-1 prefill plus D's last token is N."""
    prompt=decode.get('prompt_tokens');pre_prompt=prefill.get('prompt_tokens')
    cached=(prefill.get('prompt_tokens_details') or {}).get('cached_tokens',prefill.get('prompt_cache_hit_tokens'))
    if type(prompt) is not int or type(pre_prompt) is not int or pre_prompt not in (prompt,prompt-1) or type(cached) is not int or not 0<=cached<=pre_prompt:raise ValueError('unknown or inconsistent phase usage')
    result=copy.deepcopy(decode)
    result['kseo_pd_usage']=dict(prefill=copy.deepcopy(prefill),decode=copy.deepcopy(decode),cache_basis='actual prefill APC reads; decoder transfer reads are not user cache savings',creation_basis='P writes once; add D creation only for a prompt tail not included in P input')
    result['prompt_tokens_details']=dict(result.get('prompt_tokens_details') or {})
    result['prompt_tokens_details']['cached_tokens']=cached
    created=(prefill.get('prompt_tokens_details') or {}).get('created_cache_tokens')
    if created is not None:
        if type(created) is not int or not 0<=created<=pre_prompt-cached:raise ValueError('inconsistent prefill creation usage')
        if pre_prompt==prompt-1:
            tail=(decode.get('prompt_tokens_details') or {}).get('created_cache_tokens')
            if tail is None:created=None
            elif type(tail) is not int or not 0<=tail<=1:raise ValueError('unknown or overlapping decoder creation usage')
            else:created+=tail
    # A full P prompt already accounts for its final token. D's physical copy
    # is retained above for audit, but cannot be counted as new logical input.
    result['prompt_tokens_details']['created_cache_tokens']=created
    return result


class Connections:
    def __init__(self,downstream):
        self.downstream=downstream;self.lock=threading.Lock();self.connections=[];self.done=threading.Event();self.gone=threading.Event()
        self.monitor=threading.Thread(target=self.watch,daemon=True);self.monitor.start()

    def watch(self):
        while not self.done.wait(.05):
            try:
                ready,_,_=select.select([self.downstream],[],[],0)
                if not ready or self.downstream.recv(1,socket.MSG_PEEK):continue
            except OSError:pass
            self.gone.set()
            with self.lock:
                for connection in self.connections:
                    if connection.sock:
                        try:connection.sock.shutdown(socket.SHUT_RDWR)
                        except OSError:pass
            return

    def request(self,root,method,path,payload=None,request_id=None,timeout=3600):
        if self.gone.is_set():raise ConnectionAbortedError('downstream disconnected')
        url=urlsplit(root)
        if url.scheme not in ('http','https'):raise ValueError('HTTP backend required')
        cls=http.client.HTTPSConnection if url.scheme=='https' else http.client.HTTPConnection
        connection=cls(url.hostname,url.port,timeout=timeout)
        with self.lock:self.connections.append(connection)
        data=json.dumps(payload,ensure_ascii=False).encode() if payload is not None else None
        connection.request(method,url.path.rstrip('/')+path,body=data,headers={'Content-Type':'application/json','X-Request-Id':request_id or uuid.uuid4().hex})
        return connection.getresponse()

    def close(self):
        self.done.set();self.monitor.join(timeout=1)
        for connection in self.connections:connection.close()


class Service(ThreadingHTTPServer):
    daemon_threads=True;request_queue_size=256
    def __init__(self,address,config):
        super().__init__(address,Handler);self.config=config;self.log_lock=threading.Lock()

    def log(self,record):
        with self.log_lock:
            with Path(self.config['log']).open('a') as stream:stream.write(json.dumps(record,ensure_ascii=False)+'\n')


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def send(self,status,body,content_type='application/json'):
        if not isinstance(body,bytes):body=json.dumps(body,ensure_ascii=False).encode()
        self.send_response(status);self.send_header('Content-Type',content_type);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)

    def do_GET(self):
        links=Connections(self.connection)
        try:
            if self.path in ('/metrics','/v1/metrics'):
                phases={'prefill':{'metrics_url':self.server.config['prefill']+'/metrics'},'decode':{'metrics_url':self.server.config['decode']+'/metrics'}} if self.server.config.get('mode','pd')=='pd' else {'combined':{'metrics_url':self.server.config['decode']+'/metrics'}}
                # Reserve a different label from the outer routing gateway.
                text=collect(phases).replace('kseo_backend=','kseo_phase=')
                self.send(200,text.encode(),'text/plain; version=0.0.4');return
            if self.path not in ('/health','/v1/models'):self.send(404,dict(error='unsupported'));return
            response=links.request(self.server.config['decode'],'GET',self.path);self.send(response.status,response.read(),response.getheader('Content-Type','application/json'))
        except (OSError,ValueError,http.client.HTTPException):self.send(502,dict(error='phase backend unavailable'))
        finally:links.close()

    def do_POST(self):
        links=Connections(self.connection);stream_started=False;record=dict(request_id=self.headers.get('X-Request-Id') or uuid.uuid4().hex,start_monotonic=time.perf_counter(),status='failed')
        try:
            length=int(self.headers.get('Content-Length',0))
            if length<=0 or length>self.server.config.get('max_body_bytes',32000000):self.send(413,dict(error='invalid body size'));return
            payload=json.loads(self.rfile.read(length));path=urlsplit(self.path).path
            if path not in ('/tokenize','/v1/completions','/v1/chat/completions'):self.send(404,dict(error='unsupported'));return
            streaming=bool(payload.get('stream'));prefill_usage=None
            if streaming:
                # Forward headers before prefill, so downstream cancellation can
                # reach the P connection while its first response is pending.
                self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Cache-Control','no-cache');self.send_header('Connection','close');self.end_headers();self.wfile.flush();stream_started=True
            if path!='/tokenize' and self.server.config.get('mode','pd')=='pd':
                prefill={**payload,'stream':False,'max_tokens':1,'min_tokens':0,'kv_transfer_params':dict(do_remote_decode=True,do_remote_prefill=False)}
                prefill.pop('stream_options',None)
                response=links.request(self.server.config['prefill'],'POST',path,prefill,record['request_id']+'-prefill');body=response.read()
                if response.status!=200:raise ValueError('prefill rejected')
                value=json.loads(body);params=value.get('kv_transfer_params') or {};prefill_usage=value.get('usage') or {}
                if not params.get('do_remote_prefill') or not params.get('remote_block_ids') or not params.get('remote_engine_id'):raise ValueError('prefill returned no real transfer descriptor')
                record.update(prefill_usage=prefill_usage,transfer=params,prefill_completed_monotonic=time.perf_counter())
                payload={**payload,'kv_transfer_params':params}
            response=links.request(self.server.config['decode'],'POST',path,payload,record['request_id']+'-decode')
            if not streaming:
                body=response.read()
                if response.status==200 and prefill_usage is not None:
                    value=json.loads(body);value['usage']=merge_usage(value['usage'],prefill_usage);body=json.dumps(value,ensure_ascii=False).encode();record['usage']=value['usage']
                self.send(response.status,body,response.getheader('Content-Type','application/json'));record['status']='completed' if response.status==200 else 'backend_error';return
            if response.status!=200:raise ValueError('decode rejected')
            done=False
            for raw in response:
                if links.gone.is_set():raise ConnectionAbortedError('downstream disconnected')
                line=raw.decode().strip()
                if not line.startswith('data:'):continue
                data=line[5:].strip()
                if data=='[DONE]':done=True;self.wfile.write(b'data: [DONE]\n\n');self.wfile.flush();break
                value=json.loads(data)
                if value.get('error'):raise ValueError('decode stream error')
                if value.get('usage') is not None:
                    if prefill_usage is not None:value['usage']=merge_usage(value['usage'],prefill_usage)
                    record['usage']=value['usage']
                self.wfile.write(('data: '+json.dumps(value,ensure_ascii=False)+'\n\n').encode());self.wfile.flush()
            if not done or not record.get('usage'):raise ValueError('decode stream incomplete')
            record['status']='completed'
        except (OSError,ValueError,KeyError,http.client.HTTPException) as exc:
            record['error_type']=type(exc).__name__;record['client_disconnected']=links.gone.is_set()
            try:
                if stream_started:self.wfile.write(b'data: {"error":{"type":"pd_bridge_error","message":"phase request failed"}}\n\n');self.wfile.flush()
                else:self.send(502,dict(error='phase request failed'))
            except OSError:pass
        finally:
            links.close();record['end_monotonic']=time.perf_counter();self.server.log(record);self.close_connection=True


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True);args=parser.parse_args();config=json.loads(args.config.read_text())
    server=Service((config.get('host','127.0.0.1'),config['port']),config)
    try:server.serve_forever()
    finally:server.server_close()

if __name__=='__main__':main()
