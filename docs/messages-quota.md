# 真实Messages配额与取消验收

Day0和Best都在模型服务与统一入口分别执行真实请求验收。测试只改变已授权模型服务的负载，任务分发网关与官方Attention／MoE源码保持不变。先完成完整API及版本身份确认，再冻结专用配额合同；测试结束后逐项写入报告。

1. 从实际服务的`/v1/messages/count_tokens`保存请求、响应及摘要，保留原生上下文总预算，不裁剪`max_tokens`或thinking预算。
2. 冻结模型、部署、镜像、源码、全部自有GPU、原生引擎ID、原始payload、两个入口、独立采集与审核器摘要。配置`native_engine_ids`与`served_model`；每个引擎必须分别提供running和waiting序列，缺失、重复、非有限值或外来引擎均拒绝。
3. 每入口发送一个冻结并发队列，预期准入量为`min(max_requests, max_reserved_tokens // native_context)`。队列长度必须大于此值；已准入请求必须真实生成，再主动取消，其余请求核对typed429。部分生成后取消不算成功生成。
4. 独立监控全部自有GPU、关键进程、两层准入与原生队列。结束后持续检查排空，确认请求槽位及token预留释放；保留内存／文件描述符趋势，不能因此断言不存在所有类型的内存泄漏。
5. 只读审核原HTTP／SSE、计时、预算、计数、物理窗口与释放证据，逐入口更新MD／HTML／PDF，之后才能进入受控故障及独立恢复流程。报告失败时保留已测原件，修复报告流程，不重发有效队列。

```bash
PYTHONPATH=src python3 examples/adapters/serving_capture_messages_quota.py \
  --contract <frozen_quota_contract.json> --phase model-service --out <new_raw_directory>
PYTHONPATH=src python3 examples/adapters/serving_audit_messages_quota.py \
  --contract <frozen_quota_contract.json> --phase model-service \
  --run <new_raw_directory> --out <independent_report.json>
```

统一入口使用合同中的`gateway-entry`阶段，并使用新的原件目录。合同需要`real_messages_quota_v1`格式，包括`identity`、`assets`、`capture_sha256`、`auditor_sha256`、`native_context`、`max_reserved_tokens`、`max_requests`、`native_engine_ids`、`served_model`、`phases`、计时／排空策略、`observation_urls`与独立`reference_contract`。`phases[].requests[]`包含原payload、实际分词证明及请求ID；`reference_contract`绑定已通过的full API、父部署及本轮重新采集的全部物理资源范围。使用者必须先生成并冻结这些真实合同，不能把示例配置当作实测或绕过已有资源锁。

源码和合同变更后按新版本记账。公开通用适配器的CPU检查与既有冻结部署上的真实测试分别记录；不把旧部署结果重标为后续公开提交的新测量。该专项不替代1200样本、三小时、TPGS曲线或平台能力验收。

短时配额测试可选择`examples/adapters/serving_observe_buffered.py`作为observer：采样与文件写入、停止文件检查分离，完整原始行保留在内存，结束后一次追加落盘。第一条原件在ready前可见，仍需原独立审核器核验所有GPU、进程、健康及采样间隔；不放宽15秒门槛。此适配器限定1800秒与256MiB缓冲，超限明确失败，适用于短时功能验收，不用于三小时回放。CPU模拟慢存储不等于实际模型或物理范围通过；保留每轮真实失败并使用新合同记录后续验收。
