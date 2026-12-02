# 原始输出预算与上下文边界

本页为严格预算合同。Kimi Day0 当前按[专用合同](day0-kimi-image-admission.md#3-day0执行与验收)使用原生输出上限缩减。完整输入、原始请求上限和最终 usage 均用于验收。

模型服务层按完整模板计数，再验证原始输出预算；合法请求保留原始`max_tokens`及数值`thinking.budget_tokens`，不能靠缩短预算获得成功或更快结果。输入本身无生成空间，或完整输入加原始输出预算超过原生上下文时，返回400，且不预留admission额度、不转发生成请求。网关源码/配置和官方vLLM Attention、MoE保持原样。

上下文错误使用Anthropic错误外形：`type=error`、`error.type=invalid_request_error`，并附`error.code=context_length_exceeded`供本工具精确归类。其它400不能当预期超限；429、超时、断连和服务错误分别记录。流式请求在验证失败时仍返回JSON错误，不发送伪造的成功SSE。

例如上下文100、完整输入98、调用方预算64应明确拒绝；不能将预算改成2后返回200。完整输入98、原预算2可以正常生成，原生usage须核对输入98、输出2，准入额度最终归零。

核心API的`context_budget`门禁包含：输入恰满、输入超限、输入可容纳但输出预算越界、原预算恰好用满上下文；独立审计读取原始请求、HTTP错误、usage和前后admission计数。令牌限流压力使用预先计算的合法剩余预算，不依赖服务悄悄裁剪。

Messages采集器保留HTTP错误体原始字节的base64与SHA256、Content-Type；读取错误体失败也保留失败，不重试或改报成功。回放审计需同时核对目标tokenizer长度、原预算和真实错误体，不能仅依据状态码或源数据的expected-reject标签排除。

旧冻结版本曾使用输出裁剪，其历史速度与旧API结果保持原版本身份；不能将它们称为本门禁已通过。新实现已有CPU HTTP正反例，真实部署须重新验收API及上下文边界，不能以CPU检查代替模型实测。
