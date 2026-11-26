# Messages速度测试与协议配对

默认速度测试继续使用原来的 completions 路径。需要观察实际 Messages 业务时，冻结负载 manifest 中的 case 可显式设置 `protocol: kseo_messages_v1`，原始请求记录使用标准 `payload` 对象。工作流在同一已登记模型服务基址选择 `/v1/messages`，不修改任务分发网关或模型核心算子。未知协议会在发请求前失败。

采集器保存完整原始 SSE 行及接收时间，首末生成事件包含实际 thinking、text 或工具 JSON 增量，元数据与签名不充当生成 token。实际输入／输出／缓存均取最终后端 usage；独立 Validator 重放原始 SSE 的开始、内容块、结束、计数及计时，不采用 developer 的通过标志，不把事件数当 token 数。仍使用同样的原始统计、固定256输出、指标采集与逐case报告规则。

## 同输入协议对照

`examples/adapters/serving_prepare_messages_data.py` 在模型官方运行环境中使用其 tokenizer 和聊天模板，从基础材料生成 Messages/completions 配对输入。控制器仍仅依赖 Python 标准库；此预处理适配器使用该模型原有 Transformers 环境。模板显式 `return_dict=False`，避免把新版 Transformers 返回对象的字段数当成 token 数。

```bash
<model_python> examples/adapters/serving_prepare_messages_data.py --model <model_path> --source <base_fixture.json> --out <task_root>/data/protocol-pairs --requests 16
```

当前适配器针对已给定 Qwen3.5 模型的原生 Messages profile 与 `qwen35-awq` 服务别名，生成64K／128K、0%／80%／95%、并发8的诊断输入。每条配对请求的实际模板 token 完全相同，输出请求上限256；共享前缀按实际 token 核对，0%正文保留短固定协议框架。生成的数据是 synthetic workload，只有服务运行产生的原始 HTTP 结果才属于 measured。

正式计时前须用实际后端 `/tokenize` 核对模板 token 与计数，确认实际固定256输出，再进行同资源的新部署成对测量。不同协议分别保留 payload、源码、部署与缓存身份；语义校准或单轮诊断不用于宣称已完成最佳部署。不同协议先后复用同一实例会改变缓存状态，性能对照需要各自新部署，不能把热缓存顺序效应算成协议收益。

原网关对两种协议的路由键可能不同，因此对照分别解释协议成本、路由分布和缓存行为；保留原网关源码与路由规则。已有有效速度结果按原身份继续使用。
