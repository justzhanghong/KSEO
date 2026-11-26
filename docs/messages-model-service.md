# 模型服务层的Messages协议

任务分发网关使用指定原文件的逐字节副本，不修改路由、协议或metrics实现。每个vLLM模型服务（PD时为完整P/D逻辑服务）的入口负责Messages到官方Chat Completions的转换。

```mermaid
graph LR
  C["客户端"] --> A["全局准入：Messages原样透传"]
  A --> G["未修改的任务分发网关"]
  G --> M["模型服务入口：HTTP协议转换"]
  M --> V["原生vLLM或P/D服务"]
```

模型服务入口配置`service_role=model_service`、`messages_model_profile=qwen3_5_native_v1`。全局准入配置`messages_passthrough=true`，不能同时设置转换profile；其count_tokens与SSE原样转发。双metrics通过`metrics_registry_url`只读查询原网关既有`/gateway/backends`登记表，再由独立组件采集所有实际登记的模型服务；包括不健康后端，失败显式返回502，移除后恢复。固定配置可用`metrics_backends`。不改动任务分发网关。

图像和Read工具返回的图像保留实际字节，转换为官方image_url格式；图文服务须启用官方视觉路径，不能继续language-model-only。Claude Code的inline system合并到首条system，保持系统角色及相对次序，符合原模型模板。adaptive／enabled启用原生thinking，disabled关闭；显式budget使用官方thinking_token_budget。effort转交原生reasoning_effort，具体效果由模型决定，不承诺Claude同等预算。仅支持keep-all上下文语义，不静默丢弃其他上下文编辑。

接口代码与CPU协议检查不能代替真实模型验收。最终仍须在完全相同源码／配置身份下完成Claude Code文本、图文、工具、缓存复用和流式五类真实测试、完整API、有效既有速度及必要代表性复验、1200稳定样本与独立复现。原网关的历史修改版只作旧实验记录，后续部署不得引用它们。
