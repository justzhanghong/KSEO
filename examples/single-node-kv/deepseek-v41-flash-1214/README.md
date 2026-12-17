# DeepSeek-V4.1-Flash-1214 单机双 TP4 复现入口

执行顺序与验收要求见 [Day0 Workflow](../../../docs/models/deepseek-v41-flash-1214-b300-day0.md)。本目录适用于一台已经完成资源交接的八卡 B300。部署、测试及发布证据使用独立的任务目录。

## 输入准备

在管理机从本仓库根目录复制本目录到新任务目录。运行以下命令之前，在本机环境提供绝对路径及实际地址。

| 变量 | 用途 |
| --- | --- |
| `TASK_ROOT` | 本轮任务目录 |
| `KSEO_MODEL_DIR` | 1214 权重目录 |
| `KSEO_RDMA_HOST` | 本机在 RDMA 传输面使用的 IPv4 |
| `KSEO_RDMA_HCA_A`、`KSEO_RDMA_HCA_B` | 两个 NUMA 域各自的 RDMA HCA |
| `KSEO_SERVING_IPV4` | 本机 Nginx 监听的非回环 IPv4 |
| `REPLAY_PROFILE`、`REPLAY_SHA256` | 外部冻结画像文件及 SHA-256 |
| `CLAUDE_CODE` | 已授权的独立 Claude Code 客户端路径 |

```bash
mkdir -p "$TASK_ROOT"
cp -a examples/single-node-kv/deepseek-v41-flash-1214/. "$TASK_ROOT/"
cd "$TASK_ROOT"
# 一台下载机
python3 prepare/download_model.py prepare/model-files.json "$KSEO_MODEL_DIR" 8
# 从下载机同步之后，收端只做文件核对
python3 prepare/download_model.py prepare/model-files.json "$KSEO_MODEL_DIR" 8 --verify-only
```

准备 Docker Compose、NVIDIA 容器运行时、Nginx、etcd 3.6.1 及 NATS 2.11.4 镜像。两张官方 vLLM 运行时由启动脚本核验。

| 用途 | 镜像 | 实测 ID |
| --- | --- | --- |
| 引擎／图片准入 | `nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.7.1` | `sha256:8306073109f81ffae91ef287f8e6718be613114d1fd0dcd3018bf2b71c7dfb6f` |
| Frontend | `nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.8.0-qwen4-35B-dev.1` | `sha256:d9c13bcdb84bfb6a0bed7849b749e97cd6edefa666686fa7b2a075aaa1035d06` |

核对本机 CPU/NUMA/GPU/HCA 拓扑与 Compose 的 CPU 绑定。样例的 CPU 编号来自实测双 NUMA 配置。冻结本机实际配置，2 TiB 池启动前须有至少 2,560 GiB 可用主机内存。阶段耗时记录到分钟。只有两个 worker 真实出 token 且共享池可用时，部署阶段才完成。 [KSEO 计时说明](../../../docs/day0-stage-timing.md)

## Thinking 扩展

补丁以 [Dynamo 05d33cc7](https://github.com/ai-dynamo/dynamo/tree/05d33cc7e09862f9ae4033c1e6abf3441486abf3) 和其 Cargo.lock 固定的 frontend-crates 版本为基线。使用与锁定镜像 ABI 兼容的构建环境、Rust 1.96.1、Python stable ABI、Clang 和 Protobuf。FFmpeg 开发文件及动态库与原 Frontend 镜像一致。下列命令在解出的源码树根目录运行。

```bash
git apply "$TASK_ROOT/deployment/frontend-effort-mapping.patch"
cd lib/bindings/python
cargo build --locked --release --lib \
    --features media-ffmpeg,kv-indexer,slot-tracker,select-service,mm-routing,ais-forward-pass,request-trace-s3,nvtx
```

取 Cargo 目标目录的 `release/lib_core.so`，可去调试符号，保存为 `_core.abi3.so`。发布前用锁定镜像验证动态依赖及 Python import。将文件只读保存到任务根目录的 `deployment/frontend-releases/<release>/_core.abi3.so`。填写以下标记，使用本轮的实际相对路径与 SHA-256。

```json
{
  "core": "deployment/frontend-releases/effort-<sha12>/_core.abi3.so",
  "sha256": "<sha256>",
  "image_id": "sha256:d9c13bcdb84bfb6a0bed7849b749e97cd6edefa666686fa7b2a075aaa1035d06",
  "container_path": "/usr/local/lib/python3.14/dist-packages/dynamo/_core.abi3.so"
}
```

标记文件名为 `deployment/active-frontend-release.json`。Compose 生成器核对镜像 ID 和扩展 SHA-256 后添加只读挂载。记录构建配置与补丁 SHA，测量实际模板预算和显式关闭。

```bash
FRONTEND_IMAGE=nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.8.0-qwen4-35B-dev.1
bash validation/check_parser.sh "$FRONTEND_IMAGE" full "$FRONTEND_CORE"
bash validation/check_parser.sh "$FRONTEND_IMAGE" effort "$FRONTEND_CORE"
```

这里的 `FRONTEND_CORE` 是已校验扩展的绝对路径。两个 CPU fixture 使用隔离网络与伪 worker。正式 18080 发布仍需真实后端走完整回归。

### DSML 修复与 CPU 验证

2026-12-16 前端修复沿用上节 Dynamo 源码和 Thinking 映射。在 Dynamo 源码树应用 `deployment/dsml-dynamo.patch`。在该 Cargo 构建实际使用的 frontend-crates 检出应用 `deployment/dsml-frontend-crates.patch`，核对检出为 Cargo.lock 的 `83cce2ea700f1b24e233186eab33d618a5019c63`。从 Python bindings 工作目录清理 `dynamo-parsers-v2` 的 release 构建缓存，再按上节原有特性重建。记录两个补丁、基础镜像和输出扩展的 SHA-256。

在隔离网络运行新旧版本回放。`KSEO_MODEL_DIR` 取基线的模型目录。两个 `CORE` 参数分别指向事故复现时和修复候选的绝对扩展路径。伪 worker 只使用模型元数据、tokenizer 和固定输出。

```bash
bash validation/check_parser.sh "$FRONTEND_IMAGE" dsml-baseline "$OLD_FRONTEND_CORE"
bash validation/check_parser.sh "$FRONTEND_IMAGE" dsml-controls "$OLD_FRONTEND_CORE"
bash validation/check_parser.sh "$FRONTEND_IMAGE" dsml "$FRONTEND_CORE"
```

`dsml-baseline` 复现已知失效，`dsml-controls` 验证旧版的字面输出对照，`dsml` 核对修复候选的错误、工具、字面文本和截断合同。三种模式均保存该轮的 `validation-evidence/<id>/dsml.json`。通过后按 [18080 平滑切换](../../../docs/models/deepseek-v41-flash-1214-b300-day0.md#4-18080-发布子路由与回切) 用真实后端验证并发布。

### 工具结果控制字符修复与 CPU 验证

在上述已应用 Thinking 和 DSML 补丁的 Dynamo 源码树应用 [`deployment/dynamo-tool-output-controls.patch`](deployment/dynamo-tool-output-controls.patch)，沿用同一锁定依赖和编译特性，记录补丁及扩展 SHA-256。此回移基于 [Dynamo #20421](https://github.com/ai-dynamo/dynamo/pull/20421) 的结构化工具文本处理，覆盖 NUL、其他非文本 C0、DEL 和 C1，并保留换行、回车及制表符。

```bash
bash validation/check_parser.sh "$FRONTEND_IMAGE" tool-output-baseline "$OLD_FRONTEND_CORE"
bash validation/check_parser.sh "$FRONTEND_IMAGE" tool-output "$FRONTEND_CORE"
```

将各命令输出的 `evidence=` 目录分别设为 `BASELINE_EVIDENCE` 和 `CANDIDATE_EVIDENCE`。比较旧版负控与候选的 HTTP 结果、隔离 worker 收到的可打印内容和未触发转换的 prompt token。两轮均保存 `tool-output.json` 和合成请求的 worker 观测。

```bash
python3 validation/tool_output_check.py --compare \
    "$BASELINE_EVIDENCE/tool-output.json" "$CANDIDATE_EVIDENCE/tool-output.json"
bash validation/check_parser.sh "$FRONTEND_IMAGE" dsml "$FRONTEND_CORE"
bash validation/check_parser.sh "$FRONTEND_IMAGE" effort "$FRONTEND_CORE"
```

按 [18080 平滑切换](../../../docs/models/deepseek-v41-flash-1214-b300-day0.md#4-18080-发布子路由与回切) 准备旁路后，使用已准备好的实际入口做 HTTP 验收。切换前跑完整控制字符矩阵，切换后用 `--quick` 复验两个入口及 SSE，再比对指标和 A/B、Mooncake 的容器身份。`--base` 由执行环境提供。

```bash
python3 validation/tool_output_check.py --base "$STAGING_BASE" --out "$STAGE_CONTROL_RECEIPT"
python3 validation/tool_output_check.py --base "$PRODUCTION_BASE" --quick --out "$PRODUCTION_CONTROL_RECEIPT"
```

## 部署与测试

```bash
export KSEO_MODEL_DIR KSEO_RDMA_HOST KSEO_RDMA_HCA_A KSEO_RDMA_HCA_B
bash deployment/start.sh
RUN=$(cat deployment/current-candidate)
bash validation/wait_for_api.sh "$RUN"
bash image-admission/start.sh staging
```

`start.sh` 为新任务生成 Compose、池配置和候选身份，并异步部署服务。已有候选时审阅发布步骤，保持原服务至排空。逐实例 API 结果、标准 worker ID 及前后指标位于 `$RUN/api-baseline/`。

```bash
# 验证 A 写 B 读、缓存负控与 100K 形状
bash validation/run_performance.sh "$RUN" preflight
# 固定顺序 C104 和 C140，每档 900 秒，整入口独占
bash validation/run_performance.sh "$RUN" formal
perf_root=$(cat "$RUN/perf-formal-current")
python3 validation/audit_raw.py performance "$perf_root/c104"
python3 validation/audit_raw.py performance "$perf_root/c140"

# C140 闭环三小时，结束后排空与独立审核
bash validation/run_replay.sh "$RUN" "$REPLAY_PROFILE" "$REPLAY_SHA256"
```

匿名画像为 gzip JSON Lines。每条包含唯一 `id`、匿名 `session`、相对于源窗口的 `replay_offset_seconds`、`source_body_content_collected: false`，并保留有值的 `source_input_tokens`、`source_requested_output_budget`、`source_thinking_mode`、`source_thinking_budget`、`source_output_effort`、`source_reasoning_effort`、`source_transport_family`。当前适配器核对 46,848 条及 SHA-256，由目标 tokenizer 生成模型输入，记录补齐预算与实际计量。

针对每个 worker 读取 `$RUN/api-baseline/worker-{a,b}.id` 的十进制 ID，在隔离入口 `http://127.0.0.1:19185` 运行以下探针。为每轮指定独立输出目录。

| 脚本 | 用例及额外参数 |
| --- | --- |
| `validation/compatibility.py` | `--worker-id`，协议、Thinking、工具及图文 |
| `validation/context_probe.py` | `--worker-id`，1M 预算边界 |
| `validation/cancellation_probe.py` | `--worker-id`，断连和资源释放，用 `--metrics-port` 指定对应 worker 的系统口 |
| `validation/decode_probe.py` | 读取两个默认 worker 指标端口完成 A/B 正负控 |
| `validation/claude_probe.py` | `--client "$CLAUDE_CODE" --worker-id`，真实文本、图文、工具、流式与缓存 |
| `validation/claude_autocompact.py` | `--client "$CLAUDE_CODE" --worker-id`，真实自动压缩、续接与上下文回读 |
| `image-admission/live_policy.py` | 单请求图片边界及真实外链复验按 Workflow 进行 |
| `validation/effort-live-probe.py` | `--worker-id-hex`，档位流式、单图／601 图及提示缓存分组 |

探针均支持 `--help` 查阅参数，其余原始样本和资源观测按 Workflow 收集。把两个 worker、池和出入口相关指标绑定到同一负载窗口，保留实际未发源画像与排空统计。

## Nginx、图片和指标

以当前 Nginx 的 `http` 块纳入模板，将 `__KSEO_SERVING_IPV4__` 替换为实际本机监听地址。用网关环境提供公网映射。新配置先通过 `nginx -t`，再平滑 reload。候选上线后启动 19180 图片准入并验证标准接口。

```bash
bash image-admission/start.sh gateway
python3 validation/effort-live-probe.py --base "$PRIVATE_BASE" --worker-id-hex "$WORKER_A_HEX"
python3 validation/gateway_metrics.py --base "$PRIVATE_BASE" \
    --worker-a-hex "$WORKER_A_HEX" --worker-b-hex "$WORKER_B_HEX"
python3 validation/gateway_metrics.py --base "$PUBLIC_BASE" \
    --worker-a-hex "$WORKER_A_HEX" --worker-b-hex "$WORKER_B_HEX"
```

`PRIVATE_BASE` 和 `PUBLIC_BASE` 指向相应观察者可访问的 18080。可将 API 基线的十进制 worker ID 转换为十六进制，与原生指标标签核对；必须使用独立的 A、B ID。另从公网发实际 Messages SSE 请求，确认可见输出、终帧及最终 usage。更新已在服候选按 [生产发布及回切步骤](../../../docs/models/deepseek-v41-flash-1214-b300-day0.md#4-18080-发布子路由与回切)执行。

## 独立审核

将 `contracts/business-contract.json` 及其引用的合同、策略以内容哈希冻结。使用其作为此模型的 `business_contract_asset`。独立审核人核对每个必测项实测版本和原件，写入 `review.json` 的 `cases`。每个 key 与合同的 `required_review_cases` 对应。

```json
{
  "platform_approval": "pending",
  "cases": {
    "thinking_effort": {
      "path": "path/relative/to/evidence-root.json",
      "sha256": "<actual SHA-256>",
      "candidate": "<actual image/deployment identity>",
      "status": "passed"
    }
  }
}
```

```bash
replay_root=$(cat "$RUN/replay-current")
python3 validation/business_acceptance.py \
    --contract contracts/business-contract.json \
    --performance "$perf_root" --replay "$replay_root/run" --source "$REPLAY_PROFILE" \
    --evidence-root "$EVIDENCE_ROOT" --review "$EVIDENCE_ROOT/review.json" \
    > "$EVIDENCE_ROOT/business-acceptance.json"
```

独立入口从正式性能与回放原件重算，核对审核证据存在、归属及 SHA-256；人工复验的结论来自审核人。按部署身份和变更范围复核历史测点，独立登记技术判定、平台审批及后续第 6 章。将报告三件套、复算结果与部署包按 Workflow 交付。
