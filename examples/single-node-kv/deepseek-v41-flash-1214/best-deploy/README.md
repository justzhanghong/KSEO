# DeepSeek-V4.1-Flash-1214 B300 Best Deploy 诊断与验收材料

执行主入口为 [Best Deploy Workflow](../../../../docs/models/deepseek-v41-flash-1214-b300-best-deploy.md)；已验证经验及当前边界见[实验经验](../../../../docs/models/deepseek-v41-flash-1214-b300-best-deploy-lessons.md)。[contract.json](contract.json) 冻结模型专用的 AgentX、SLO、角色、共享池、统计及搜索口径。

本目录提取了 2026-12-21 至 12-22 实验中已实际使用的诊断、MFU 与 PD Decode KV 修复材料。正式部署仍由执行 Agent 根据外部任务环境提供的模型、镜像、拓扑生成器和回放运行器完成。模型、节点、端口、NUMA、HCA、镜像及权重的真实运行身份必须保存在候选 manifest 中。下面的操作使用独立实验目录，源文件和历史证据保留。

## 低并发曲线与路由边界

对每项 C* 或历史已验证正锚点独立生成小于该锚点的二次幂网格，最低 C128。优选组三种形态按四 TP2、较优 Conditional PD、双 TP4 顺序完成，再执行对应 Baseline。四 TP2 的 least-loaded 候选仅闭合自身边界，与同一形态 KV-aware 各自的 C*、T* 比较。历史复用与新正式点保留独立来源，原始结果和证据逐点复核。

## RSI 理论与 Profiling 证据

在保留正式 AgentX 原始证据的基础上，按主 Workflow 的 RSI 闭环同步维护各并发理论容量估算和五层诊断。公开行业原始来源、实际版本/配方及复现差异，软件/源码变更与语义等价验证，服务、调度、执行形状、GPU 资源、TopK 等关键 kernel 的采样与耗时分布均在外部任务目录按候选归档。专门的 profiler 插桩或 microbenchmark 数据单独注明配置身份和测量条件；正式对照采用统一有效样本。显著提高（C* 或其 T* ≥10%）后补齐自身 `2^n` 网格、重新计算实际可达区间；无显著提高时继续验证 Profiling 支持的其他候选。

## 正式 AgentX 单点执行

developer 在外部环境准备已校验的 AgentX 1.0.14 客户端、冻结数据集 revision、目标模型 tokenizer 和路由入口，每次为新候选/新并发创建独立 attempt 目录。使用现有运行器；下列为已验证的正式单点命令口径，客户端环境及服务地址由本次合同提供。

```bash
"$AGENTX_VENV/bin/python" "$AGENTX_VENV/bin/agentx" profile \
  --scenario agentx --url "$FRONTEND_URL" --endpoint /v1/chat/completions \
  --model "$SERVED_MODEL" --tokenizer "$MODEL_PATH" --tokenizer-trust-remote-code \
  --public-dataset semianalysis_cc_traces_weka_062126 --concurrency "$CONCURRENCY" \
  --random-seed 42 --benchmark-duration 900 --warmup-requests-per-lane 10 \
  --export-level records --output-artifact-dir "$ATTEMPT_DIR/aiperf_artifacts" \
  > "$ATTEMPT_DIR/agentx.log" 2>&1
```

以正式合同冻结的离线 Hugging Face 数据及 tokenizer cache 供客户端使用，核验数据 revision 与 393 条轨迹身份。实际完整命令、manifest、input config、预热及正式时间窗口应保存至本次 attempt。 正式 AgentX 优化以每个候选自身的最大 SLO 达标并发及同一点 Total TPGS 同比；中间并发用于边界搜索、确有必要的因果验证和 RSI 低并发补测。同步采集各 Worker、Dynamo、Mooncake、NIXL（适用时）的时间对齐指标及 GPU 资源，结束后排空在途请求。由 evaluator 从 AgentX 原始导出独立验证有效性与 SLO 后决定下一档并发。实验窗口接近截止时，按授权资源窗口保存当前边界、停止 DeepSeek 实验并释放本任务资源。

## AgentX 结果离线复核

`diagnostics/verify_agentx.py` 从独立 attempt 读取 `agentx.log`、`aiperf_artifacts/profile_export_aiperf.json` 和 `profile_export.jsonl`，检查 1.0.14、393 轨迹、Seed 42、900 秒、30 秒结束宽限、轨迹启动范围 0.25–0.75、每 lane 附加 10 个预热请求、正式样本计数、上下文溢出、吞吐和端到端交互性复算。正式发压与导出窗口分别保留。

```bash
python3 diagnostics/verify_agentx.py "$ATTEMPT_DIR" --concurrency "$CONCURRENCY" > "$ATTEMPT_DIR/independent-agentx-audit.json"
```

同一 Agent 切换 evaluator 角色后运行上述离线命令，检查返回 JSON 的 `status`（pass/fail/invalid）及所有 `protocol` 字段，并继续核对 manifest、原始日志、实际服务错误、Graph/KV/功能等固定验收项。Python 进程退出 0 仅表示计算成功。每个有效配置与并发只测试一次，不为独立复核重测模型。

## 实际 Scheduler 和模型执行形状

`diagnostics/patch_scheduler.py` 与 `patch_model_state.py` 为针对已使用版本源码的观察补丁生成器，按唯一源码锚点生成新文件并编译校验；`mfu_shapes.py` 为实际批次、查询位置和 decoder replay 行数的统计模块。记录原始文件 SHA-256、输出 SHA-256、启动时实际加载路径和生效日志。

developer 从本次冻结镜像提取原始 Scheduler 和 V4.1 model state 文件，在本任务独立证据目录生成观测源码。运行时按实际镜像的导入路径只读挂载，保持对照组的观测开关、采样和 patch 身份相同。

```bash
python3 diagnostics/patch_scheduler.py "$SOURCE_SCHEDULER" "$OBSERVATION_DIR/scheduler.py"
python3 diagnostics/patch_model_state.py "$SOURCE_MODEL_STATE" "$OBSERVATION_DIR/model_state.py"
```

将 `diagnostics/mfu_shapes.py` 按实际 Scheduler 的导入目录挂载为 `kseo_mfu_shapes.py`。源码锚点不匹配时记录版本差异，重新针对实际版本确认观测实现，验证功能及性能口径。历史 patch 编译和 GPU 对照证明只适用于原实验镜像身份。

- 采集 `KSEO_SCHED_DIAG`、`KSEO_MFU_SHAPE`、`KSEO_MFU_MODEL` 聚合日志、Graph Runtime Mode/实际与 padding 形状、iteration 构成及时间、原生 Prometheus 等。保存每个 Worker 的正式窗口原始数据，按 Workflow 的阻塞原因和吞吐复算。
- 对已保存并通过哈希与正式请求指标复核的实际 `Conditional PD` 旁路事件，执行 `python3 diagnostics/conditional_route_audit.py <attempt目录> --estimated-isl`，按路由估算有效 ISL 分组复算实际未命中 tokens、TTFT 和 TPOT。高于或等于绝对 ISL 阈值的组在 `isl_or_load` 下依赖 P busy 分支，由此定位需要转移的计算量。该命令只读取已有正式样本及路由事件。
- MFU 计算调用 `diagnostics/mfu_estimator.py` 的 `summarize(config, workers, manifest, formal_start, formal_stop)`。config 是真实模型 text_config；workers 包含按 Worker 名称组织的 `mfu_shapes`、`mfu_model` 观测记录（end 为 datetime、seconds 为采样时长、shape 为解析后的聚合字典）；manifest.instances 包含实际 `role` 与 `gpu_ids`；正式起止时间使用相同时区。沿用现有观测解析流程从保存的日志生成输入。
- 优先读取 `groups.<worker>.fp8_reference_observed_replay_pct` 和 FP4 对应字段及 `model_shape_coverage_pct`。每个 Worker、每个角色和全八卡按 30 秒完整对齐区间统计全部分位数。观察数据缺失时保留 `available=false` 或覆盖不足说明，调度端估算范围与模型侧实际行数口径分别标记。
- evaluator 离线复算使用 developer 已采集数据，保存独立结果及证据路径。新的 MFU 正式采样只在当前最终最高 SLO 达标并发执行。

## PD Decode KV 保存修复材料

[mooncake-decode-v2/manifest.json](mooncake-decode-v2/manifest.json) 固定了原验证镜像身份、原始及修复后文件 SHA-256、upstream PR #63511 commit 与本任务 local extension。两份 patch 保留已验证版本的差异：

- `upstream-63511.patch` 针对 vLLM 源码目录中的 Mooncake store connector/data/scheduler 和单测。
- `local-extension.patch` 针对 upstream patch 后的平铺 scheduler.py、data.py 和 test_mooncake_store_scheduler.py 副本，处理 NIXL consumer 的远端 Prefill 交接确认边界及结束补写。

先核对实际版本、原始文件 SHA-256 及当前镜像是否已含修复。在隔离源码目录检查并应用 upstream 补丁，将三个相关实现文件和测试提取至工作目录后检查并应用本地 patch（平铺目录用 `patch -p1`）。对照 manifest 的 patched SHA-256 验证实际候选字节。在不同版本使用时先复核代码语义及差异并记录新候选，避免重复应用或盲目覆盖。保留编译和对应单测结果，按主 Workflow 执行跨完整块的 D 新 KV → Mooncake → P 后续真实复用、热/冷续写对齐及正式窗口无断言验收。

## 持续更新

同一 Agent 在本分支记录每次实际流程调整、有效优化、Bug 及失败经验，并更新主 Workflow 和必要的合同或诊断材料。每次更新执行仓库约定的 CPU 测试及入口检查，普通提交并推送，核对远端 commit。模型实际新测结果从外部证据进入 Workflow，不提交原始私有请求、运维日志或密钥。

- [外部 DP 设备映射候选补丁](external-dp-device-mapping/README.md)；通信与 Engram 对称内存启动的已验证微基准、源码限定及实际模型门禁。

- [DSpark EP 权重过滤候选修复](dspark-ep-filter/README.md)，实际 checkpoint 分区及模型装载验证。
- [KV event IPC rank 候选修复](kv-event-ipc-rank/README.md)，八 rank IPC 端点与真实 PUB/SUB 验证。
- [原生 Session affinity opt-in 对照补丁](frontend-session-affinity/README.md)，完整生产等价父源码、实际 CPU native 验收及独立实流对照。
