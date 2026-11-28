# AgentX点独立审计：先冻结门槛，再读取原件

用于Best最终稳定配置，每点1200秒。代码与CPU反例已验证，连续控制器与物理回调已有实现；完整实机点仍待执行；不能据此宣称正式曲线已通过。

1. 在候选目录之外导出并冻结Validator源码，保存包含全部Python文件SHA的source_manifest；与模型服务运行源码身份分别记录。按examples/agentx-audit-policy.json的agentx_audit_policy_v2冻结20分钟、4网格、P90 TTFT10秒／TPOT50毫秒、资源最大间隔及墙钟偏移变化门槛。策略文件、auditor源码、完整evaluator manifest和DAG policy的SHA必须进入点合同assets。采集器在T0前验证这些资产；独立审计器也核对同一份策略，后验合同不得放宽门槛。示例占位SHA不能启动实测。

   host_clock在T0前冻结owned_backend_http_date_v1、归属后端的health_url、最大绝对偏移、两次偏移变化和观测不确定度。service_platform_config资产绑定选中配置的backend.health_url；不能用任务分发网关或另一台机器的Date代替。示例15秒／2秒／3秒仅是预设策略，须在正式点前用所属节点的只读观测确认；不允许看完点结果后放宽。旧v1策略继续保留在原发行版本，新版本入口明确拒绝。
2. 按原独立cache evaluator保存全部冷启动原件：旧自有进程终态、新进程、完整易失KV后端组（含启用的PD两侧、LMCache、Mooncake）、原生零计数及独立证明。模型运行时、镜像、配置、所有GPU和点cache epoch必须一致。单纯换namespace不算清空；官方算子和任务分发网关不修改。
3. T0前启动全GPU observer，保存ready；保存原生metrics-before原文与HTTP元数据、自有父进程stat和后端进程探针。探针在所属Pod内执行下面命令，PID、start ticks及GPU来自本次归属记录：

```bash
PYTHONPATH=src python3 -m kseo.serving_process_probe \
  --pid "$OWNED_BACKEND_PID" --start-ticks "$OWNED_BACKEND_START_TICKS" \
  --gpu-uuids "$OWNED_GPU_UUIDS" --out "$TASK_ROOT/reports/process-before.json"
```

探针只读/proc和nvidia-smi，不发送推理或清KV。独立审计重算原stat、启动时间、命令摘要、进程父子归属与GPU计算PID；不把单次快照称为三小时稳定性。正式前后必须是同一组关键进程。

每点保存host-clock-before.json／after.json，包含本机wall/monotonic收发时间、健康响应原始Date与完整响应体／SHA。按Date秒级精度及Uvicorn头缓存预留两秒，独立计算后端时钟偏移区间；过大往返或漂移即失败。另保存backend-probe-before.json／after.json，绑定本点、父进程、model_command、原探针SHA、worker真实终态及提交／完成时间。NFS状态可见性延迟只进入探针RPC时间范围，不参与推断节点时差，不修改系统时钟。
4. 用冻结点合同运行serving_agentx_point。完整请求、源ID预算、带时刻的SSE原行、错误体、派发／树事件全部保留；准备payload后、调用HTTP前再次检查截止时间，截止后不新增POST。T1只排空在途请求；随后原生running／waiting归零，再保存metrics-after、后端进程探针、worker状态和父进程stat。连续空闲时长只按原始探针最后观测结束时刻计算，解析／落盘耗时不计入。等待observer至少有一条覆盖排空结束后的GPU样本再停止，监控必须覆盖整个1200秒及排空，不能只覆盖最后一个成功请求。GPU采样及进程探针的后端wall时间必须用独立偏移区间校正后再与控制器窗口比较，并复核GPU本地wall/monotonic漂移；准备阶段留足保守采样前沿，收尾等待校正后的采样尾部。延迟指标仍使用请求侧monotonic原时刻。
5. 外部执行者按examples/agentx-point-audit.json收集这些不可变原件的SHA，生成审计绑定合同。该合同可在原件齐备后形成，但判定策略和代码必须来自T0前冻结资产。运行：

```bash
PYTHONPATH=src python3 -m kseo.serving_agentx_auditor \
  --point "$TASK_ROOT/runs/agentx-c64" \
  --contract "$TASK_ROOT/contracts/agentx-c64-audit.json" \
  --out "$TASK_ROOT/reports/agentx-c64-audit.json"
```

独立结果置measurement_verified=true只表示原始测量及物理证据已核验；latency_slo_pass、错误与业务上线结论分别判断。采集器自己的COLLECTED及measurement_verified=false原样保留，不手改。审计失败保留原件，不能修改合同放宽条件或自动重测有效并发。审计输出放在原始点目录之外。
6. Validator独立重建源hash块token-ID、原out目标预算和Agent依赖／等待，从原SSE判断首输出、usage、完成与错误，不信采集器success标签。TPOT及完整E2E／实际输出分位数分别重算；横轴是后者P90再求倒数，迟完成进入延迟但不进入窗口吞吐。所有错误保留；技术错误不能作为正常SLO饱和拐点。
7. 仅已独立核验的点交给serving_curve.next_concurrency；按预冻结最大步长粗扫，再细化32／16／8／4，不低于4、不重复有效并发。每点先更新同名Best报告，再进入下一点；[连续控制器](agentx-continuous-scan.md)执行物理准备／收尾及报告确认；完整20分钟链路须实机验证。

CPU资格包括真实socket原件及缺失DONE、提前依赖派发、预算改动反例。进程探针另在自有四卡服务上做过一次只读实机核验，覆盖9个关键进程；未发送新推理、未清KV。这些证明不替代最终Best端点、20分钟物理冷缓存或整条曲线资格。
