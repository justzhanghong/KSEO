# 单机延迟优化

`kseo best` 支持 `acceptance_profile=single_node_latency_v1`。该入口使用独占的单机 GPU，逐阶段完成基线、耗时分析、调研、候选改动、正确性和成对测速。它以实测延迟和正确性作为交付结果。

## 冻结本次比较

对 Kimi K3.1 Pro 选用 [InferenceX 的 B300 (vLLM) 单机曲线](https://inferencex.semianalysis.com/infx/inference/kimi-k31-pro)及[对应运行](https://github.com/SemiAnalysisAI/InferenceX/actions/runs/42847854838/attempts/2)。每个合同固定一个测试点。C1／6、C12／24、C48／64 对应不同 recipe，见 [InferenceX 单机配置](https://github.com/SemiAnalysisAI/InferenceX/pull/4871)。

- 冻结实际主模型和草稿 revision、运行时源码、镜像 digest、该点 recipe、原始负载和独立 validator。完整输入加原输出预算应在原生上下文内。复现公开 AgentX 时保留原长上下文、思考与输出预算、缓存预热和采集窗口。
- `baseline_scope.speculation` 采用 `golden_acceptance` 复现公开性能口径，采用 `real_rejection` 衡量真实接受／拒绝下的加速。两个合同各自建立同口径的本机分母。公开口径的收益标记为 `candidate_faster_public_replay`。
- 资源以同一台机器的物理 GPU UUID 和共享锁目录冻结。适配器应在本任务独占端点上运行，确认所有实际用卡并保留原始环境、启动、采样和清理证据。
- 已有同口径基线时可通过 `baseline_bundle` 引用该阶段的 `result.json`，保留同目录的证据附件。路径缺失、范围不符或摘要校验失败时，控制器记录原因并调用基线 adapter 补测。

## Kimi-K3.1-Pro 单机执行要求

### 夜间资源与产物

- 确认节点请求已排空，推理和 Mooncake 资源均已释放后再开始。每次基线与候选对照固定在同一台机器上，另一台可用于独立复现。07:00 前完成清理并交还，未结束的实验保留断点和原始证据。
- 先核对所选单机的 GPU UUID、NVLink、显存、主机内存、磁盘及服务占用，确认有独占试验端点和缓存空间。
- 配置、日志、临时文件、缓存、原始证据和报告写入对应任务根目录。

### 模型和六个业务基线点

- 先校验并复用所选 B300 已有的主模型和草稿权重。缺失时只补所选 recipe 对应的 revision，下载期间并行核查单机资源。公开参考使用的 Inferact DSpark 草稿按实际运行固定的 revision 核验。 [主模型](https://modelscope.cn/models/moonshotai/Kimi-K3.1-Pro) · [公开草稿](https://huggingface.co/Inferact/Kimi-K3.1-Pro-DSpark-preview)
- 选用 InferenceX 的 Kimi K3.1 Pro 2.8T · vLLM (Inferact DSpark) 中的 B300 (vLLM) 单机曲线作为公开配置参考。核对各并发档 recipe，并记录面向本次业务负载的配置差异。冻结主模型和草稿 revision、镜像 digest、启动配置、负载及计时窗口。公开 golden acceptance 回放和真实 DSpark 接受／拒绝各保留本机基线和运行身份。 [InferenceX 单机曲线](https://inferencex.semianalysis.com/infx/inference/kimi-k31-pro) · [公开运行](https://github.com/SemiAnalysisAI/InferenceX/actions/runs/42847854838/attempts/2)
- 首轮用真实 DSpark 测六个业务基线点。单机并发取 C52 和 C70，分别对应 Day0 五机总并发 261 和 351 的整数近似。每档均为实际完整输入 100000 token（含模板）、实际输出 768 token，并覆盖 0%、80%、95% 三种缓存命中率。每个点使用独立合同和运行目录，冻结请求、并发、缓存准备与样本口径。按服务端 usage 核验实际长度和命中率，0% 档要求零缓存读，80% 和 95% 档预先冻结块粒度容差，预热单独记账。先复用经核验的同机同口径基线，缺项按冻结配置实测补齐。

### 瓶颈分析与优化目标

- 基线完成后先做耗时分析，保存逐请求原始记录和 profile，按以下顺序定位瓶颈。
  - 请求级拆解。按输入长度、实际输出长度和缓存状态分桶，对同一批典型请求和尾部请求拆解排队、prefill、KV 恢复和 decode。用负载对照区分排队和执行，用冷缓存、GPU 热缓存、主机热缓存对照区分恢复与重算。
  - 八卡关键路径。用 Nsight Systems 和 NVTX 对齐 CPU 调度、CUDA Graph 命中与 eager 回退、GPU 空档、各 rank 的计算和通信。统计实际阻塞下一步的耗时。单列 DSpark draft、verify、接受长度与每步实际输出 token。核对 MoE 专家负载和 DCP 融合 kernel 内的 NVLink 通信。
  - 资源上界与算子归因。根据已定位的热点，选用分阶段 MFU、HBM/L2 Roofline、KV 显存账本或通信微基准。说明有效算量、实际精度、搬运字节、带宽和计时口径。用同 shape 或同消息大小的诊断对照验证原因。
- 优化前交付一份可复核的瓶颈结论，写明适用负载、原始证据、关键路径耗时占比、解释原理和能推翻判断的对照，并结合 Amdahl 定律估算端到端收益上界。证据不足时先补测。再围绕已定位的瓶颈调研论文、官方实现、recipe 和 PR，参考 PaLM 的算力与带宽分析、Sarathi-Serve 的混跑分析、DeepSeek 的逐 rank Profile、Llama 的受控参数实验等跨模型经验。记录来源、版本和适用条件。
- 按 /nfs/AE/zhanghong/workflow/How_to_be_more_ambitious.pdf 的 Speed、Altitude、Depth、Range 设定目标。Speed 要求同等工作量用时更短。Altitude 要求最终交付可复现、可部署的单机方案。Depth 用原始实测、反证和独立复核确定改善空间。Range 用跨模型和跨层方法探索硬件、调度、缓存和算子方向。根据六点基线、自重复波动、关键路径上界和可比公开结果，在实测候选前冻结有挑战的最终 P90 端到端耗时目标、相对降幅与各阶段的量化目标。
  - 阶段一完成六点基线和独立复核，量化各点主要瓶颈及可消除耗时。阶段二针对主要瓶颈做单变量对照，按预先冻结的最小实质提升和波动判据确认在相同工作量下的收益。阶段三整合已验证的改动并成对复测六点，检查最终目标和逐点退化，保留每阶段的预期、实测和差距。

### 正确性、性能回归与交付

- 用独立 validator 检查受改动影响的多步生成、长上下文、缓存恢复、真实 DSpark 采样和任务质量。通过后关掉 profiler，在同一机器上以同一请求负载至少做三组交错成对测速，重算 P90 端到端耗时，并记录 TTFT、TPOT、成功率和实际输出长度。
- 完成六点复测并按预先冻结的标准确认显著提升后，再验证 1K、8K、32K、64K、96K、128K、256K 等输入 shape。沿用 Day0 单机矩阵各 case 的输出、并发和缓存口径，与同机同口径基线逐项成对复验。任何 shape 出现可确认的延迟、吞吐、成功率或正确性退化，候选不得通过最终验收。结果不确定时补测，确认退化后修正或保留基线。
- 使用仓库的 Best 报告模板，每完成一个 case 就更新 Markdown、HTML、PDF。交付基线复现记录、瓶颈分析、调研来源、候选配置与改动、正确性证据、逐组测速原件和可复现命令。结束后清理试验资源并核验 GPU 已释放。

## 执行

将 `TASK_ROOT` 设为本机任务根目录，并将 `CASE_ID` 设为当前测试点的 ID。

```bash
kseo best "$TASK_ROOT/contracts/$CASE_ID.json" --run-dir "$TASK_ROOT/runs/$CASE_ID"
kseo serving-status "$TASK_ROOT/runs/$CASE_ID"
kseo serving-audit "$TASK_ROOT/runs/$CASE_ID" --out "$TASK_ROOT/audit-$CASE_ID.json"
kseo serving-report "$TASK_ROOT/runs/$CASE_ID"
```

合同字段为 `schema_version=1`、`workflow=best`、`mode=measured`、`acceptance_profile=single_node_latency_v1`。填写以下配置。

| 字段 | 内容 |
| --- | --- |
| `baseline_scope` | `reference_url`、`recipe_url`、`model`、`model_revision`、`draft_revision`、`source_revision`、`image`、`case_id`、`concurrency`、`context_tokens`、`speculation` |
| `resources` | `node`、`keys`（`hostname:GPU-UUID` 列表）、`lock_dir`（共享绝对路径） |
| `source_dir`、`b300_root` | 控制器工作目录、B300 上的任务产物根，均使用绝对路径 |
| `assets` | 至少提供 `recipe`、`workload`、`validator`。每项为绝对 `path` 和 `sha256`。任务 adapter、权重及 tokenizer 清单可一并冻结 |
| `baseline_bundle` | 可选复用基线，绝对 `path` 和 `sha256` |
| `correctness_checks` | 独立 validator 项目名。按改动冻结多步生成、长上下文、冷热缓存、真实 DSpark 接受／拒绝、任务质量等覆盖 |
| `adapters` | 下表各阶段的 `command` argv 和 `timeout_seconds`。可用 `{python}`、`{stage_dir}`、`{run_dir}`、`{source_dir}` |

控制器依序启动各阶段。每个 adapter 将结果写入 `KSEO_RESULT_PATH`，其中 `kind=measured`、`run_id=KSEO_RUN_ID`、`identity` 为 `KSEO_IDENTITY_PATH` 的完整内容。 `KSEO_UPSTREAM_PATH` 提供各已完成阶段的结果路径，identity 固定其 SHA256。结果的 `evidence` 列表使用阶段内相对路径及 SHA256。平台 adapter 应将远端产物写在 `KSEO_B300_RUN_DIR` 或 `KSEO_B300_STAGE_DIR`，并在退出前将所引用证据同步到本地阶段目录。

| 阶段 | Adapter 产物 |
| --- | --- |
| `baseline` | 按冻结 recipe 复现并保存逐请求 JSONL，`requests` 字段引用该文件 |
| `profile` | `timing_evidence` 引用时间线或原生计数，`component_ms` 记录分项，`hotspot` 和 `analysis` 说明主要瓶颈与依据 |
| `research` | `hotspot` 绑定已测瓶颈，`sources` 各项包含 `url`、`revision`、`finding` 和 `evidence`，`hypothesis` 提出本轮可检验的改动 |
| `optimize` | `candidate_id`、`change` 和 `configuration` 附件，固定本轮实际改动和候选源码／运行配置 |
| `correctness` | 使用冻结的独立 validator，写 `speculation=real_rejection`、`checks`（逐项布尔值）和原件。任何一项失败即保留基线 |
| `compare` | 正确性通过后，禁用 profiler，至少三组交错成对测量。 `pairs` 各项的 `baseline`／`candidate` 引用独立请求 JSONL。记录实际 GPU、端点及计时窗口 |
| `cleanup` | 幂等清理本运行独占服务，并提供所有 `released_gpu_keys`（排序后）及平台原件 |

请求 JSONL 每行记录 `request_id`、完整实际请求的 `request_sha256`、`input_tokens`、原始 `max_tokens`、实际 `output_tokens`、`e2e_seconds` 和 `success`。控制器核对成对请求的内容、输入长度和原始输出预算，保留每组实际输出总量，并按各组请求 P90 E2E 的均值计算下降比例。无下降时保留基线。继续优化其他假设可使用新合同和运行目录，并复用已核验基线。

创建 `pause.request` 可在阶段边界暂停并归属清理。移除该文件后运行 `kseo serving-resume <run_dir>`，已核验阶段直接复用。进程异常退出且清理未确认时，使用 `kseo serving-cleanup <run_dir>`。独立审计从保留的阶段收据和原件重算结果。
