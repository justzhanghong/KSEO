# GLM-5.4 图片准入决策

2026-12-29 根据用户提供的《GLM-5.4 图片限流规则调研》复核。采用[特定模型调研流程](../../../docs/day0-model-research.md)。目标为 GLM-5.4 在线多模态理解。筛选仅纳入目标模型调用入口和明确适用于该接口的通用条款。按平台合并 12 个入口。其他模型、文件上传与示例均单独标注。原始报告及检索记录随本次任务归档。

| 来源 | 张数 | 单图 | 宽高 | 格式与条件 |
|---|---|---|---|---|
| 智谱、Z.ai [1–4] | 多图，未单列 | 5M 以下 | 各 ≤6000 | 通用字段 JPEG、PNG。其他型号的固定张数排除 |
| 百炼 [5] | ≤50 | <5 MB | 各 ≤6000 | JPG、JPEG、PNG。公网 URL 或 Base64 |
| 华为云 [6–9] | ≤50 | 5 MB 上限 | 各 ≤6000 | JPEG、PNG |
| 方舟 [10] | 受上下文限制 | ≤5 MB | 通用条款有条件 | 通用格式含 WebP。Base64 请求体 ≤64 MB |
| T-Systems [11] | ≤10 | 未列 | 未列 | 未列 |
| FPT [12] | ≤64 | 未列 | 未列 | 仅见 PNG 示例 |

## 选择记录

用户指定百炼。来源 [5] 的“多模态理解 / 图片输入”直接列明目标型号和三项上限。按请求累计所有消息含历史和工具内容，重复图逐次计数。按原文件字节严格小于 5,000,000 执行，宽、高分别允许至 6000。静态 JPEG、PNG 沿用该条款。按用户要求额外接收静态 WebP。以实际解码的文件类型和帧状态核对声明。

本机使用内嵌 Base64，网关完整请求体阈值 336,000,000 字节，覆盖 50 个最大合法文件的标准 Base64 编码及 JSON 开销。此阈值和内嵌传输是本地配置。模型总上下文、输出与显存仍独立约束合法组合。未发现百炼该段单列长宽比或整包限制，保留为文档缺口。以 vision.py 经过统一入口的实测结果记录可用范围。

## 核查链接

1. [智谱 · 对话补全](https://docs.bigmodel.cn/api-reference/模型-api/对话补全.md)
2. [智谱 · 异步对话补全](https://docs.bigmodel.cn/api-reference/模型-api/对话补全异步.md)
3. [Z.ai · Chat Completion](https://docs.z.ai/api-reference/llm/chat-completion.md)
4. [Z.ai · GLM-5.4](https://docs.z.ai/guides/llm/glm-5.4)
5. [阿里云百炼 · GLM 智谱](https://help.aliyun.com/zh/model-studio/glm-zhipu)
6. [华为云 · OpenAI 兼容接口](https://support.huaweicloud.com/model-call-maas/model-call-021.html)
7. [华为云 · MaaS 标准 API V2](https://support.huaweicloud.com/model-call-maas/model-call-019.html)
8. [华为云 · Anthropic 兼容接口](https://support.huaweicloud.com/model-call-maas/model-call-022.html)
9. [华为云 · 图像理解](https://support.huaweicloud.com/model-call-maas/model-call-011.html)
10. [火山方舟 · 图片理解](https://console.volcengine.com/ark/region%3Acn-beijing/docs/image-understanding)
11. [T-Systems · GLM 5.4](https://docs.llmhub.t-systems.net/models/t-systems/GLM-5.4/)
12. [FPT Token Factory · GLM-5.4](https://factory.fpt.ai/models/glm-5.4)
