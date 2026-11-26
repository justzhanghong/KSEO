"""单机vLLM MP启动握手使用TCPStore，避免共享NFS上的FileStore锁。

可选adapter，仅针对已核验的vLLM 0.34 MultiprocExecutor接口；不属于
KSEO标准库核心依赖。通过distributed-executor-backend显式选择此类。
"""
import json
import threading

from vllm.v1.executor import multiproc_executor as upstream
from vllm.utils.network_utils import (
    get_distributed_init_method,
    get_loopback_ip,
    get_open_port,
)

_initialization_lock = threading.Lock()


class TcpBootstrapExecutor(upstream.MultiprocExecutor):
    """复用原生MP执行器，仅在单机初始化期间选择TCP rendezvous。"""

    def _init_executor(self):
        if self.parallel_config.nnodes != 1:
            raise ValueError('TCP bootstrap adapter仅用于单机，跨机需另行冻结配置')

        def tcp_method():
            value = get_distributed_init_method(get_loopback_ip(), get_open_port())
            print(json.dumps(dict(event='kseo_tcp_bootstrap', distributed_init_method=value)), flush=True)
            return value

        # The native executor passes the selected URI to every worker. Restore
        # its module hook even if initialization fails; no installed file changes.
        with _initialization_lock:
            original = upstream.get_file_store_init_method
            upstream.get_file_store_init_method = tcp_method
            try:
                return super()._init_executor()
            finally:
                upstream.get_file_store_init_method = original
