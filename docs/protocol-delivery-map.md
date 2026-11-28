# 协议交付逐项核对

Day0及Best最终稳定配置必须逐条记录以下18项，不能用“核心API11项通过”或“Claude五类通过”代替整个业务清单。优化阶段继续遵守完整输入≤100000；原生边界留最终稳定后测试。每条写清模型源码、模型文件、镜像、有效配置、部署ID和实际GPU，保存原HTTP/SSE、请求原预算、原生计数及资源证据。报告中未测项留空。

| 编号 | 要求 | 独立核对重点 |
|---|---|---|
| messages_nonstream | Messages非流式 | message/id/model/role/content/stop_reason/usage实际字段 |
| messages_sse | Messages流式 | message_start、内容块与delta、message_delta、message_stop的真实顺序 |
| tool_roundtrip | 工具往返 | 实际tool_use、完整参数JSON、匹配tool_use_id的tool_result及续轮结果 |
| thinking | 推理字段 | thinking与text块分开，保留调用方原推理预算 |
| usage | 用量 | input/output/cache字段按实际后端合同回填，未知不填0 |
| stop_reason | 结束原因 | 原max_tokens预算触发的截断、end_turn及tool_use分别核对 |
| cancel_release | 取消释放 | 真实已生成流取消，准入及各实际引擎running/waiting释放 |
| context_error | 上下文错误 | Messages完整模板和原输出预算；合法原生边界及typed超限拒绝 |
| rate_limit_error | 限流错误 | 真实容量429、正确错误体和请求ID，仍计失败分母 |
| internal_error | 内部错误 | 真实原生引擎故障、非流式500及生成后的唯一SSE error，不伪造message_stop |
| dual_metrics | 双metrics | /metrics与/v1/metrics字段、语义和实际数据源一致 |
| native_timing | 原生计时 | 真实TTFT及ITL计数增量，不用客户端派生值冒充原生统计 |
| cache_reuse | 缓存复用 | 冷、复用、独立对照及实际cache usage／原生计数 |
| claude_text | 真实Claude文本 | 指定本机用户的Claude Code副本，实际简单任务与结果 |
| claude_image | 真实Claude图文 | 原图片请求、实际识别结果和协议；不代替300图容量 |
| claude_tool | 真实Claude工具 | 实际工具执行与后续模型轮次 |
| claude_cache | 真实Claude缓存 | 原客户端冷／暖／对照请求及实际缓存计数 |
| claude_stream | 真实Claude流式 | 实际增量、首内容及结束事件，无缺失或重复 |

原生故障安排在性能、1200、三小时和最终冷缓存曲线结束后，单独冻结自有目标PID、启动时间、PGID、SID、GPU和命令。完成原件审计与整组释放后，同源码／同镜像／同模型／同有效配置／同GPU的恢复部署使用新ID，重新执行完整API及真实Claude五类。报告分别列“故障发生的原部署”和“恢复后的新部署”；故障传播证据可以沿这条已核实的恢复链引用，不重标为新部署再次发生故障，也不把故障前稳定性改成恢复部署新测。身份不一致时不得继承。

当前Day0已完成一次[实际核对资格](validation/day0-protocol-delivery-v1.json)：17项来自当前恢复部署，内部错误项来自同源码／配置原生故障及之后的独立恢复链。原生六请求、两组Messages限流／取消的80次请求均只读复算一致；真实Claude五类、thinking块、Read工具往返、max_tokens/end_turn/tool_use及Messages原生边界按原件逐项核对。本次核对未新增模型请求，不授予Best当前配置、完整能力回归或生产上线通过。性能负结果和覆盖不足保持原结论。
