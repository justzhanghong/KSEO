# Day0 业务指定 shape 的缓存命中率测速

本流程适用于任意待交付模型。使用该模型真实 tokenizer、消息模板及工具定义核对**完整输入100000 token、实际输出768 token**，经固定19180的Gateway测整个服务。旧147行矩阵的正文长度与256输出、一次自然命中率测试，均不能覆盖这组业务测试。

| 完整输入 / 实际输出 | Gateway总并发 | 目标实际缓存命中率 | 每个case正式样本 |
| --- | --- | --- | --- |
| 100000 / 768 | 261 | 0%、80%、95%（分别测试） | 每档783 |
| 100000 / 768 | 351 | 0%、80%、95%（分别测试） | 每档1053 |

这是六个独立的有限case，优先纳入`launch_conclusion_tests`，在剩余矩阵之前执行。固定样本不能按Instance数增加。至少900秒的C261稳态、C351三小时回放和1200样本仍分别完成；六个有限case的耗时不能改称这些持续测试。

## 执行步骤

1. 冻结Gateway及所有Instance、GPU总数、模型/镜像/生效配置、协议、数据及独立采集器。将[业务合同模板](../examples/service-acceptance.template.json)的`standard_cache_speed`随外部合同冻结。新Day0业务合同保留该项；历史合同与既有有效结果按原身份只读。
2. 每个case开始前排空，并清空所有可能接收该请求的Instance GPU/CPU KV缓存及共享KV池，保存逐成员清空证明；必要时重启本任务所属服务。清空不止是更换请求ID，不修改网关分发行为。不同缓存档、并发档使用独立数据身份，不能继承上档缓存。
3. 0%档不预热，正式响应的缓存读必须为0。须处理共同模板前缀与同批样本间复用；采用运行时官方支持的独立缓存命名空间、完整前缀隔离等控制方式，实际验证共同模板未造成命中；不能将“目标前缀为0”直接写成“实际命中0”。若必须改变运行时缓存配置，先建立新的部署身份并另记诊断轮次，不能把不同配置混入同一父identity的六档结果或自动当作六档覆盖。
4. 80%/95%档在全层清空后，按当前tokenizer和缓存block粒度准备已缓存前缀及互异尾部；预热覆盖原路由可能命中的全部成员或其真实共享池。预热请求、样本、耗时、缓存写入及后端归属单独保存，不计入正式样本、时延或吞吐窗口。模型层完成缓存准备，不能改网关来保证命中。
5. 使用冻结数据经Gateway执行恰好3×入口并发个正式请求；不因失败补发或覆盖重试记录。固定输出须实际得到768 token；保留原始预算与thinking配置，不能提前截断换性能。记录实际在途、全部成功/失败和超时、各Instance流量、原生响应及资源/排空证据。
6. 逐请求使用实际`cache_read_input_tokens / 完整input_tokens`核对缓存档，并报告token总量加权命中率。80%/95%的block对齐容差在部署前按运行时冻结，示例为1024 token、允许范围最多完整输入的2%；0%始终严格为0。未达到目标时保留实测值，标为未完成该档，不能按目标值命名成通过。需要改容差或配置时新建合同/轮次。
7. 每完成一个case即更新同一份MD/HTML/PDF报告及证据索引。速度表沿用既定列名、顺序和单位；以case名/附注记录100000/768、缓存目标/实际值、总并发、正式/预热样本数、完整拓扑和配置差异，不自行改速度表列。TTFT、TPOT和有真实token时序的ITL分别报告Mean，附样本量及成功率；不把SSE块间隔当ITL。总体吞吐按同一Gateway窗口计算，按卡分母为全部实际投入GPU去重数。

有限case有783个样本时保留case统计及n；在要求至少100成功样本的业务**分桶**表仍标样本不足，不用重复发样本来补分位。

## 独立审计与交付覆盖

平台adapter负责执行清空/预热及原始HTTP、usage、资源采集，原生协议审计器负责生成可核对的`service_request_v1`逐请求记录。`kseo.serving_business`读取冻结合同及业务bundle时，再独立复算六档的长度、样本、实际并发、缓存命中与统计；不会自行发送请求、启动模型或猜测未知缓存。

在`bundle.areas.standard_cache_speed`引用独立evaluator收据（相对路径与SHA256）。收据包含`role=evaluator`、`kind=measured`、与父部署相同的`identity`以及`cases`。每个case包含：

```json
{
  "concurrency": 261,
  "target_cache_hit_ratio": 0.8,
  "requests": {"path": "cache80-c261/requests.jsonl", "sha256": "<sha256>"},
  "evidence": [{"path": "cache80-c261/native-and-resource-audit.json", "sha256": "<sha256>"}],
  "gateway_topology_verified": true,
  "all_members_cache_reset_verified": true,
  "warmup_excluded": true
}
```

`evidence`须索引真实清空、预热、正式HTTP原件和完整成员监控/原生审计，布尔值只能由独立evaluator核实后填写。逐请求记录含实际完整`input_tokens`、原`output_budget`、实际输出、缓存读、计时、状态、tokenizer核对与父部署identity；全部失败请求也必须保留。仅有目标比例或聚合均值不能通过。

审计在`areas.standard_load.cache_speed`给出覆盖结论和各档`statistics`、`slo_passed`。六档缺失、身份/摘要错误、长度或缓存不符时，覆盖结论为证据不足。有限缓存测速完成、性能与生产验收分别记账。100000／768 的 C261 零缓存档在目标和实测峰值均为 C261、最终 usage 确认零缓存读取时，平均 TTFT ≤ 10 秒和平均 TPOT ≤ 50 毫秒均须达标。`ttft_mean_enforced`、`tpot_mean_enforced` 与对应的 `*_mean_meets_reference` 分别记录门槛适用性与实测是否达到参考线。固定列“满足均值SLA”继续显示双时延参考状态。第0章按冻结合同判定。
