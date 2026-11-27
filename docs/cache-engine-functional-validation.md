# 多缓存引擎的功能验收

API与真实Claude缓存复用检查须在测试前声明端点背后的实际缓存引擎数`cache_engine_count`，默认1。原生DP2的两个引擎拥有各自GPU KVCache；第二次相同请求可能被内部均衡到另一引擎，返回未命中。该现象不能直接判作缓存功能错误，也不能据此伪填缓存命中。

API、BSEO局部数值oracle与真实Claude合同分别冻结同一拓扑值。例如：

```json
{"cache_engine_count": 2}
```

功能请求固定为`cold → warm-prime-1 → warm → control`；一般N引擎在cold后添加N−1个填充请求，再发最终warm与独立control。不根据返回值动态重试。每次请求都保留原HTTP/SSE、实际usage及原输入／输出预算；共享前缀的payload完全一致。最终warm必须给出实际缓存读取，cold与独立control仍按原口径核验。所有填充请求也必须通过协议、完整输入及usage检查；不能只检查最后一条。

这只改变功能检查的预先声明步骤。API结束后，性能点仍须完整重启所有自有KV层并重新出具零计数证明；不能把这些填充当作速度或最终20分钟曲线的预热。网关策略、模型协议实现及官方Attention/MoE无需修改。

## 独立验收

- API独立审计比较T0前保存的配置与合同引擎数，逐份读取所有原始响应，核对填充请求与cold的完整payload相同；不能缩短max_tokens。最后warm仍须真实命中，独立control仍须未命中。默认1引擎保留原三次非流式调用。
- BSEO局部数值检查保留原cold/warm两相位及原校准门槛；每个额外填充相位独立应用相同数值与功能门槛。不能把更多低误差填充样本并入主样本均值，稀释原cold/warm回归。对照归档、原输入与输出预算不改。
- 真实Claude副本按同一固定相位执行简单缓存任务，核对每次实际答案、原生usage及实际system前缀。最终warm相对cold／control的缓存增量仍须至少512 token；填充阶段的答案、usage或前缀错误同样不能通过。
- 新计数与步骤只支持当前工作流新版验证器。既有冻结实验保留原验证版本和真实结果，不将新逻辑热替换进运行中实验。

BSEO局部oracle在20个原样本时应保留`cold_warm_responses=40`，并明确填写：

```json
{
  "cache_engine_count": 2,
  "samples": 20,
  "cold_warm_responses": 40,
  "priming_responses": 20,
  "total_responses": 60
}
```

新增CPU资格使用真实本地socket模拟两个独立缓存，引擎轮转时第二次未命中、第三次命中；反例覆盖改动填充预算、事后变更引擎数、最终warm不命中、坏填充答案／usage／前缀，以及数值回归被更多好样本稀释。它们不证明真实DP模型、Claude或最终部署已通过，实机结果须另附原始证据。
