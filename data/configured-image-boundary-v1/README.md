# 四图支持／五图拒绝输入配方

本目录包含320×160的几何合成图、四图和五图两条原始Messages请求及SHA256配方。图中左侧红方块、右侧蓝圆；无业务正文、凭据或模型权重。原输出预算512、thinking关闭、temperature=0。

给定Qwen模型原四图配方完整输入预期336 token，必须在当前部署重新调用官方count_tokens核对；五图被配置上限拒绝，实际输入计数未知。复制输入不获得旧部署的性能、物理或协议通过。

按[验收步骤](../../docs/messages-configured-images.md)在自己的冻结API阶段执行；请求不可直接用于Best最终冷曲线预热。改变模型、processor、模板、图片或数量时重新冻结配方和Validator口径。
