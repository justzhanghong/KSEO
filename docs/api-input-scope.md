# API输入范围与测试阶段

Day0和Best最终稳定部署使用`input_scope: full`（缺省也是full），保持原生上下文配置，完成原生输入恰满/越界、输入加原输出预算越界，以及接近原生最大长度的合法生成。不能用优化阶段结果替代最终上线验收。

Best优化合同使用`execution_phase: optimization`。所有API生成请求的完整输入也必须≤100000 token；性能case与局部oracle遵守相同上限。候选API配置明确设置：

```json
{
  "input_scope": "optimization",
  "max_generation_input_tokens": 100000,
  "context_length": null,
  "short_payload_file": "/path/to/short.jsonl.gz",
  "short_payload_sha256": "冻结文件SHA256",
  "long_payload_file": "/path/to/96k.jsonl.gz",
  "long_payload_sha256": "冻结文件SHA256",
  "load_probe_prefix_ids": [1234]
}
```

部署前将`context_length`填为经实测核验的原生上下文整数，并用实际模型tokenizer制作和冻结路径及ID对应的资产。选择与性能负载首token不同的API专用普通token前缀。部署前核对文件摘要及首条实际完整ID，输入长度包含该前缀，不能把128K文件继续作为优化期token-limit请求。输入过长直接失败，不裁剪。

Messages请求在发送生成前调用模型服务的`/v1/messages/count_tokens`，同一转换及模板计算完整输入；control、cold、warm、stream分别计数。错误模型探针用已服务模型计算同一输入，再按原错误模型发验收请求。Completions使用完整token ID计数；取消压力组保存实际请求payload。独立审计重读请求、tokenize响应及usage，不采信collector的长度或PASS。

优化期仍测全部11类API门禁。上下文预算用短输入N与原预算`context_length-N+1`测明确拒绝，用同一短输入与原预算2测正常生成；不缩小模型原生context_length，不降低调用方输出或thinking预算。`native_input_boundary_deferred: true`明确说明尚未验收原生最大输入边界；该范围内通过不表示完整上线通过。

选出最佳配置并稳定后，冻结新的最终合同和full范围API配置，以同一选中部署参数做完整原生边界、长输入、1200样本、3小时及真实Claude Code测试。优化合同到搜索审计完成即结束，不自动执行最终阶段；最终部署和最终API入口拒绝optimization范围，不能绕过补测。

范围守卫与独立审计先用CPU／合成HTTP验证，再按新冻结合同做目标模型实机验收。网关和官方Attention／MoE算子沿用原实现。
