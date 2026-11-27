# 最终AgentX曲线：执行组件与证据顺序

本步骤用于选定并稳定的Best交付配置。数据范围与重建见[完整DAG资产](../data/final-curve-agent-dag-v1/README.md)，统计、SLO和粗到细步长见[最终曲线口径](tpgs-final-curve.md)。每并发一轮固定20分钟，最小步长4，不重复有效点。

1. 冻结最佳配置、权重／tokenizer、源码／镜像、所有GPU、网关、所选数据与种子。先完成最终full API、真实Claude五类和约定的最终稳定性测试；API之后再次清空全部被测GPU KV、PD两侧及启用的LMCache／Mooncake池，保留独立cache epoch、所有缓存层与新进程／原生零计数证明。
2. 在单独外部合同中冻结source资产、数据独立证明、选型证明、所属父进程和端点身份。observer在T0前启动并确认覆盖全部GPU／原生进程，保存ready证明。examples/agentx-point.json仅是字段模板，不能用示例SHA或缺失身份启动实测。
3. 调用标准库采集入口：

```bash
PYTHONPATH=src python3 -m kseo.serving_agentx_point \
  --config "$TASK_ROOT/contracts/agentx-c64.json" \
  --out "$TASK_ROOT/runs/agentx-c64"
```

4. 入口强制measured、best_final_curve、1200秒及4倍数根并发；没有冷启动证明、父服务身份或资源observer证明不启动正式负载。根树保持完整的fork／join与记录等待，HTTP并发单列。已知静态后继payload仍按图推进，失败计入树及请求错误；不把合成轨迹称为真实工具任务完成。
5. T1停止新POST与新树，在途请求自然排空；单请求总超时通过关闭该请求自有连接生效。保存每条原始request gzip、带接收时刻的SSE gzip、错误体、原生usage和请求／树事件。输出COLLECTED只表示采集结束，measurement_verified始终为false，不据退出0判通过。
6. 外部独立validator从原件重算所有输入／原输出预算、SSE完整性、缓存usage、固定窗口、迟完成及图调度，核对物理冷缓存、全部资源窗口和结束排空后才提升测量资格。客户端并发上限若影响派发，需要技术复核；429／5xx／取消／超时分别保留，不隐藏失败来生成容量结论。[点Validator入口与外部合同](agentx-point-auditor.md)已提供，T0前冻结代码及门槛；完整实机物理绑定与连续粗细控制仍待验证，当前没有正式GPU曲线信用。
7. 每点独立完成后更新同一份Best报告，再按冻结最大步长粗扫定位区间、细化32／16／8／4；无超限点继续加压，资源无法继续时写尚未找到饱和点。点间再次清空全部KV层，不继承API或前一点状态。

CPU证据包含全源DAG独立复核、215条完整流程的虚拟时钟逐请求复现，以及真实CPU socket fixture的SSE／429／总超时／截止后不发请求。它们不提供模型吞吐、实机20分钟或冷缓存信用。正式GPU结论仍以冻结部署上的实际采集及独立证明为准。
