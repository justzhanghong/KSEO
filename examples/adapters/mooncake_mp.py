"""通过 LMCache 官方 plugin 接口复用 Mooncake 原生 Python SDK。

可选平台适配器，需要匹配的 LMCache 与 Mooncake；不属于 KSEO 核心依赖。
使用 NativeConnectorL2Adapter 管理对象序列化、三路 eventfd 与读取锁。
"""
from lmcache.v1.distributed.api import MemoryTags,MemorySegment,MemoryResidency
from lmcache.v1.distributed.l2_adapters.native_connector_l2_adapter import NativeConnectorL2Adapter
from mooncake.store import MooncakeDistributedStore
from mooncake_queue_client import MooncakeQueueClient


class MooncakeMPAdapter(NativeConnectorL2Adapter):
    """保留完整 opaque groups；setup 配置和操作日志由外部合同指定。"""
    def __init__(self,params: dict,**kwargs):
        store=MooncakeDistributedStore()
        result=store.setup(params['setup'])
        if result!=0:raise RuntimeError('Mooncake setup failed: '+str(result))
        client=MooncakeQueueClient(store,params['log'],params.get('workers',4))
        super().__init__(client,MemoryTags(MemorySegment.STORAGE,MemoryResidency.REMOTE),type_name='kseo_mooncake_sdk')

    def report_status(self) -> dict:
        result=super().report_status();result['operation_trace']=self._client.audit_status();return result
