# 单机延迟优化

`kseo best` 支持 `acceptance_profile=single_node_latency_v1`。该入口使用独占的单机 GPU，逐阶段完成基线、耗时分析、调研、候选改动、正确性和成对测速。它以实测延迟和正确性作为交付结果。

## 冻结本次比较

对 Kimi K3.1 Pro 选用 [InferenceX 的 B300 (vLLM) 单机曲线](https://inferencex.semianalysis.com/infx/inference/kimi-k31-pro)及[对应运行](https://github.com/SemiAnalysisAI/InferenceX/actions/runs/42847854838/attempts/2)。每个合同固定一个并发点。C1／6、C12／24、C48／64 对应不同 recipe，见 [InferenceX 单机配置](https://github.com/SemiAnalysisAI/InferenceX/pull/4871)。

- 冻结实际主模型和草稿 revision、运行时源码、镜像 digest、该点 recipe、原始负载和独立 validator。完整输入加原输出预算应在原生上下文内。保留原 AgentX 长上下文、思考与输出预算、缓存预热和采集窗口。
- `baseline_scope.speculation` 采用 `golden_acceptance` 复现公开性能口径，采用 `real_rejection` 衡量真实接受／拒绝下的加速。两个合同各自建立同口径的本机分母。公开口径的收益标记为 `candidate_faster_public_replay`。
- 资源以同一台机器的物理 GPU UUID 和共享锁目录冻结。适配器应在本任务独占端点上运行，确认所有实际用卡并保留原始环境、启动、采样和清理证据。
- 已有同口径基线时可通过 `baseline_bundle` 引用该阶段的 `result.json`，保留同目录的证据附件。路径缺失、范围不符或摘要校验失败时，控制器记录原因并调用基线 adapter 补测。

## 执行

```bash
kseo best "$TASK_ROOT/contract.json" --run-dir "$TASK_ROOT/runs/c6"
kseo serving-status "$TASK_ROOT/runs/c6"
kseo serving-audit "$TASK_ROOT/runs/c6" --out "$TASK_ROOT/audit-c6.json"
kseo serving-report "$TASK_ROOT/runs/c6"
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
