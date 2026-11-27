# BSEO逐点冷缓存

每个性能／TPGS点，包括首点和每个并发档位，都从空KVCache开始。当前实现对每点重启整个自有易失缓存后端组，覆盖全部模型实例／PD两侧、LMCache L1与Mooncake L2。原网关源码、分发配置和前端进程不变，先等待健康、冷却结束及请求排空。后端清空期间仅暂停本测试部署自有网关进程，后端就绪后恢复同一PID，避免重入探针在计时前产生KV；不改变网关源码、配置或协议。逻辑部署ID固定；每点另记独立cache epoch和真实后端PID/start ticks。

0%／80%／95%是本点负载的共享前缀目标。正式请求从空缓存开始，点内自然产生的复用如实统计；不额外预热，也不要求整点命中率始终为0。

## 配置

BSEO父合同新增必需的`cache_start` adapter，指向选中配置的生命周期入口。控制器传入`KSEO_SERVING_STAGE=cache_start`和`KSEO_CACHE_POINT=<case_id>`：

```json
{"command":["python3","-m","kseo.serving_search","--config","<search_contract>"],"timeout_seconds":3600}
```

平台profile提供以下声明。组件名须与实际`serving_group`一致，group文件也须进入父合同assets。摘要分别以`file_digest(group_path)`和`kseo.serving_verification.worker_argv_digest(profile['backend']['argv'])`计算：

```json
{
  "benchmark_cache_start": {
    "mode": "owned_volatile_group",
    "storage": "volatile_only",
    "quiesce_owned_gateway": true,
    "group_sha256": "<sha256_of_exact_group_json_bytes>",
    "backend_argv_sha256": "<worker_argv_digest_of_backend_argv>",
    "cache_components": {
      "gpu": ["model-A", "model-B"],
      "lmcache_l1": ["lmcache-A", "lmcache-B"],
      "mooncake_l2": ["mooncake-master"]
    }
  }
}
```

无外部池时只声明GPU层；有外部池时全部相关层均须覆盖，Mooncake地址必须指向同组自有主服务。当前实现拒绝未知外部／持久池；这些场景需要完整且独立验证的清理adapter，不能假定重启模型已清空外部存储。不得停止其他任务或清理他人的池。

## 候选搜索与历史数据

新的实测候选搜索合同必须声明：

```json
{"point_cache_isolation":true,"require_candidate_api":true,"repeat_groups":3}
```

每个候选profile同样提供上面的完整缓存层声明，后端组须由父合同冻结。API及局部oracle通过后，每个case依次执行独立清空、启动本点observer、发送请求、停止observer和独立校验。每点保存自己的epoch、后端进程及监控窗口，复用旧进程、错误case/epoch、缺层、提前发送或缺少任一点监控均不能通过。

监控启动和停止以控制器主机的monotonic时间包围请求窗口；不把远端NVML墙钟当成与客户端自动同步。最终Best验收要求全部合法benchmark点各自的监控phase，以及稳定性监控；旧的整段benchmark标签不能填补缺失点。

新实测trial不能关闭该门禁。完整历史trial可按冻结合同继续只读审计和复盘，结果明确保留原缓存协议，不改成逐点冷曲线。最终矩阵支持点边界暂停；搜索保留trial边界暂停，中断trial不原地重试。

## 控制与验收

每点执行：范围／冻结输入核对 → 旧后端组退出 → 同配置启动全部模型和缓存组件 → 原网关恢复 → 独立清空验收 → observer与closed-loop正式请求 → 停止该点observer → 独立复核raw绑定和监控窗口 → 更新报告。中断点保留，不在热缓存状态静默重试。

`cold-start/`保存group原文、旧／新worker状态、全部组件启动日志、原生metrics、网关恢复观测和manifest。独立evaluator核对真实退出、新PID/start ticks、相同argv、全缓存层覆盖，以及计时前running／waiting／生成token／TTFT计数／ITL计数均为0。

正式raw包含`deployment_id`、`cache_epoch`、`cache_start_sha256`，请求必须晚于清空验收。不同点不能复用后端进程或epoch；缺层、非零计数、错case、摘要变化及提前发送均拒绝。重置metrics或更换namespace不等价于清KV。

重启、恢复和编译耗时单列，不进入首条正式请求至最后终态的性能窗口。TPGS继续使用实际输入加输出token、实际窗口及实际GPU数；速度表列保持不变。

历史速度按原版本／缓存协议继续有效，无本点清空证据的历史数据不能改称新冷缓存曲线。CPU验证、真实GPU逐点清空资格及最终Best完整验收分别记录，不以CPU通过宣称模型已验收。

主动取消证据同时保存取消前的RUNNING状态、worker记录的取消时间、实际退出和下一组启动时间。受控SIGTERM可能使组返回非零退出码；只有完整身份与时间链成立才接受该退出，已有失败或缺取消记录仍拒绝。

有网关时，合同必须显式声明`quiesce_owned_gateway=true`。控制器先确认全部后端健康且排空，再以PID/start ticks/argv绑定暂停本部署自有网关；整个自有后端组重启后，在finally中恢复同一进程。暂停前、停止态和恢复态的原始proc文件进入独立验收；恢复后的原生推理计数仍须为0。该操作仅属计时外测试生命周期，不改网关代码、配置或请求转换。

若控制器在暂停区间异常退出，后续cleanup仅在PID/start ticks/argv仍属于本部署时先恢复该自有网关，再停止其进程组；不操作其他部署或复用后的PID。

## 独立复现的冷点

BSEO的新部署复现仍先完成核心API验收；验收后、复现case计时前，再重启整个自有易失后端组，清空GPU与配置中的外部KV层。使用同一复现部署的独立epoch和PID/start ticks证据，原网关保持同一进程及原配置。随后启动独立监控、测量一个合法case、停止监控，从raw复核请求绑定和统计；API验收不会预热这次性能点。

`reproduction.cache_start`和`reproduction.observation`内的目录相对于父run目录，`directory`及`api_directory`仍按既有复现stage路径处理。清空时间单列，新的性能请求使用独立复现run ID并记录parent run ID；失败保留原证据，不覆盖或原地重试。

该路径有CPU正负例，且已通过独立的实际复现入口资格：新部署先完成核心API11，之后清空全部配置KV层并独立监控1K并发1十请求，最终清理核验八GPU无计算进程。候选搜索入口也另行通过四个64K／128K冷点60请求及API11／原60响应oracle。各自绑定执行源和原始证据，详见[实际入口资格](cold-entry-qualification.md)。这些结果不代替最终完整矩阵、1200、真实Claude五类和最佳配置验收。当前已冻结的搜索和历史数据保持原身份。
