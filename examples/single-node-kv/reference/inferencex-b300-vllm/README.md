# B300 vLLM 单实例复现参考

来源为用户指定[InferenceX Kimi-K3.1-Pro页面](https://inferencex.semianalysis.com/infx/inference/kimi-k31-pro)中的 **B300 (vLLM)**，硬件为单台8卡B300、单实例聚合部署。检索时关闭best/optimal筛选，避免只看到多机PD曲线。当前仅冻结公开参考，未本地部署或复测。

[catalog.json](catalog.json)记录原始点ID、并发、镜像digest、版本、来源、SHA256及关键参数。每个点保留公开API内的原始`source.recipe.yaml`和标准库可读取的`recipe.json`；不依赖YAML解析器运行部署工具。

| 原始点 | 基准并发 | 复现配置 |
| --- | --- | --- |
| 448041 | 1 | [原件](448041/source.recipe.yaml) / [JSON](448041/recipe.json) / [来源](https://inferencex.semianalysis.com/api/v1/reproduce?id=448041) |
| 448045 | 6 | [原件](448045/source.recipe.yaml) / [JSON](448045/recipe.json) / [来源](https://inferencex.semianalysis.com/api/v1/reproduce?id=448045) |
| 448040 | 12 | [原件](448040/source.recipe.yaml) / [JSON](448040/recipe.json) / [来源](https://inferencex.semianalysis.com/api/v1/reproduce?id=448040) |
| 448042 | 24 | [原件](448042/source.recipe.yaml) / [JSON](448042/recipe.json) / [来源](https://inferencex.semianalysis.com/api/v1/reproduce?id=448042) |
| 448043 | 48 | [原件](448043/source.recipe.yaml) / [JSON](448043/recipe.json) / [来源](https://inferencex.semianalysis.com/api/v1/reproduce?id=448043) |
| 448044 | 64 | [原件](448044/source.recipe.yaml) / [JSON](448044/recipe.json) / [来源](https://inferencex.semianalysis.com/api/v1/reproduce?id=448044) |

公开测量来自2026-11-12的InferenceX commit `75b1a3c7b745ddf77f79d00fc3a4c939bbcf8774`，镜像`vllm/vllm-openai:kimi-k31-mc@sha256:f81998764e8594d71b40788c5285ae112acf9230129d5d0d238b5df83da5acf6`，指纹vLLM `0.1.dev24218+g78e9a0c28`。外部基准为AgentX公开trace、3600秒，各点配置包括不同DSpark token数量、EP、图捕获及CPU内存预算，不把一个点的性能或参数套用到全部并发。

原件含**synthetic rejection**与preview草稿，属于吞吐测量参考，不能直接提供用户服务或进行精度验收。原始SimpleCPUOffloadConnector按rank保留的CPU内存也属于实例独占资源，不是跨实例共享池。

Day0不要求执行这六个公开点或另起新部署复现；本目录只用于参数来源核对。`language-model-only`等与上线验收冲突的参考项不得进入正式服务；实际配置应优先保证API、图文、真实采样、完整上下文和稳定性。参考原件保留原字节与摘要，不当作部署命令直接使用。

当前[服务配置](../../README.md#单实例参数的重要参考inferencex-b300-vllm)先以448044为参数候选，采用真实采样、正式K3.1草稿、图文、原生Dynamo及独立Mooncake CPU池；每一项与原始配置的差异均记录在上级README。它不是原始数据点的严格复现，尚无正确性、容量或加速结论。已有多机PD六点仍保留在`examples/kimi-k31-b300`，互不覆盖。
