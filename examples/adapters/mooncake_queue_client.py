"""可选 Mooncake SDK 的异步队列桥；本模块仅依赖标准库。

实现 LMCache NativeConnectorL2Adapter 公布的 client 协议。SDK 对象由外部
adapter 注入；KV 与 GDN state 始终作为不解释内容的可写缓冲区传递。
"""
from concurrent.futures import ThreadPoolExecutor
import ctypes
import json
import os
from pathlib import Path
import threading
import time


class MooncakeQueueClient:
    """将已 setup 的 SDK client 转为 eventfd/一次性 completion 协议。"""
    def __init__(self,backend,log: Path,workers: int=4):
        self.backend=backend;self.log=Path(log);self.log.parent.mkdir(parents=True,exist_ok=True)
        self.lock=threading.Lock();self.backend_lock=threading.Lock();self.log_lock=threading.Lock()
        self.fd=os.eventfd(0,os.EFD_NONBLOCK|os.EFD_CLOEXEC);self.executor=ThreadPoolExecutor(max_workers=workers)
        self.sequence=0;self.written_records=0;self.completed=[];self.closed=False

    def event_fd(self) -> int:return self.fd

    def audit_status(self) -> dict:
        """HTTP状态可发布的日志水位；不依赖另一个NFS客户端的可见时刻。"""
        with self.lock:
            return dict(pid=os.getpid(),issued_tasks=self.sequence,written_records=self.written_records)

    def drain_completions(self) -> list:
        with self.lock:
            try:os.eventfd_read(self.fd)
            except BlockingIOError:pass
            result=self.completed;self.completed=[];return result

    def submit_batch_set(self,keys: list[str],views: list[memoryview]) -> int:
        return self.submit('store',keys,views)

    def submit_batch_exists(self,keys: list[str]) -> int:
        return self.submit('lookup',keys,[])

    def submit_batch_get(self,keys: list[str],views: list[memoryview]) -> int:
        return self.submit('load',keys,views)

    def submit(self,operation: str,keys: list[str],views: list[memoryview]) -> int:
        with self.lock:
            if self.closed:raise RuntimeError('Mooncake client is closed')
            self.sequence+=1;identifier=self.sequence
            # Capture views until the native call returns; L1 owns the buffers.
            self.executor.submit(self.run,identifier,operation,list(keys),list(views))
            return identifier

    def run(self,identifier: int,operation: str,keys: list[str],views: list[memoryview]) -> None:
        started=time.monotonic();ok=False;error='';bitmap=None;transferred=0;native=[]
        sizes=[];indices=list(range(len(keys)));key_bytes=[0]*len(keys)
        try:
            with self.backend_lock:
                if operation=='lookup':
                    native=self.backend.batch_is_exist(keys)
                    if len(native)!=len(keys) or any(x not in (0,1) for x in native):raise RuntimeError('Mooncake existence query failed')
                    bitmap=[x==1 for x in native];ok=True
                else:
                    if len(keys)!=len(views):raise ValueError('buffer/key count mismatch')
                    buffers=[v.cast('B') for v in views]
                    pointers=[ctypes.addressof(ctypes.c_ubyte.from_buffer(v)) for v in buffers]
                    sizes=[v.nbytes for v in buffers]
                    if operation=='store':
                        exists=self.backend.batch_is_exist(keys)
                        if len(exists)!=len(keys) or any(x not in (0,1) for x in exists):raise RuntimeError('Mooncake pre-store lookup failed')
                        indices=[i for i,x in enumerate(exists) if not x]
                        native=self.backend.batch_put_from([keys[i] for i in indices],[pointers[i] for i in indices],[sizes[i] for i in indices]) if indices else []
                        if len(native)!=len(indices):raise RuntimeError('Mooncake put result count mismatch')
                        transferred=sum(sizes[i] for i,code in zip(indices,native) if code==0)
                        for i,code in zip(indices,native):
                            if code==0:key_bytes[i]=sizes[i]
                        ok=all(code==0 for code in native)
                        if not ok:error='Mooncake put failed'
                    elif operation=='load':
                        native=self.backend.batch_get_into(keys,pointers,sizes)
                        if len(native)!=len(keys):raise RuntimeError('Mooncake get result count mismatch')
                        bitmap=[count==size for count,size in zip(native,sizes)]
                        transferred=sum(count for count,valid in zip(native,bitmap) if valid);ok=all(bitmap)
                        key_bytes=[count if valid else 0 for count,valid in zip(native,bitmap)]
                        if not ok:error='Mooncake missing or short read'
                    else:raise ValueError('unknown queue operation')
        except Exception as exc:
            error=type(exc).__name__+': '+str(exc)
        record=dict(task_id=identifier,operation=operation,keys=keys,ok=ok,error=error,native_results=native,native_key_indices=indices,buffer_sizes=sizes,key_bytes_acknowledged=key_bytes,bytes_acknowledged=transferred,byte_basis='SDK acknowledged bytes into/from new buffers; not network wire bytes',start_monotonic=started,end_monotonic=time.monotonic(),pid=os.getpid())
        with self.log_lock:
            with self.log.open('a') as stream:stream.write(json.dumps(record)+'\n')
        with self.lock:
            self.written_records+=1
            self.completed.append((identifier,ok,error,bitmap));os.eventfd_write(self.fd,1)

    def close(self) -> None:
        with self.lock:
            if self.closed:return
            self.closed=True
        self.executor.shutdown(wait=True)
        try:
            if self.backend.close()!=0:raise RuntimeError('Mooncake close failed; terminal, no retry')
        finally:os.close(self.fd)
