# Qwen3.5 原生Messages边界数据配方

这是给定AWQ模型的合成输入配方，基于工具已附的72K基础fixture重建三类完整模板输入：262142+2恰满262144、262142+原64预算超限、262145+2输入超限。原输入、thinking和输出预算都保持，不裁剪后冒充合法请求。

`recipe.json`记录基础原件及tokenizer文件摘要、正文重复/特殊标记转义/解码规则、原system marker、精确padding过程、目标payload和prompt-ID摘要。使用已附的`serving_prepare_messages_data.py:exact_padding`，对`native_messages_to_chat`生成的messages调用官方tokenizer的chat template，以完整输入长度作oracle。当前converter的该函数与原始配方逐AST相同；正式执行仍先用当前服务`count_tokens`核对，不能只凭历史输入计数通过。

原system marker中的版本/日期仅是输入配方的固定文本，保持它才能重建相同payload；它不标识本轮服务版本。为每次新运行另分配独立request/session/transport ID并冻结其映射。原测量没有作为当前部署的新测量复用，数据本身也不是能力评测集。

实际采集、独立Validator和逐case报告步骤见[Messages边界验收](../../docs/messages-native-boundary.md)。CPU配方/协议兼容核验不等于当前模型/物理验收；正式三case结果需要同一部署的原始count、SSE/错误体、原生计数、全GPU/进程和报告确认。
