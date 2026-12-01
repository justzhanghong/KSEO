# 当前五台B300昼夜伸缩：vLLM与本机Mooncake池联动

总预算为**5台八卡B300**，当前可用恢复为**5台**，按5台设计；实际分配和机器身份仍需核验，每天使用`Asia/Shanghai`时区。固定入口为原生Dynamo Frontend 19180。每台运行一个TP8模型副本，并贡献一份本机CPU provider容量；每台的实际硬件、地址和权限到位后分别冻结。`b300-01`等为逻辑名称，尚未绑定真实机器。

| 时间窗 | 完整模型副本 | GPU总数 | CPU provider数量 | 按每机2TiB候选计算的名义池容量 |
| --- | --- | --- | --- | --- |
| 07:00 ≤ 时间 < 22:00 | 5 | 40 | 5 | 10TiB |
| 22:00 ≤ 时间，或时间 < 次日07:00 | 1 | 8 | 1 | 2TiB |

时间窗每天适用，包含周末。夜间保留一个常驻节点，其余4台在核验资源释放后交还其他用户。此处固定日间5台，覆盖此前“白天按负载在1–6台之间伸缩”的建议；Dynamo继续进行负载和GPU缓存感知路由。当前策略不允许Planner独立删除GPU worker后留下CPU provider。跨机模型/provider联动执行器尚未配置，不能将本目录称为已实现自动部署或无损伸缩。

## 生命周期与控制面放置

原生Frontend、发现/事件服务和Mooncake Master放在夜间保留的节点，独立于4台可退役机器。所有模型worker使用同一Dynamo服务发现范围和同一个Mooncake Store集群；每台provider向共享Master注册。5个独立单机准备包各自创建的UUID namespace、Docker bridge和Master，不会自动合并为这个拓扑。跨机RDMA网络按用户确认的RoCEv2准备；实际服务发现、可达地址、NIC/GPU/NUMA/GID映射和网络配置需在执行器接入时冻结。

每台的“模型副本＋本机provider”作为一个资源生命周期单元，按顺序联动。同步生命周期不要求同时给两个进程发送终止信号。

启动顺序：

1. 取得该机的独占资源分配并核对任务归属；确认此前实验已完成交接。
2. 启动本机provider，核对共享Master注册、CPU池分配及原生PUT/GET自检。
3. 加载目标与DSpark草稿权重、完成预热，启动并注册原生vLLM worker。
4. 经固定Frontend完成真实推理和共享KV检查后计为Ready。记录desired、registered、Ready数量，启动进程不直接算就绪。

退出顺序：

1. 用原生Dynamo/部署平台机制将目标worker撤出新请求分配，Frontend和常驻worker持续运行。
2. 保持本机provider可用，等待该worker的在途文本、图文、工具和流式请求结束，再停止vLLM及全部rank进程。
3. 用实际SDK支持的原生卸载/退出机制撤销本机provider的segment，处理其他节点仍在进行的KV读写和有效租约，等待其安全完成。仅排空本机模型请求不能证明远端KV I/O已结束。
4. 关闭本机provider，释放贡献的CPU内存、pinned/RDMA注册内存和连接。所有退役节点的自有辅助进程也进入退出流程，防止自动重启重新占用资源。
5. 独立核对本任务GPU进程/显存、CPU RSS与锁页内存、Store segment注册、端口及自有容器均已释放，保存原件后才标记可交还。日志和模型文件按归属保留，不能用全局清缓存或终止他人任务替代资源核验。

常驻节点的模型和provider继续运行，所以夜间仍有一份CPU池。原单机`stop-instance`只为A/B跨进程缓存复用诊断保留池；它不满足这里的生产退役与机器交还条件。原脚本固定120秒停止上限也不能作为长请求无损排空的证明。

## KV失效与版本边界

默认允许退役4台上的缓存失效，缺失前缀通过原生vLLM connector回退重算；不要求将日间10TiB容量全部迁移到夜间2TiB容量。保留节点上的有效缓存继续使用，次日新增池从空segment开始贡献容量。实际缓存命中、TTFT变化和回退正确性分别验收，不能把缓存失效当作推理请求失败或数据已经迁移的证明。

[Mooncake当前原生API文档](https://github.com/kvcache-ai/Mooncake/blob/main/docs/source/api-reference/python/mooncake-store.md#unmount_segment)描述segment卸载宽限期：停止接收新分配、在宽限期保持可读，然后卸载/释放内存。这是当前上游文档，**不证明模板固定的SDK 0.3.14具备同名接口或相同语义**。本次未能通过预期的`v0.3.14`源码tag确认这些接口；后续必须从实际安装wheel/源码和镜像预检，再验证远端读写、元数据失效及资源回收。现有provider的`store.close()`只是退出入口，不能单凭调用或退出码认定安全退役完成。

若固定版本不能完成安全卸载与缺失重算验收，选择包含官方修复的运行时/SDK组合并重新冻结身份，不改官方Attention/MoE核心算子，也不修改任务分发网关。当前跨机缓存池退出、实时排空和资源交还状态均为未测。

## 07:00与22:00的口径

离线策略在07:00将目标切换到5，在22:00切换到1。实际权重加载、CUDA Graph预热、请求排空及segment卸载需要时间，目标时刻不等于全部副本已Ready或机器已释放。

若要求07:00前5台全部Ready，应在实测启动提前量内取得4台机器的资源授权；若要求22:00准时交还，应按实测最坏排空/卸载耗时提前撤出4台新请求分配。`prewarm_lead_seconds`和`drain_lead_seconds`在策略中保留`null`，待测后冻结，不填一个未经验证的提前量，也不提前占用其他用户的机器。延期必须记录实际Ready/交还时间及原因；未释放不能报交还成功。

## 现在可用的离线计划

[five-node-daynight.json](five-node-daynight.json)冻结当前策略。[plan.py](plan.py)只计算目标和生命周期顺序、写入独立准备包；不连接服务器、调用Planner、分配内存或启动模型。

```bash
python3 examples/single-node-kv/elastic/plan.py \
  --at 2026-12-01T07:00:00+08:00 --task-root "$TASK_ROOT"
python3 examples/single-node-kv/elastic/plan.py \
  --at 2026-12-01T22:00:00+08:00 --task-root "$TASK_ROOT"
```

输出位于`$TASK_ROOT/daynight-plans/日期_秒_UUID/`，包含原策略、目标计划和SHA256。省略`--at`按当前时间计算，时区不依赖执行主机；省略`--task-root`仅打印JSON。状态始终为`plan_only_not_executed`，`nodes_to_release`是期望退役清单，不是实际交还凭据。

计划附带原生Planner预算映射供以后接入核对：日间`mode=agg, min_endpoint=5, min_gpu_budget=max_gpu_budget=40`；夜间为`1/8/8`。这些字段不会由本工具提交。依据[官方Planner配置](https://docs.nvidia.com/dynamo/dev/reference/components/planner-configuration)，最小副本数和GPU上下限需要一致；仅改`min_endpoint=1`不代表夜间只运行1台。实际伸缩由联动生命周期执行器统一管理，Planner的单独执行在相关验收前保持禁用。

## 上线前需要完成的伸缩验收

- 日/夜边界、跨日、周末、控制器重启和重复调度下，期望副本数保持5/1，两个进程的期望状态一致。
- 1→5过程中常驻API持续服务；4台均完成权重/草稿校验、池注册、真实推理和缓存复用后才计Ready。
- 5→1覆盖在途流式/工具请求和跨节点Store读写；摘流、排空、卸载、重算及实际交还均有独立证据。按261/351及业务100000/768 shape测缩容前后行为；伸缩扰动测试与正式冷缓存速度表分开记账。
- 用“数据只存在于退役provider”的前缀验证失效与重算；保留API输出正确、无悬空读、无永久重试/卡死，不将共享KV当作在途生成状态自动迁移。
- 退役4台的GPU和CPU池占用确实释放；机器重新分配给其他用户后，本任务不得访问其新进程、清理其材料或自行重新启动。次日必须重新取得分配。
- 节点启动失败、provider卸载失败、排空超时、Master故障和调度错过时，保留真实状态并记录失败，禁止用目标数字或进程退出0冒充副本就绪、容量达标或资源交还。

后续仍需完成真实节点绑定、原生跨机执行器、调度持久化、所选镜像的能力预检及上述实机验收。当前交付为策略、离线计划和验收流程，不是自动伸缩已通过的报告。
