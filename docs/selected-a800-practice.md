# Qwen3.5-35B在8张A800上的选定配置

> 2026-12-01业务负载已更新：后续标准／稳态为总C261、回放为总C351。本文已有21／52并发结果属于历史负载，只保留原身份；不能作为261／351验收证明。

更新：2026-11-29。以下是BSEO所测候选中选定配置的实际原生参数；Day0自己的4卡TP4测量保留独立条目。模型为cyankiwi/Qwen3.5-35B-A3B-AWQ-4bit，官方vLLM 0.34.0，8张A800 80GB。权重配置实际为compressed-tensors／pack-quantized W4A16、group 32，沿用原生自动识别。

| 配置 | 实际值 |
| --- | --- |
| 原生并行 | DP2×TP4，EP8，mp执行器，单API server |
| 上下文 | 262144总token，含模板、输入和原输出预算 |
| 调度 | 每引擎max-num-seqs=64，max-num-batched-tokens=8192 |
| 图捕获与显存 | max-cudagraph-capture-size=64，gpu-memory-utilization=0.90 |
| GPU KVCache | 官方prefix caching，mamba-cache-mode=align |
| 外部共享池／投机解码 | 当前选定配置均未启用 |
| 图文 | 每请求最多4图，视频配置0；4图正常和5图拒绝已验证 |
| 模型服务准入 | max_requests=128，max_reserved_tokens=8388608 |
| API语义 | 原生qwen3推理字段、qwen3_coder工具解析及prompt token details |

同一台机器的实际通信设置为GLOO_SOCKET_IFNAME=lo、NCCL_SOCKET_IFNAME=lo，CUDA_VISIBLE_DEVICES=0,1,2,3,4,5,6,7，OMP_NUM_THREADS=1，TOKENIZERS_PARALLELISM=false。多机部署须按实际互联重新配置和验收。路径替换后使用以下原生启动参数：

```bash
'<python_path>' -m vllm.entrypoints.cli.main serve '<model_path>' --host 0.0.0.0 --port 18801 --served-model-name qwen35-awq --tensor-parallel-size 4 --max-model-len 262144 --max-num-seqs 64 --max-num-batched-tokens 8192 --max-cudagraph-capture-size 64 --gpu-memory-utilization 0.90 --enable-prefix-caching --mamba-cache-mode align --enable-prompt-tokens-details --reasoning-parser qwen3 --enable-auto-tool-choice --tool-call-parser qwen3_coder --distributed-executor-backend mp --limit-mm-per-prompt '{"image": 4, "video": 0}' --data-parallel-size 2 --data-parallel-size-local 2 --data-parallel-backend mp --api-server-count 1 --enable-expert-parallel
```

模型文件和软件身份先按manifest核对；模型服务层提供Messages、双metrics、缓存usage及TTFT／ITL，沿用冻结网关接口登记本次后端，保持任务分发策略和网关源码。官方Attention／MoE未改动。配置、并行和端口变化后分别登记实际有效配置摘要；运行源码4711d1a63b390509059c9e99b88d11acd1e314c823b075358904a13f740ad1ee，对应450b15b0e1efbd5211be9ddb88ecf4510904b860，文档提交另记。

最终混合Agent DAG曲线实际64→32→48→40→36，每点1200秒且逐点全层冷缓存；最高已测达标36，4网格边界36～40。固定100000／768／C21及C52三小时业务均不通过。有限100000／768的C1／2／4满足均值参考口径，C8首次不满足；C4的P90 TTFT已超过10秒，有限点和混合曲线分别解释。

当前配置的完整API、真实Claude五类、1200／1200及两入口真实配额均有独立原件。故障后的新部署恢复和原命令失败后的缺失阶段补充流程分别完成API及合法冷代表case，各部署保留自己的节点和配置身份。原命令退出码2及清理原件保留，补充模型与清理适配步骤均退出0；外层首次审核字段错误退出1保留，修正只读审核退出0，不改写原失败或重复正式测量。部署步骤、原预算错误、采样失效、冷缓存和报告终验的执行经验见[已验证经验](validated-deployment-lessons.md)，具体业务计数见[当前验证](current-business-validation.md)。B300、完整精度、MFU／Roofline与300图尚未测试；平台能力集、阈值和签字留空，生产上线结论为不通过。
