# DeepSeek-V4.1-Flash-1214 B300 Best Deploy 已有实验经验

更新日期 2026-12-22。本文记录此次优化前已经取得的真实实验结论、修复、对照与尚待验证的方向，供 [Best Deploy Workflow](deepseek-v41-flash-1214-b300-best-deploy.md) 后续迭代复用。各项历史结果保留实际配置与测量身份，最终最优形态及上线验收仍需按当前任务合同完成。

**2026-12-22 目标口径修订**：后续候选以各自 SLO 最大达标并发 C* 及该点 Total TPGS T* 作为共同目标，按不同配置自身边界同比；历史较低并发的吞吐峰值仅保留为诊断证据。基于当前 D1 C932/254,165.03，设定共同挑战 C1200/320,000 和 C1500/400,000，须在同一配置同一 C* 采样点同时达到。两档为寻优目标、非新实测或上线硬门槛。继续从高度（八卡业务容量）、深度（关键路径及实际算力限制）、广度（跨角色与跨层技术）自主探索，相关证据及验收流程见[主 Workflow](deepseek-v41-flash-1214-b300-best-deploy.md)。

## 1. 实验口径和当前基线

单机八卡 B300、1214 权重、vLLM 0.33.0、Dynamo、2 TiB Mooncake RDMA、DSpark 5 standard rejection。AgentX 1.0.14、393 条轨迹、Seed 42、正式 900 秒、每 lane 10 个附加预热请求、平均 TTFT ≤ 10.00 s 且平均 TPOT ≤ 50.00 ms，各配置各并发一轮有效测量。

TP2/TP4 的 Engram 驻留有实际差异：TP4 放在 GPU，TP2 初次启动时 GPU KV 缓存预算为 −25.77 GiB，故将 Engram 表放在锁页 CPU DRAM，以 UVA 访问。比较时记录这一差异及实际 KV 池容量，固定其余能对齐的参数。

| 已测形态 | 最高已测通过并发 | 上方已测失败 | 备注 |
| --- | ---: | ---: | --- |
| 双 TP4 | 477 | 478 | 历史原配置边界；IPC 修复版 C477 复测通过，修复版 C478 尚无新样本 |
| 四 TP2（旧 Graph 1024、已修复 KV 事件） | 904 | 905 | 已确认 |
| 四 TP2（Graph 1152、192 slots） | 800 | 待测 | C800 已验证吞吐提升，新饱和点待测 |
| 普通 1P3D TP2（Decode KV、IPC 已修复） | 392 | 393 | 已确认 |
| 普通 2P2D TP2（Decode KV、IPC 已修复） | 493 | 494 | 已确认 |
| Conditional 2P2D TP2 | 480 | 待测 | C480 同并发筛选结果 |
| Conditional 1P3D TP2（原 Graph 1024、D slots 192） | 711 | 712 | 已确认 |
| Conditional 1P3D D1（D Graph 1344、D slots 224） | 932 | 933 | 已确认 |
| 1P1D TP4（修复后） | 260 | 325 | 边界尚待收窄 |

100,000 输入、768 输出、95% 目标缓存的独立合成吞吐项目中，双 TP4 C349 达标/C350 超标；C268 时双 TP4 Total TPGS 173,936.76，四 TP2 Total TPGS 250,100.58。四 TP2 在 C104/C140/C268 均更优，四 TP2 的该项目整数饱和边界未完成。合成 100K 结果与 AgentX 回放各自记录。生产 Day0 双 TP4 指定 C104、C140 的测试口径见 [Day0 Workflow](deepseek-v41-flash-1214-b300-day0.md)。

历史单实例固定 256 输出缓存矩阵覆盖 1K/8K/32K/64K/96K/128K/256K、0%/80%/95% 目标缓存、C1/2/4/8/16/32/48 共 147 档，147 档均取得有效样本。1K 档块对齐后实测 80%/95% 目标分别为 75.00%/87.50%，准确保留实际 usage 命中率。最终部署形态的速度矩阵须按实际候选身份验收。

证据索引：历史拓扑补测报告 `supplement-20261219-night/report_by_zh/261220_DeepSeek-V4.1-Flash-1214_B300补测与拓扑对比.md`（路径相对于外部 TASK_ROOT）；12 月 21 日诊断和 MFU 报告见第 9 节。

## 2. DeepSeek 上线 Bug 与原生 API 经验

继承已验证的 [Day0 模型 Workflow](deepseek-v41-flash-1214-b300-day0.md) 和 [部署示例](../../examples/single-node-kv/deepseek-v41-flash-1214/README.md)，包括下列门禁和实际修复。

- Day0 最终定向 Decode 72/72 通过，最长相邻内容事件 73.30 ms；真实 Claude Code 在 A/B 分别发生自动压缩并成功续接。稳定性窗口中曾有相邻 token 间隔超过 1 秒的观测，缺少已确认根因，继续按迭代、调度和原始事件监控。需用本模型实际日志和匹配版本源码确认原因。
- DSML 工具调用标记外露、流式 thinking 解析失败与工具不完整时空回复的问题，经 frontend 原生解析修复和隔离协议回归确认，保留真实 `stop_reason`、截断及工具结构。已有 11,064 项隔离回放通过证据，正式发布时检查真实流式请求及跨切换完整终态。
- 实际 NUL（U+0000）可由本地二进制文本工具结果引入，JSON 字面转义与实际控制字符须区分。原生 frontend 拒绝含实际 NUL 的工具结果。已修复结构化工具文本渲染，对 C0、DEL、C1 等控制字符做可打印转义，保留 LF/CR/TAB 与正常 Unicode。完整复验原始报错、控制字符变体、两种协议、流式/非流式及 DSML 回归。具体 CPU fixture 和双前端平滑回切见 Day0。
- Anthropic `/v1/messages` Thinking 映射按 `output_config.effort`：low/medium → low，high → high，xhigh/max/其他/省略/null → max。显式 disabled 关闭思考并保留输出预算。以实际到达模型模板和客户端响应为验收依据。
- 图片准入按冻结的 [官方策略实现](../../examples/single-node-kv/deepseek-v41-flash-1214/image-admission/policy.json)，单请求数量最多 600 张，覆盖 14/15 图尺寸分界、600/601 边界、格式、真实字节限制和外链；图文请求并发由服务资源与正常调度处理。
- 统一公网与内网 Nginx 18080 入口；标准 `/v1/messages`、`/v1/chat/completions`、`/metrics` 及每个真实 Worker `/metrics/nodeA`、`/metrics/nodeB` 等子路由分别核对。新增 Worker 时扩展对应子路由并记录真实 GPU 与角色，不将进程 health 或 worker 系统端口冒充模型服务成功。

## 3. KV 事件与 PD Decode 新 KV 写入修复

### KV-aware 事件必须真正入索引

旧 TCP 配置中 vLLM PUB 和 Dynamo SUB 都执行 connect，router stored-event 实测为 0；路由配置写为 kv 仍不足以证明实际使用了事件。修复配置为同容器可达的独立 IPC socket，由 publisher 绑定并发布，subscriber 能收到事件；开启实际原生 KV cache events，核对每个 Worker 的 cache block size、实际事件入索引、命中影响与真实多 Worker 分发。IPC 控制事件通道与 Mooncake RDMA 数据路径分别审计。

保留旧测量的配置身份。架构比较采用已通过实际 KV 事件注册及共享池复用的候选。独立验证保存的 GPU cache 重叠、Mooncake 外部 cache read 及 router 的预测值。

### PD Decode KV 写入断言

历史普通 PD 的 MooncakeStoreConnector 在 DSpark 异步生成中出现发送线程断言
`token_len // hash_block_size <= len(block_hashes)`。未修复的三个 PD 拓扑累计 25,130 次 TP-rank 异常，按请求 ID 去重为 10,569 个异常请求（含预热与正式回放）。HTTP 请求成功及 put 计数增加不足以证明 D 新生成 KV 完整写入。

已验证的修复以 [vLLM Issue #51805](https://github.com/vllm-project/vllm/issues/51805)、[PR #63511](https://github.com/vllm-project/vllm/pull/63511) 的确认哈希边界及结束补写逻辑为基础，补充 NIXL consumer 远端 Prefill 后首个 token 尚未提交时的边界处理。仅跟踪已知 token/已确认完整块，后续推进补齐相应哈希，并在完成时保留完整块至 worker 写入结束。保留 DSpark 5 和 Decode cache 保存。可复用 [原始补丁及固定版本哈希](../../examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/mooncake-decode-v2/manifest.json)。

验收历史：候选 CPU 回归 312/312，GPU 验证 D 完整新生成对齐 KV 块可由后续 P 跨实例复用，热/冷续写一致，正式窗口发送线程断言为零。PD 每一新配置必须保留上述真实功能探针与日志审计，历史有 Bug 的结果单独归档。

## 4. 四 TP2 TPGS 下降的已验证因果链

原配置同镜像、同观测的 C640 与 C800，Total TPGS 255,096.75 → 206,983.77（−18.86%），Output TPGS 2,029.58 → 1,578.62（−22.22%）。平均每步实际调度 tokens 1,637.17 → 2,313.51，但每 Worker 调度步频 19.01 → 12.01。实际 DSpark 接受率及近似长度/缓存命中的请求子集对照支持真实执行效率下降。

DSpark 5 均匀 Decode 全验证形状每序列 6 tokens；170 序列为 1020 tokens，171 为 1026 tokens，越过 Graph 1024 捕获上限后纯 Decode iteration 耗时出现明显跳变（约 24–31 ms → 123–127 ms）。同时混合批次执行更重和槽位准入等待增加。先验证单变量 Graph 1024→1152（192 slots、budget 16384 固定）。

| C800 观测项 | Graph 1024 | Graph 1152 |
| --- | ---: | ---: |
| Total TPGS | 206,983.77 | 258,115.45 |
| Output TPGS | 1,578.62 | 2,037.85 |
| 平均 TTFT（s） | 4.38 | 1.64 |
| 平均 TPOT（ms） | 43.16 | 33.91 |
| 1025–1152 tokens NONE 步数 | 5,539 | 0 |
| 1025–1152 tokens FULL 步数 | 0 | 7,248 |
| 纯 Decode iteration 平均（ms） | 37.79 | 21.68 |
| 每 Worker 调度步/s | 12.01 | 13.93 |
| slots 阻塞分支次数 | 10,220 | 6,328 |
| GPU KV 池峰值（%） | 64.91 | 64.86 |

Graph 扩展后 Total TPGS +24.70%、Output TPGS +29.09%，原回退路径消失、步频及延迟改善，验证主要因果链。混合形状仍有其他 Eager 路径，需要按原因单列。Graph 1152 下仍有 12.62% 的调度步槽位阻塞，优先重新测边界并依据真实证据选择同 Graph 的 slots 对照或预算/分块。192×6=1152、224×6=1344、256×6=1536 是均匀形状覆盖的候选估计，实际捕获列表、padding、混合形状及显存成本须逐候选验证。

## 5. 固定 PD 与 Conditional PD 的比较

固定 PD 在高缓存命中 AgentX 上有静态 P/D 分配代价。修复后普通 1P3D C393 时单 P 平均排队 115.17 个请求，三个 D 均不足 1 个；普通 2P2D C494 时 P 平均排队约 3 个请求，两个 D 分别约 60、43 个。P 或 D 早于整体另一侧成为限制。固定角色原 slots 均为 192，减少专用 D 数量会降低 Decode 准入容量；结合角色 KV 峰值、实际准入与计算等待判断优化空间。

Conditional PD 根据剩余有效输入与 P/D 负载选取本地或远端 Prefill，1P3D C480 约 66.32% 请求估算采用本地 Prefill。同并发 C480，1P3D 条件 PD 的 TTFT 0.73 s、TPOT 18.75 ms、Total TPGS 209,038.27；2P2D 条件 PD 分别 9.55 s、38.01 ms、113,391.09。选择 1P3D 条件 PD 完整遍历，原配置边界 C711/C712，较固定 1P3D C392 提升 81.38%。

诊断版原 Conditional C711 的 D 有等待步中 53.52% 命中实际活动槽位上限，NIXL 单次传输平均约 0.09–0.11 s。KV 等待启动积压与实际加载中、完成后等待必须分开；当前证据优先指向 D 准入和混合计算。D0 固定 D 192 slots、Graph 1024→1344 修复回退，D1 固定 Graph 1344、D slots 192→224 进一步缓解准入等待。

| 配置 | 并发 | 平均 TTFT（s） | 平均 TPOT（ms） | Total TPGS |
| --- | ---: | ---: | ---: | ---: |
| 原 Conditional（诊断版） | 711 | 9.81 | 39.82 | 166,054.80 |
| D0 | 711 | 2.87 | 27.28 | 242,956.19 |
| D1 | 711 | 1.73 | 31.55 | 232,520.97 |
| D1 | 904 | 8.54 | 30.99 | 260,047.59 |
| D1 | 932 | 9.86 | 31.77 | 254,165.03 |
| D1 | 933 | 10.18 | 32.05 | 254,012.82 |

D1 相对原 C711 的最大通过并发 +31.08%。在 C932 P 平均 Waiting 88.56，实际 tokens/s 为 54,012.98，非空执行步达 16384 token budget 的占比 60.89%，P slots 阻塞 0；D slots 阻塞占比 37.46%、KV 峰值 87.92%。C904 同配置最高实测吞吐，C932 是最大已测达标并发，两个指标分别记录。根据 P 吞吐平台、排队和实际预算命中，优先 C932 验证 P budget 16384→24576，其余固定；随后按 P 分块、条件路由、D 负载与资源等真实瓶颈继续。

当前 Conditional D1 已超过旧四 TP2 C904 的历史并发，四 TP2 新 Graph 1152 仍未完成边界。因此最终形态选择保留待验证。参考历史调研的 [Dynamo Conditional Disaggregation DEP](https://github.com/ai-dynamo/dynamo/issues/11514)、[vLLM PD 文档](https://docs.vllm.ai/en/latest/features/disagg_prefill/)、[InferenceX DeepSeek-V4.1-Flash](https://inferencex.semianalysis.com/infx/inference/deepseek-v41-flash)。公开点的引擎、权重、GPU 数、指标口径可能不一致，按实际配置及可比性验证候选，不直接代替本机 AgentX 结果。

## 6. 路由及 Connector 对照

已修复 IPC KV 事件的四 TP2 KV-aware 和 least-loaded 均 C904 通过/C905 超标，最高已测 Total TPGS 分别 209,153.85 和 208,650.73。采用 native kv 作为当前基线，差异很小需保留试验波动与身份记录，最优拓扑参数变更后再根据实际证据判断是否需要新路由对照。

四 TP2 C904 比较：

| Connector | 平均 TTFT（s） | 平均 TPOT（ms） | Total TPGS | 实际缓存命中率 |
| --- | ---: | ---: | ---: | ---: |
| MooncakeStoreConnector → Mooncake RDMA | 9.49 | 42.67 | 209,153.85 | 95.07% |
| LMCacheMPConnector → LMCache → Mooncake L2 RDMA | 109.58 | 38.33 | 53,414.39 | 55.69% |

LMCache MP 初次 GPU 验收遇到 CUDA 扩展与 PyTorch ABI 不兼容、模型非紧密 block stride；重编译同版原生扩展后通过 FP8/BF16 搬运及 L1 清空后跨实例 L2 查询 94,976 缓存 token。将 LMCache chunk 256 与 router block 128 对齐、增加 GPU RPC worker、L1 从 64 GiB 提至 256 GiB 后功能通过，正式 C904 仍因大量预取积压、KV 加载失败和本地重算导致缓存命中率及吞吐下降。实际请求集和长度因积压发生变化，Total/Output TPGS 同时比较。

L1 读锁过期与预取积压有关联，GPU KV 搬运开销亦有证据，具体锁释放到每次 Retrieve 失败的因果链尚待定位。LMCache 官方支持 MPConnector 与 Mooncake L2 的架构，当前组合性能未通过，LMCache 的独立整数饱和点未测。以已达标原生 MooncakeStoreConnector 作为此任务基线。若重新研究 LMCache，先定位并修复加载成功率与实际缓存复用，再考虑 C904 和新饱和边界。历史参考 [LMCache Issue #3388](https://github.com/LMCache/LMCache/issues/3388)。

## 7. MFU 统计经验

使用 [MFU 实际形状估算模块](../../examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/diagnostics/mfu_estimator.py)，按真实调度与模型 decoder replay 保留行数估算主模型逻辑主要矩阵 FLOPs，计入 DSpark 主模型验证，排除独立 draft 网络、无效 padding 及重复 TP 物理运算。FP8 稠密参考每卡 4.50 PFLOPS，FP4 13.50 PFLOPS，30 秒对齐完整区间（历史各 29 个区间）。MFU 是逻辑计算量与参考峰值的比值，结合 SM/HBM 与通信解释。

| 形态（历史最大已测 SLO 并发） | GPU 数 | Mean（%） | Min（%） | P50（%） | P90（%） | P95（%） | P99（%） | Max（%） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 双 TP4 C477 全机 | 8 | 4.15 | 3.25 | 3.82 | 5.16 | 5.43 | 5.55 | 5.59 |
| 四 TP2 原配置 C904 全机 | 8 | 7.59 | 6.18 | 7.59 | 8.34 | 9.39 | 10.26 | 10.39 |
| Conditional D1 C932 全机 | 8 | 9.00 | 7.52 | 9.04 | 9.86 | 9.96 | 10.34 | 10.47 |
| Conditional D1 C932 P | 2 | 11.59 | 8.63 | 11.56 | 14.22 | 14.39 | 14.50 | 14.51 |
| Conditional D1 C932 D 汇总 | 6 | 8.13 | 7.15 | 7.97 | 8.92 | 9.33 | 9.47 | 9.50 |

上表均使用 FP8 参考峰值。以下逐节点数值从对应历史正式 case 的 `mfu-summary.json` 与 `input-config.json` 中复核取得，每个节点均有 29 个有效对齐区间。

| 形态 | Worker | 角色 | GPU 数 | Mean（%） | Min（%） | P50（%） | P90（%） | P95（%） | P99（%） | Max（%） |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 双 TP4 C477 | worker-a | agg | 4 | 4.16 | 3.06 | 4.11 | 5.33 | 5.42 | 5.77 | 5.89 |
| 双 TP4 C477 | worker-b | agg | 4 | 4.14 | 2.85 | 3.95 | 5.29 | 5.37 | 5.58 | 5.65 |
| 四 TP2 C904 | worker-a | agg | 2 | 7.47 | 5.39 | 7.39 | 8.43 | 8.80 | 10.05 | 10.46 |
| 四 TP2 C904 | worker-b | agg | 2 | 7.65 | 5.64 | 7.46 | 8.80 | 10.31 | 11.83 | 12.12 |
| 四 TP2 C904 | worker-c | agg | 2 | 7.86 | 5.19 | 7.91 | 9.47 | 9.75 | 10.38 | 10.60 |
| 四 TP2 C904 | worker-d | agg | 2 | 7.40 | 5.72 | 7.28 | 8.61 | 9.11 | 9.84 | 10.00 |
| Conditional D1 C932 | worker-a | prefill | 2 | 11.59 | 8.63 | 11.56 | 14.22 | 14.39 | 14.50 | 14.51 |
| Conditional D1 C932 | worker-b | decode | 2 | 7.87 | 6.11 | 7.71 | 8.90 | 9.12 | 9.81 | 10.07 |
| Conditional D1 C932 | worker-c | decode | 2 | 8.06 | 6.70 | 8.14 | 9.10 | 9.16 | 9.40 | 9.49 |
| Conditional D1 C932 | worker-d | decode | 2 | 8.47 | 6.93 | 8.41 | 9.52 | 9.92 | 10.55 | 10.79 |

下一轮最终最大达标点按每个 Worker 单独输出全部分位数、有效区间数、GPU ID、角色及实际模型形状覆盖率，同时保留 P/D 与全机汇总。汇总分布必须由按时间对齐的 FLOPs/s 与 GPU 峰值计算。

## 8. DeepSeek 实验资源交接边界

实际历史实验使用外部已授权并交接的单机八卡资源，需提前核验 GPU 归属、环境与实验窗口。搜索未完成时可在资源截止前冻结有效通过点、超标点、已完成候选和下一步，结束 DeepSeek 负载并释放其容器及资源。保存本任务实际停止和资源释放的证据，供外部资源管理流程完成后续交接。

本 Workflow 维护 DeepSeek 优化和实验经验；资源交接、其他生产服务的接管及恢复由对应的外部流程负责。

## 9. 证据索引及持续维护

以下文件名相对于外部 TASK_ROOT；仓库内保存经审计的结论、可公开参数、代码、合同和相对证据索引。原始测量、现场部署、服务日志及外部数据留在授权环境。

- `supplement-20261219-night/report_by_zh/261220_DeepSeek-V4.1-Flash-1214_B300补测与拓扑对比.md`
- `supplement-20261221-night/report_by_zh/20261221_四TP2吞吐与Conditional_1P3D瓶颈排查.md`
- `supplement-20261221-night/report_by_zh/20261221_DeepSeek四TP2双TP4_SLO最大并发MFU对比.md`
- `report_by_zh/20261219_PD分离审查与社区调研.md`
- `report_by_zh/20261219_PD分离参数复核_InferenceX.md`
- `report_by_zh/20261221_DeepSeek-V4.1-Flash-1214_1P3D参数候选收益优先级.md`
- `report_by_zh/20261221_DeepSeek-V4.1-Flash-1214_LMCache实验与社区调研总结.md`

后续每条经验须记录日期、候选与配置身份、现象、原始证据及调研来源、验证的因果链、参数调整与对照结果、当前适用范围、剩余不确定性和下一步，并同步修改相关 Workflow 规则及合同。新结果经同一 Agent 的 evaluator 离线复核后普通提交并推送本分支。未执行的候选与有效失败样本分别记录。

本轮起点：四 TP2 的 Graph 1152 新边界待测；Conditional D1 最大达标 C932，优先 P budget 对照、随后按实际瓶颈决策。两种优化形态的完整最终验收尚未完成。

## 10. 2026-12-22 路由与共享池分层复算

在四 TP2、Graph 1152、C800 的历史 25 个正式窗口 Prometheus 快照中，离线复算 Dynamo Router 自身平均耗时 0.18 ms，入口 pending 及 Worker admission queue 均为零。四实例 RPS 为 5.07、5.13、5.02、5.06。Mooncake GET 各实例平均耗时 5.88–6.91 ms、总读取速率约 2.16 GB/s，PUT 平均耗时 0.69–0.81 ms，失败键为零。该采样跨度为 846.47 秒，操作速率使用实际跨度，正式 TPGS 使用 AgentX 原始请求导出窗口。Dynamo 路由选中缓存前缀累计 1.16 G token，最佳可选前缀累计 1.56 G token；应结合真实命中和实例负载评估调高 overlap credit 的收益及代价。

历史 C800 仍有 12.62% slots 准入阻塞，GPU KV 峰值 64.86%。因此第一轮以 Graph 1152 自身 SLO 边界搜索为先，同时采集 Dynamo 路由及 Mooncake 各阶段数据。当前样本支持优先研究 slots、混合迭代和调度容量。路由、共享池在新边界可能成为限制，仍需按新测数据重新定位。相关复算工具位于 `best-deploy/diagnostics/layer_metrics.py`，原始证据索引为 `supplement-20261222-night/evidence/historical-C800-layer-metrics.json`。

Conditional D1 C932 的同法复算显示 Router 自身平均耗时 0.12 ms，P/D Router pending 和 Worker admission queue 均为零。P 的平均请求队列时间 10.07 s，三个 D 为 3.69、4.08、4.15 s。D 上等待启动 KV 加载的平均请求数为 13.20、12.32、14.08，实际 NIXL 交接平均为 0.42、0.37、0.42 s；Mooncake GET 平均为 8.09–13.23 ms。结合 P 的预算命中与 D 的 slots/KV 等待证据，优先验证 P budget，观察 D 准入是否随 P 的服务率提升成为关键路径。D 的加载启动等待、实际 NIXL 交接和 Mooncake 操作是独立的观测阶段，不能由等待数量直接推断 NIXL 带宽饱和。原始证据索引为 `supplement-20261222-night/evidence/cases/1p3d-conditional-d1/C932/`。

离线统计须按 Prometheus 类型区分 gauge 与累计 counter，包括名称以 `_count` 结束的 admission queue gauge。正式采样缺失、计数器中途重置时保留不可复算状态。以 Mooncake GET/PUT 单次操作耗时及请求加载前后等待分别判断传输和准入瓶颈。有效正式性能样本若同时发生 KV 写入或其他真实服务故障，保留其原始 SLO 复算、另外判定固定门禁失败，避免误将真实服务故障归入回放工具无效而重复测试。

### Graph 1152 的新边界搜索及瓶颈转移（截至 19:07）

| AgentX 并发 | 平均 TTFT（s） | 平均 TPOT（ms） | Total TPGS | SLO |
|---:|---:|---:|---:|---|
| 904 | 6.00 | 35.60 | 256,321.09 | 通过 |
| 960 | 8.19 | 36.29 | 252,846.52 | 通过 |
| 1024 | 11.26 | 36.53 | 251,771.90 | 超标 |

三个正式单轮结果均已复核逐请求 raw、资源采样、分层指标、调度统计及 MFU 原始模型形状。C960 至 C1024 为当前已知区间，C992 已进入二分搜索。C904–C1024 的 Pure Decode 平均执行耗时保持约 21–22 ms，各实例 slots 阻塞约 31%–36%，C1024 的 Waiting 已达到 52.80–60.36 而 KV 峰值为 77.34%。C904 的均匀 Decode query 最大 1152 token，未越过当前 Graph，1153–1344 token 的 NONE 形状记录仅占各实例约 0.58%–0.68%。Dynamo 入口与 backend admission 队列均为零，KV 等待启动均为零，Mooncake GET 平均处于 6.68–8.31 ms，未记录失败键。TTFT 上升先突破 SLO，TPOT 仍有较大余量，候选调整应优先验证扩大 slots 至 224 并将 Graph 覆盖至 1344 的耦合组合。当前记录为搜索阶段，最终性能同比采用各配置自身 C* 对应的 T*。

首次实施支持连续自动粗扫与整数二分的候选队列。每一正式样本写入独立证据目录，离线核对 SLO、Scheduler/Graph 原始记录、资源采样和分层指标后自动进行下一可用并发；若实际运行固定门禁失败或证据不一致，保存现有有效记录并切回 analyst 定位。历史同配置 C800 经配置指纹及原始请求复算，作为有效下界直接复用。原始证据索引为 `supplement-20261222-night/evidence/cases/4tp2-graph1152/`。

### Mooncake high watermark 过高导致 NO_AVAILABLE_HANDLE（20:17）

Graph 1152、192 slots、2 TiB CPU RDMA 共享池、high watermark 0.95 的 C992 为有效达标下界（TTFT 9.99 s、TPOT 36.62 ms、TPGS 250,518.35）。C1008 为有效 SLO 超标点（TTFT 10.84 s、TPOT 36.77 ms、TPGS 249,412.21），另有 Worker C 的 `save_put` 记录三次部分失败、共 3 个键。自动二分在固定门禁告警后暂停。以下是正式窗口中的因果证据。

| 时间（北京时间） | 证据 |
|---|---|
| 20:02:55 | 共享池占用 94.70%，尚低于 95.00% 淘汰阈值 |
| 20:03:01.211 | Master BatchPutStart 空间不足，客户端保存返回 `NO_AVAILABLE_HANDLE (-200)` |
| 20:03:01.218 | 实际占用 94.79%，失败驱动异步 Evict，未达到配置水位 |
| 20:03:05.870 | 批量淘汰结束，耗时 4.65 s，淘汰 1,118,481 个键 |
| 20:03:15 | 池占用回落至 85.40% |

共享池全局占用比例低于阈值时仍可能存在可用分配句柄不足。实际实现对 -200 标记请求跳过后续写入，等待存储成功后解除压力；仅针对全部 shard 已满足的逻辑 KV block 发布完成的缓存事件。客户端表面读写失败与 Master 内部触发回收必须分别记录。社区已指出当淘汰进度落后于持续分配时可以提前触发回收，参考 [Mooncake Issue #915](https://github.com/kvcache-ai/Mooncake/issues/915)、[Mooncake Issue #2430](https://github.com/kvcache-ai/Mooncake/issues/2430)、[Mooncake Store 错误码](https://kvcache-ai.github.io/Mooncake/troubleshooting/error-code.html)。

本轮当前候选调整 `--eviction_high_watermark_ratio=0.90`、保持 `--eviction_ratio=0.1` 与 2 TiB RDMA 共享池，并将四 TP2 slots 提至 224、Graph 至 1344。旧 95% 水位配置的 C992–C1008 有效区间保留，固定存储门禁失败后优先解决真实容量压力。新的高水位是所有后续形态的共同对齐参数，slots/Graph 和水位存在耦合，验证收益时应明确该配置身份。90% 水位当前仅完成配置冻结并进入装载，尚待正式窗口实际主动淘汰和零失败证据验证。增加 `/metrics/summary` 原始快照及 Master `EVICT-TRIGGER / EVICT-RESULT / BatchPutStart` 正式日志证据，以判断最大占用、主动回收、可用句柄失败及淘汰性能。原始索引为 `supplement-20261222-night/analysis/C1008-mooncake-pressure-detail.log` 及 `supplement-20261222-night/evidence/cases/4tp2-graph1152/C1008/`。

**22:57 更新，90% 水位通过主动淘汰压力复核。** C1120 预热阶段发生两次按水位主动回收。随后正式 900 秒窗口于 22:49:22.160（北京时间）在 `memory_ratio=0.900001`、`need_mem_eviction=0` 条件下触发第三次回收，22:49:29.044 回收结束，6.88 s 内淘汰 1,061,956 个键。Master 空间分配失败键、各 Worker 实际 GET/PUT 失败键均为零；与旧 95% 水位由分配失败触发回收形成可核对的因果对照。正式原始请求、Master 事件、Prometheus 分层序列、资源/调度和模型实际形状全部离线一致。2 TiB RDMA 共享池容量保持原规则。后续候选以 90% 水位对齐并持续观察实际淘汰及故障计数。原始证据位于 `supplement-20261222-night/evidence/cases/4tp2-s224-g1344-mc90/C1120/`。

| 新候选 224/1344/90% | 平均 TTFT（s） | 平均 TPOT（ms） | Total TPGS | SLO |
|---:|---:|---:|---:|---|
| C992 | 5.05 | 39.08 | 269,979.97 | 通过 |
| C1088 | 9.31 | 40.37 | 263,642.92 | 通过 |
| C1152 | 11.74 | 41.31 | 261,278.18 | 超标 |
| C1120 | 11.17 | 41.37 | 258,379.26 | 超标 |

C1088–C1120 继续整数二分，最高已测达标并发较旧配置 C992 提升 9.68%。GPU KV 峰值已达 95.06%，C1088 起出现少量 KV 分配等待分支但 preemption 为零，实际高负载 NVML 显存最高 272,612 / 275,040 MiB。进一步优化应同时确认 slots 准入、实际 KV 容量及混合负载/显存峰值，依据真实余量选择参数。

### 2026-12-23 01:47 四 TP2 新整数边界闭合

| 配置 | 最高达标并发 | 相邻超标并发 | 平均 TTFT（s） | 平均 TPOT（ms） | C* Total TPGS | 八卡总吞吐（tok/s） |
|---|---:|---:|---:|---:|---:|---:|
| 四 TP2 原始配置 | 904 | 905 | 9.76 | 42.68 | 207,311.35 | 1,658,490.80 |
| 224 slots / Graph 1344 / 90% Mooncake 水位 | 1096 | 1097 | 9.91 | 41.18 | 259,413.57 | 2,075,308.59 |

新边界较原始 C904 的并发提高 21.24%，边界 TPGS 提高 25.13%。C1096 缓存命中率 95.20%、Output TPGS 1,945.36；其相邻 C1097 平均 TTFT 10.07 s 超标。旧 Graph 1152/95% 水位配置的 C992 达标、C1008 超标，仅形成有效区间；该配置曾发生共享池写入失败，因而未作为精确边界对比。Graph 1344 充分覆盖 C1096 均匀 Decode 的实测最大 query 形状 1344，范围内 NONE 为零。正式窗口 GPU KV preemption 为零、Mooncake Master 分配和 Worker GET/PUT 失败均为零，并实际触发主动淘汰。调度侧 KV 容量等待分支为 2 次，单独记录。

| Worker / 汇总（C1096） | MFU Mean（%） | Min（%） | P50（%） | P90（%） | P95（%） | P99（%） | Max（%） |
|---|---:|---:|---:|---:|---:|---:|---:|
| Worker A | 9.47 | 8.09 | 9.60 | 10.37 | 10.76 | 11.39 | 11.55 |
| Worker B | 8.90 | 6.92 | 8.73 | 10.07 | 10.11 | 10.43 | 10.55 |
| Worker C | 9.07 | 7.60 | 9.02 | 10.11 | 10.42 | 11.46 | 11.81 |
| Worker D | 9.68 | 7.71 | 9.70 | 11.25 | 11.69 | 13.42 | 14.02 |
| 八卡汇总 | 9.28 | 7.96 | 9.22 | 10.03 | 10.42 | 10.82 | 10.89 |

另在 C1100 实际发生 4 次 GPU KV preemption：Worker D 两次相邻快照之间计数由 0 增至 4，GPU KV 由 93.50% 回落至 89.11%。实际固定 Scheduler 源码明确运行请求的 KV `allocate_slots` 无法提供新增块时可选择抢占活动请求释放空间。C1098 的实际 GPU KV 峰值已达 98.87%，真实 NVML 峰值距物理显存约 2.37 GiB，当前新边界继续扩 slots 或单纯增加 KV 显存预算存在实际容量限制。应先评估活动请求数、模型/激活/Graph 固定开销、缓存布局以及路由负载差异的可改进方向，保持功能门禁。当前四 TP2 精确边界已核验，随后验证 Conditional 1P3D P budget 24576 候选；两种形态的整体性能收敛及 Day0 正式验收仍待完成。原始证据索引为 `supplement-20261222-night/evidence/cases/4tp2-s224-g1344-mc90/C1096/`、`C1097/`、`C1100/`。

### Conditional 1P3D 的 P budget 与实际路由负载

2026-12-23，P budget 24576、D 224 slots / Graph 1344、Mooncake 2 TiB RDMA / 90% 水位候选在 C932 达标，TTFT 9.83 s、TPOT 30.71 ms、TPGS 260,648.73；原 D1 (P budget 16384 / 95% 水位) 同并发为 9.86 s、31.77 ms、254,165.03。P 调度 tokens/s 从 54,226.87 提升至 57,112.21（+5.32%），非空步 token budget 命中由约 61% 降至 51.24%，P 请求队列历时由 10.07 s 降至 9.15 s。P 平均 Waiting 仍有 95.27，D 端 Waiting 24.81–33.12，GPU KV 峰值 95.70%，NIXL 实际传输均值约 0.36–0.41 s，GPU KV 抢占及 Mooncake 分配和读写失败为零。已验证 IPC 事件与 Decode 新生成完整 KV 块跨角色回读。C932 是本配置已测达标点，其自身 SLO 最大并发仍须完成整数搜索。

新增实际 Dynamo per-worker gauge 审计。C932 P 的活跃 Prefill tokens 均值约 10.61 M，每个 D 约 0.84–1.11 M；各 D 的 `runtime_config.total_kv_blocks=361913`，block size 128。`decode_busy_threshold=0.85` 对应约 307,626 个逻辑 block，26 个正式快照中三个 D 分别有 10、10、9 个快照的 active decode blocks 高于该门槛，峰值为注册容量的 97.65%–98.21%。此处逻辑 block 与 vLLM 物理 KV 占用分别核验。每请求 busy guard 还涉及 projected 新增 blocks，快照计数不能直接作为 guard 命中率。结合 P 排队、D TPOT 余量、实际 GPU KV 及抢占，评估是否允许更多本地 Prefill；若选择调高 D busy threshold，需要以冻结候选自己的 C*/T* 及实际旁路比例、P/D 队列、KV 和 TPOT 验证收益。原始证据索引 `supplement-20261222-night/evidence/cases/1p3d-conditional-d1-p24576-mc90/C932/` 及离线 audit 回执。参数机制参考 [Dynamo Conditional Disaggregation](https://docs.nvidia.com/dynamo/dev/knowledge-base/modular-components/backends/conditional-disaggregation)。

同一 C932 的 Router `input_sequence_tokens_count` 按 phase 增量分别为 P 9,270、D 18,810，合计等于 `requests_started_total` 的增量；由此估算本地 Prefill 路径比例 50.72%，按 P/D 完成数估算则为 49.42%。P 的 Router 已选缓存前缀占输入 29.29%，Worker 实际 reused tokens 占 93.72%。路由估计和实际缓存复用的差异说明应分别分析设备前缀索引和共享池实际加载。D 的阶段计数包含本地和远端路径，不应直接换算逐请求 effective ISL。vLLM 的共享池路由索引在 Dynamo v1.8.0 支持矩阵仍处于集成阶段，SGLang HiCache 共享池路由参数不可直接套用。参考 [Dynamo v1.8.0 Engine KV Cache Offloading](https://docs.nvidia.com/dynamo/v1.8.0/knowledge-base/modular-components/backends/kv-cache-offloading)。

C1024 平均 TTFT 13.58 s 超标，TPOT 31.39 ms，TPGS 256,860.39；零实际 GPU KV 抢占、Mooncake 分配及读写失败、NIXL 失败。P Waiting 从 C932 的 95.27 升至 174.28，容量等待 143.44，P 请求排队均值从 9.15 s 增至 17.76 s，而 Prefill 执行均值仅从 0.84 s 增至 0.87 s。P 实际调度吞吐从 57,112.21 降至 54,944.79 tokens/s；三个 D Waiting 28.60–29.52，物理 KV 峰值约 87%–88%，NIXL 实际传输均值 0.38–0.42 s。D 的活跃 Decode 逻辑 blocks 峰值约为注册容量的 87.51%–87.67%，25 个快照分别有 7、10、9 个超过 0.85 门槛。相比 C932，P 容量等待增长显著，D 的物理 KV 峰值下降且 TPOT 保留约 18.61 ms 余量。因此先完成 0.85 配置自身整数边界，随后准备单变量 `decode_busy_threshold=0.90` 候选，预计更多请求走 D 本地 Prefill。其 projected 逻辑 block 阈值增加约 18,096，实际物理 KV 峰值与抢占、混合步及 TPOT 必须同步监控。由于 C932 的 D GPU KV 峰值曾达 95.70%，不能直接判定该阈值有正向收益，需以新候选实际 C*/T* 和固定门禁验证；P budget 32768 暂列后续候选。原始证据索引同候选 `C1024/` 目录与 audit 回执。已冻结 0.90 配置，未执行正式测试。

### 使用实际旁路路由事件验证请求关键路径

固定前端 INFO 日志的 `Conditional disagg routing to decode worker` 提供实际旁路路径和 `net_new_tokens`，并包含可与 AgentX 正式请求关联的 `x_request_id`。新增离线诊断工具 `conditional_route_audit.py`：匹配正式成功请求、按本地及无本地事件分组复算、保存最小数值证据，独立验证文件哈希及整体请求数、token、TTFT、TPOT，结合 P/D 完成数与 Router phase 计数核对事件覆盖。实测两档覆盖匹配均无重复、无解析失败，全部聚合指标复算一致；无需改变当前日志级别。

| 并发 | 请求路径 | 正式请求数 | 占比（%） | TTFT Mean（s） | TTFT P90（s） | TPOT Mean（ms） | 缓存命中率（%） |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 932 | 本地 Prefill | 9,695 | 50.90 | 3.79 | 8.52 | 29.83 | 94.98 |
| 932 | 远端 Prefill（旁路补集） | 9,352 | 49.10 | 16.08 | 26.86 | 31.62 | 95.47 |
| 1024 | 本地 Prefill | 10,039 | 53.65 | 3.79 | 9.44 | 30.65 | 94.95 |
| 1024 | 远端 Prefill（旁路补集） | 8,673 | 46.35 | 24.92 | 40.30 | 32.24 | 95.35 |

进一步按照 ISL、OSL 与缓存命中率对四组请求分层，87 个共同区间各取最小组请求数作为同权重，折合每组 7,567 个请求。对应标准化 TTFT 为 C932 本地 3.96 s / 远端 15.84 s、C1024 本地 3.93 s / 远端 24.54 s；标准化 TPOT 分别为 30.30 / 31.46 ms 和 31.21 / 32.05 ms。控制请求构成后，C1024 的远端路径耗时增加仍然显著，与 P 队列证据一致。C1024 本地旁路中 5,185/10,039（51.65%）的路由预计 net-new tokens 已达或超过 4096，实际 `isl_or_load` policy 需依靠 P busy 条件才能允许这些请求旁路。对已有旁路机制的优化优先检查 D busy guard 和真实 KV 资源，相比简单扩大 ISL 阈值或继续扩大 P budget，该选择有更直接的请求路径证据。源码参考 [Dynamo v1.8.0 旁路决策](https://github.com/ai-dynamo/dynamo/blob/v1.8.0/lib/router/host/src/prefill_router/conditional_bypass.rs)、[实际路由事件](https://github.com/ai-dynamo/dynamo/blob/v1.8.0/lib/router/host/src/prefill_router/mod.rs) 与 [策略实现](https://github.com/ai-dynamo/dynamo/blob/v1.8.0/lib/router/worker-selection/src/conditional_disagg.rs)。证据索引为两个 case 的 `conditional-route-audit.json`、`conditional-route-evaluator.json`、`conditional-route-strata.json` 和共同分层比较回执。D busy 0.90 候选尚未完成测试。

后续 C978 和 C955 均超标，平均 TTFT 11.58 / 10.68 s，TPOT 32.03 / 31.34 ms，TPGS 256,231.45 / 257,430.74。实际匹配本地 Prefill TTFT 分别 3.57 / 3.67 s、远端补集 20.51 / 18.22 s，与 P 平均 Waiting 137.85 / 113.77 的变化一致，所有离线诊断及路由证据复核通过。C955 的 Mooncake Master 正式窗口再次在 `memory_ratio=0.900011, high_watermark=0.90, need_mem_eviction=0` 主动淘汰 1,062,066 个键，耗时 4.42 s，Master 分配、Worker GET/PUT 失败为零；因此 90% 水位修复同时获得四 TP2 和 Conditional 1P3D 的高利用率正式验收证据。

最终 P budget 24576 / D busy 0.85 的整数边界于 06:54 闭合，C932 达标、C933 TTFT 10.44 s / TPOT 32.16 ms 超标。C932 TPGS 260,648.73、八卡 2,085,189.81 tok/s、Output TPGS 2,020.03、缓存命中率 95.26%；较 D1 原边界最大并发提升 0.00%，T* 提升 2.55%。其三 D 纯 Decode query 最大 1344，捕获范围内 NONE、超上限 query、实际 GPU KV 抢占、NIXL 失败、Mooncake 读写与 Master 分配失败均为零，实际调度分配等待分支 22 次。该候选 P 处理能力提高有限，仍有远端 P 队列积压。四 TP2 优化后边界 C1096/T*259,413.57，Conditional 1P3D 边界 C932/T*260,648.73，现有两配置的并发及吞吐各有优势，均保留以便继续寻优。已提交 0.90 D busy 单变量候选，实际自身边界待测。

| C932 MFU（FP8 dense 参考） | Mean（%） | Min（%） | P50（%） | P90（%） | P95（%） | P99（%） | Max（%） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Worker A（P） | 12.21 | 9.27 | 12.28 | 14.14 | 14.89 | 15.62 | 15.84 |
| Worker B（D） | 8.25 | 7.04 | 8.24 | 9.18 | 9.37 | 9.60 | 9.64 |
| Worker C（D） | 8.20 | 6.80 | 8.17 | 9.19 | 9.33 | 9.80 | 9.99 |
| Worker D（D） | 8.30 | 6.52 | 8.12 | 9.74 | 10.21 | 10.95 | 11.21 |
| Decode 汇总 | 8.25 | 6.79 | 8.32 | 8.98 | 9.19 | 9.61 | 9.74 |
| 全机 | 9.24 | 7.92 | 9.37 | 10.16 | 10.24 | 10.74 | 10.92 |

源码进一步确认 P busy 条件使用 active prefill tokens 与 `threshold × prefill_token_capacity` 比较，D busy 保护使用 projected 逻辑 Decode blocks 与 `threshold × total_kv_blocks` 比较。当前 P busy 4.00 对应 98,304 tokens，C932/C943/C955/C978/C1024 超过该线的实测快照分别 19/26、22/25、20/26、18/26、21/25。结合已旁路的绝对 ISL 超阈值请求占比，P busy 现有条件已在高压段发挥作用，继续降低 P 门槛的优先级较低。源码参考 [Dynamo v1.8.0 Scheduler AdvisoryWorkerLoad](https://github.com/ai-dynamo/dynamo/blob/v1.8.0/lib/router/scheduler/src/types.rs)。

### 单路由参数候选的初始化耗时与 kernel cache

D busy 0.90 候选仅变更 frontend 路由阈值，实际 Compose、后端参数、D 注册容量 361,913 blocks、P 注册 token budget 24576、2 TiB Pool 及 90% 水位均核对一致。本次装载从 06:56:40 到 07:30:18，持续约 33 分 38 秒，三个 D 先完成初始化，P 的 24576-token FlashInfer autotune 持续运行，日志出现未覆盖的 `mxfp8_gemm` 形状和逐组调优结果，P GPU 实际利用率仍约 77%–79%。原 kernel seed 工具跳过同一实验窗口的已完成运行目录，这两候选都引用较早的 12 月 21 日缓存，额外消耗实验窗口。后续仅修改 frontend 参数时，检查最近完成、已停止的兼容父候选的模型、engine、GPU/TP、角色、后端实际参数及缓存格式，选择已经稳定写入且通过校验的 kernel cache 作为新 seed，再冻结新 Compose 和 manifest。优先进行真实初始化时长及 readiness 兼容性验证。新候选已通过四实例实流、IPC KV 事件、2 TiB RDMA 与 Decode 新完整 KV 回读，07:30:18 开始 C932 正式实验；该启动优化为下一窗口待验证经验。

### D busy 0.90 的首档同并发验证

C932 平均 TTFT 9.48 s、TPOT 30.79 ms、TPGS 262,803.42，对同并发 0.85 父候选分别改善 TTFT 3.52%、提高 TPGS 0.83%。实际旁路比例 50.94% 对 50.90%，整体比例变化很小；P Waiting 由 95.27 降至 56.65、平均请求队列 9.15 s 降至 5.12 s，而三个 D Waiting 从 24.81–33.12 增至 36.15–44.58，KV 等待启动 19.35–23.96。新候选实际 D GPU KV 峰值最高 93.16%，分配等待分支 28 次，零实际抢占、NIXL 失败、Mooncake 失败。D 混合执行均值约 85.16–86.99 ms；实际 NIXL 传输均值 0.44–0.46 s。实际旁路组本地/远端 TTFT 为 5.03/14.10 s，父配置为 3.79/16.08 s。使用 85 个共同 ISL/OSL/缓存分组与 7,886 个同权重请求，标准化值分别为 5.19/13.84 s 和 3.92/15.82 s。提高 D busy 阈值在该并发表现为 P/D 等待位置重新分配、整体 TTFT 小幅改善，尚未证明通过增加整体本地 Prefill 比例获得收益。建议使用两配置自身整数边界判断有关 C*/T* 的结论，持续监控 D KV 准入与混合负载。原始样本与逐请求审计均已通过，C932 为此候选当前通过下界，C1024 正在进行。

C1024 平均 TTFT 13.71 s、TPOT 31.66 ms、TPGS 258,039.84 超标，P Waiting 134.68、平均队列 14.21 s，D Waiting 41.92–45.32、KV 等待启动 20.36–21.56、物理 KV 峰值 95.70%，实际分配等待分支共 20 次，GPU KV 抢占与 NIXL、Mooncake 失败为零。同并发父配置 D KV 等待启动仅 8.32–9.56。双方实际旁路比例 53.95% 对 53.65%；控制同一 ISL/OSL/cache 分布后的本地 TTFT 由 3.95 增至 5.53 s、远端 24.59 降至 23.25 s。阈值提高缓解了 P 端排队，但 D 端准入积压增大，整体 C1024 TTFT 未改善。当前新配置边界 C932–C1024，已进入 C978。

最后 C978 平均 TTFT 11.56 s、TPOT 31.52 ms、TPGS 256,446.50 超标，P Waiting 91.23、队列 9.23 s，三个 D Waiting 31.54–51.31、KV 启动等待 12.42–23.38、GPU KV 峰值 96.84%，调度分配等待分支 26 次、零实际抢占与 KV/NIXL/Mooncake 失败。相同请求构成下 0.85→0.90 的本地 TTFT 3.71→5.33 s、远端 20.14→18.01 s，P/D 等待变化在三个并发的对照中一致出现。当前 0.90 配置有效下界 C932/T 262,803.42、超标上界 C978，下一待测 C955，精确 C* 未闭合。该窗口共完成 25 个有效正式 Case，四 TP2 与 0.85 Conditional 1P3D 各自精确通过/超标边界已核验。后续继续验证独立异步加载准入和已冻结的非 PD 路由候选；各层数据和配置保持对应的原始身份，整体性能寻优、参数充分性和最终 Day0 验收仍待完成。

### Decode slots 与异步 KV 加载准入的实现限制

当前固定镜像 vLLM 0.33.0 实际 Scheduler 先检查 `num_running >= max_num_active_reqs`，直接退出等待队列调度循环；该检查位于 connector 查询和异步 KV 加载处理之前。D Running 达 224 slots 时，即使物理 GPU KV 尚有余量，等待启动的异步加载请求也需等待调度容量。这解释了 D 的 `waiting_to_start` 积压与 NIXL 实际传输延迟需要分别定位的原因。0.90 C1024 满 slots 且有启动等待的 11 个快照中，8 个 held loads 小于 16、10 个小于 24；三个 D 此类快照物理 KV 峰值约 83%/73%/84%，整体峰值 95.70%。三个 D held loads 均值 5.64/5.56/7.80、P90 15.80/12.00/22.80，启动等待峰值 81/55/80。

上游 [vLLM PR #65319](https://github.com/vllm-project/vllm/pull/65319) 已于 2026-11-03 合入 main（`56e993a68990cd3bb0719d5d91dab549ce0d5a79`），提供 `--max-num-inflight-kv-loads` 和 `may_load_async` connector hook，允许独立限制已持 KV 块的异步请求，并在运行 slots 满时启动加载。当前固定镜像源码没有该参数。已对实际镜像的 5 个相关 vLLM 源文件保存基线 SHA，离线干净应用 #65319 源码变更且全部语法编译通过；诊断 Scheduler 已适配新增异步队列、cap 阻塞及满 slots 启动加载计数，原 MFU 观察保留。后续 [PR #61725](https://github.com/vllm-project/vllm/pull/61725)（`dc74b8cbbbe3dbb9399fe369757d63defd614cc2`）的顺序 apply-check 也通过。当前状态为源码适用性验证，实际 connector 生命周期和 GPU 测试待完成。

PR #65319 的 remote prefill lifecycle 测试及辅助 fixture 可应用至 v0.33.0 上游测试基线并通过语法编译。重新核对完整上游标签后，确认 PR 修改的两个 P2P 虚拟 Scheduler 测试在 v0.33.0 中尚不存在，保留该标签原有 P2P fixture。

进一步复核 P24576、D busy 0.85/0.90 的 7 个正式 Case、540 个 D 节点快照，其中 89 个同时满足 Running 达 224 及 KV 等待启动大于 0。以下按现有 held loads（进行中及完成待运行）静态评估全局加载上限。

| cap | 历史 held 达到或超过 cap | 满 slots、有启动等待且 held 低于 cap | 后一采样占比 |
| ---: | ---: | ---: | ---: |
| 16 | 103/540（19.07%） | 64/89 | 71.91% |
| 24 | 59/540（10.93%） | 78/89 | 87.64% |
| 32 | 41/540（7.59%） | 82/89 | 92.13% |

上述三组可提前加载的满 slots 采样均存在低于 90% 的物理 KV 占用，实际新加载需占用多少 blocks 仍由真实分配决定。首轮候选由 cap16 调整为 cap24，兼顾现有 held loads 与满槽时的提前加载机会。MooncakeStoreConnector 的外部命中默认异步加载，当前上游 `may_load_async` 主要按 `do_remote_prefill` 分类。本地 Mooncake 命中处于普通等待队列时，全局 cap 可以阻止该队列的后续扫描。因此诊断应按普通等待、提前加载和持块队列分别统计 cap 阻塞与加载启动，并独立验收混合本地和远端的加载生命周期。

在选定的已验证父配置上只对 D 启用 `max_num_inflight_kv_loads=24`，保持 P、D slots、Graph、token budget、Mooncake 2 TiB 和 SLO。复核 upstream 的 Scheduler、remote prefill/decode lifecycle、KV load failure/cancellation 测试及实际 NIXL、Mooncake 新 KV 回读、DSpark。统计满 slots 时提前启动、inflight cap 阻塞、物理 KV 峰值、抢占、普通队列阻塞以及自身 C*/T*；依据实测决定 cap32 或更小值。若大量加载启动导致调度步耗时激增，评估 #61725 每步 2 或 4 个新加载。当前 D 物理显存实际峰值距满约 3.17 GiB，增加 slots 或 KV 池须依据实际显存。D 16384 budget 命中约 3.61%–4.91%，另可对照 D budget 12288 的激活开销和可用 KV 容量。此处为实测日志与源码支持的候选，模型边界收益待验证。

本轮 Conditional PD 候选启动曾耗时超过 33 分钟，P 的 FlashInfer autotune 占用大量窗口。启动新候选前复用同一窗口已成功停止、readiness 与 manifest 哈希匹配且 worker kernel 参数一致的父配置 DeepGEMM/FlashInfer 缓存。只忽略运行专用 KV namespace 及本次 Scheduler 准入 cap，保留实际 batch、Graph、模型、镜像与角色等影响 kernel 的参数。部署器在持有实验服务锁并确认无任务容器后刷新尚未启动的候选缓存，保存实际来源和 SHA，已启动候选及正式成绩身份保持稳定。此逻辑通过匹配源、不同 token budget、无效 readiness、未停止来源及启动后禁止刷新等本地配置 fixture，真实启动节省时间待后续验证。

截至本轮暂停，匹配 Engine ID 的 NVIDIA 镜像已下载至本机，解包后的 5 个 vLLM 基线文件 SHA 与正式实验镜像一致。CPU namespace 的首次 baseline fixture 启动因只读 rootfs 缺少挂载目标而失败，已调整本地测试启动器的挂载目标创建顺序，尚待重新执行。没有获得实际 Scheduler 生命周期通过证据，异步 KV backport 仍待功能和真实模型测试。已冻结 Decode 专用挂载适配器和混合 Mooncake/NIXL 准入测试 fixture，后续从该处继续。

### 四 TP2 的同快照 Dynamo 负载与物理 KV 关联

在 C1096/C1098/C1100 的正式原始快照中逐 Worker 匹配 Dynamo active decode blocks 和实际 vLLM KV 使用率，Pearson r 为 0.98–1.00。逻辑 block 可用于追踪负载变化，但绝对关系随并发/实例变化，例如 C1096 Worker C 的 383,377 逻辑 block 对应 90.82% 物理占用，C1098 Worker B 的 365,257 则对应 98.87%。C1096 平均活动 Decode 请求数已较均衡，Router 活跃 Prefill tokens 的实例峰值约 6.94–19.95 M。C1100 D 的 4 次实际 KV 抢占发生在两个相邻采样间：前一采样活跃 Prefill tokens 17.52 M、物理 KV 93.50%、Running 183，后一采样 Prefill tokens 3.90 M、Running 223、KV 89.11%。该观测提示新到达的长输入与 KV 准入突发需要进一步控制。相比先增加 active request 权重，下一四 TP2 候选冻结 `prefill_load_scale` 从 1.00 提至 1.50，其他 224 slots、Graph 1344、90% 水位及共享池均沿用 C1096 父配置，评估实际 Prefill 峰值、KV 容量与路由局部性及自身 C*/T*。尚未测试该参数收益，应结合路由选中/最佳 KV 前缀及真实请求分布验证。参考 [Dynamo v1.8.0 Router Configuration and Tuning](https://docs.nvidia.com/dynamo/v1.8.0/knowledge-base/modular-components/router/configuration-and-tuning)。

### 12 月 23 日续测前 CPU 生命周期复核

在与实际 Engine ID 一致、禁止 GPU 与外部网络的本机隔离 NVIDIA 镜像中，完成原 Scheduler 与现有 Mooncake Decode 修复组合的 103 项 CPU 检查。PR #65319 backport 及保留 MFU、细分 cap 阻塞观测的版本分别通过 111 项 CPU 检查，覆盖新增提前加载、队列顺序、取消及失败回收、默认配置、MultiConnector 分类、混合本地与远端异步加载的行为及 Mooncake Store 修复测试。一次 CLI fixture 因默认模型的离线 snapshot 缺失而失败，调整为已有的 OPT-125M fixture 后完整回归通过。源码 patch、附加观测、测试及 SHA 记录在 `scheduler-async-kv/`。仅允许 Decode 角色加载通过校验的模块，初始 cap 24 及对应用例另行完成实际模型功能验证和独立 SLO 边界，CPU 结果不得推导真实回放收益。

新窗口先闭合 Conditional 1P3D D busy 0.90 的已测 C932/C978 区间，随后优化 Conditional 2P2D、双 TP4。如双 TP4 在自身 C* 和 T* 上均优于四 TP2，再推进 Conditional 1P1D。拓扑优选后，从各自最大达标并发向下补采低于边界的 2 的幂并发（最小 C128），先补最优配置，再补同口径 Baseline，历史匹配有效点直接复用。低并发样本用于完整性能曲线，性能优化仍以 C* 与边界 TPGS 为目标。

### D busy 0.85 与 0.90 的配对归因

续测沿用完全匹配的 C932、C978、C1024 有效历史样本，剩余区间采用整数二分，每配置每并发只测一轮。C955、C943、C937、C934 的 0.90 实测 TTFT 分别为 10.11、10.41、10.35、10.20 s，均超出 10.00 s SLO，TPOT 分别为 30.91、31.29、31.31、31.56 ms。全部正式样本原始记录和诊断复核通过，实际 KV 抢占、NIXL 及 Mooncake 失败为零。

| 并发 | 0.85 TTFT（s） | 0.90 TTFT（s） | 0.85 Total TPGS | 0.90 Total TPGS | 0.85 P Waiting | 0.90 P Waiting |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 955 | 10.68 | 10.11 | 257,430.74 | 261,702.91 | 113.77 | 75.42 |
| 937 | 10.41 | 10.35 | 253,827.37 | 255,495.49 | 106.20 | 62.36 |
| 934 | 10.34 | 10.20 | 253,823.56 | 254,709.16 | 100.58 | 64.00 |

C955 对照中本地旁路比例仅由 51.81% 变为 52.09%。按 85 个共同 ISL、OSL、缓存命中分组与 7,682 个同权重请求标准化，本地 TTFT 由 3.81 s 增至 5.04 s，远端 TTFT 由 17.92 s 降至 15.55 s。C934 两个阈值的本地/远端 TTFT 分别为 4.01/16.97 s 与 5.21/15.56 s，D 平均 Waiting 从 22.85–32.23 变为 37.08–39.27。D 的 KV 启动等待增加至 16.38–17.81，实际 NIXL 传输仍约 0.44–0.48 s。提高阈值改善 P 端积压的同时增加了 D 的调度等待，应检查 D 独立异步 KV 加载准入和混合负载，继续提高 busy 阈值缺少当前资源余量证据。

最终 C933 TTFT 10.38 s、TPOT 31.78 ms、Total TPGS 254,763.27，超标且离线复核通过。Busy 0.90 自身边界为 C932 / T* 262,803.42，八卡吞吐 2,102,427.39 tokens/s，平均 TTFT 9.48 s、TPOT 30.79 ms，缓存命中 95.26%。相较 Busy 0.85，C* 持平、T* 实测增加 0.83%，差异仍处于历史波动需保留不确定性的范围。与当前最优四 TP2 C1096 / T* 259,413.57 相比，C* 低 14.96%、T* 高 1.31%，按双指标保留非支配配置。C932 的三 D slots 阻塞占比为 39.16%/38.43%/41.39%，物理 KV 峰值最高 93.16%，启动 KV 等待均值 23.96/19.35/21.12，均匀 Decode 超 Graph 上限、实际抢占、NIXL、Mooncake 失败均为零。按相同模型执行形状及 FP8 dense 参考峰值复算 MFU，P 12.35%，三个 D 8.05%/8.29%/8.45%，全机 9.28%。上述结果支持继续定位 D 的 KV 准入和混合计算，同时保留阈值调整的有限边界收益。

Conditional 2P2D 旧 C480 正式窗口的两个 P Waiting 均约 0.03、GPU KV 峰值低于 14%，两个 D 分别 Waiting 52.10/36.00，KV 启动等待 27.40/17.30，NIXL 传输约 0.07 s。优先引入已验证的 D slots 224、Graph 1344 与 Mooncake 90% 高水位，P budget 16384、Busy 0.85 保持原值，粗扫从 C600 开始，依据该配置实际 D 阻塞和 P 余量决定下一步。若 D 混合 Prefill 竞争仍强且 P 闲置，检查真实有效 ISL 分布，评估下调绝对阈值，将更多 Prefill 工作交回 P；若 D 启动 KV 等待持续且物理资源有余量，则优先验证独立异步 KV 加载 cap24。以上方向需结合实际正式证据晋级。

### Conditional 2P2D 的实际 KV 容量及 Graph 模式候选

224/1344、Mooncake 90% 水位的 Conditional 2P2D 通过 KV 回读、IPC 路由事件和实流门禁。C600 正式 TTFT 3.97 s、TPOT 25.50 ms、TPGS 210,647.49、缓存命中 95.50%。两个 P Waiting 1.23/0.73，两个 D Waiting 23.19/24.31，slots 阻塞 39.78%/41.01%，GPU KV 峰值 93.90%/87.21%。满 224 slots 且存在待启动 KV 加载的 15 个同步快照，物理 KV 均低于 90.00%，cap24 有持块请求余量的快照为 13 个。C600 支持独立异步加载候选的初始 cap24，但整体峰值仍要求实测分配与抢占门禁。

进一步关联 Dynamo 实际旁路和每个正式请求的缓存命中记录。C600 本地旁路 28.81%，4,215 个本地请求中 820 个 router 估算有效 ISL ≥4096，必定由 `isl_or_load` 的 P busy 条件放行；这组请求占本地实际未命中 tokens 56.90%，TTFT 5.94 s、TPOT 36.49 ms。估算 ISL 2048–4095 的 1,048 个本地请求约占实际未命中 tokens 23.49%，TTFT 1.42 s、TPOT 20.87 ms。P 逻辑 active Prefill tokens 均值 125,779.19/130,378.50，超过实际 P 16K budget 的 4 倍门槛的快照为 11/26、8/26，门槛 8 倍时为 8/26、8/26，16 倍时降至 4/26、3/26。实际 P Waiting 较低；继续考虑路由时，优先在单变量实验中提高 P busy 门槛，观察较高实际计算负载是否转回 P、D 混合竞争是否缓解。由于源码使用 weighted cache credit 计算有效 ISL，不能将日志中的原始 overlap tokens 直接用于 ratio 分支分类。参考 [Dynamo v1.8.0 conditional policy](https://github.com/ai-dynamo/dynamo/blob/v1.8.0/lib/router/worker-selection/src/conditional_disagg.rs) 与 [bypass decision](https://github.com/ai-dynamo/dynamo/blob/v1.8.0/lib/router/host/src/prefill_router/conditional_bypass.rs)。

C720 SLO 数值达标（TTFT 9.89 s、TPOT 25.51 ms、TPGS 218,398.88），但是 D 物理 KV 峰值 99.80%/99.94%，实际抢占为 4/1 次，分配等待分支 601/614 次，D Waiting 71.50/72.73，KV 启动等待 47.92/41.15，NIXL 传输均值 0.68/0.72 s、零失败。两个 P Waiting 3.54/2.92。正式原始数据有效，应记录 SLO 与固定门禁两个判定，不得晋级该候选，也不重复相同配置和并发。自动停止该候选的后续边界搜索，C600 为已测无运行时错误的通过下界。

检查实际 D 单卡物理显存，总容量 275,040 MiB，负载结束后的常驻显存 271,268–271,554 MiB，空闲 2,560–2,846 MiB；实际 KV 池每卡 62.82 GiB，Graph pool 实际 15.07 GiB、估计 24.24 GiB。此时只增加 `gpu-memory-utilization` 或抢先持块会扩大资源压力。官方 [vLLM CUDA Graph 设计](https://docs.vllm.ai/en/stable/design/cuda_graphs/) 与固定 vLLM 0.33.0 `config/compilation.py` 支持 `FULL_DECODE_ONLY`，可保留均匀 Decode Full Graph 并省去混合/Prefill 的 PIECEWISE Graph 捕获。C720 两 D 实际 PIECEWISE 调用比例仅 2.22%/2.54%，因此优先以单变量将 D `--compilation-config` 设为 `{"cudagraph_mode":"FULL_DECODE_ONLY"}`，保持 slots 224、Graph 1344、DSpark 5、P 端和共享池不变。需重新采集真实 KV 容量与显存、纯 Decode Graph shape、混合执行时间、固定 KV 门禁及自身 SLO 边界。该候选已冻结，模型实测待进行。

新版实测 Graph pool 从 15.07 GiB 降至 13.06 GiB，每卡实际 KV 容量从 62.82 GiB 增至 66.19 GiB，模型日志的 token 容量提高 5.37%，功能门禁通过。相同 C720 的 TTFT 为 10.14 s、TPOT 27.11 ms、TPGS 214,116.37，原 5 次抢占降为 1 次，仍不符合固定门禁；D 两实例的混合执行均值从 47.93/48.23 ms 增至 63.67/61.64 ms，纯 Decode 执行均值从 24.08/24.58 ms 增至 26.15/26.21 ms。条件 D 仍承担本地 Prefill，此处 Graph 模式节省显存伴随混合计算代价，实际 SLO/TPGS 未获得收益。下一步回到父配置的 `FULL_AND_PIECEWISE`，考察 D token budget 16384→8192：C720 原两 D 实际观测中 query tokens >8192 的比例仅 1.03%/0.93%，该候选有释放激活工作空间的依据，同时维持 slots 224、Graph 1344 与纯 Decode 覆盖。GPU KV 容量及模型性能需重新实测。

实际 C720 原父配置、本地旁路估算有效 ISL ≥4096 的 477 个请求产生 411.75 万实际未命中 tokens，Graph 模式候选对应 401 个请求及 371.43 万 tokens，均占本地实际未命中计算量的一半以上。新增 `conditional_route_audit.py --estimated-isl`，对已通过 route/AgentX 原始证据复核的本地请求按 router net-new-token 分组，分别统计实际未命中 token、TTFT、TPOT。对 C600、两个 C720 的实际存档重新生成上述分组，复算一致。此工具提供可复用的 P busy 调整证据，避免把 router 预测的 net-new token 当作实际计算量。

### D token budget 同时影响激活空间与分组 KV 准入

D budget 8192 保持 FULL_AND_PIECEWISE 后，Graph pool 实际 15.06 GiB（父配置 15.07 GiB），profile KV 显存每卡 66.61 GiB（父配置 62.82 GiB，增加 6.03%）。模型日志的 group-aware KV token capacity 从 30,830,553 增至 39,219,051，增加 27.21%。固定镜像 `config/vllm.py` 的 `max_in_flight_tokens` 等于实际最大并发 batch 数乘以 `max_num_batched_tokens`；`v1/kv_cache_interface.py` 的 sliding/chunked-local spec 把在途 tokens 计入每请求最大 admission blocks；`v1/core/kv_cache_utils.py:get_max_concurrency_for_kv_cache_config` 根据各 group 最大需求及共享 block 数换算 token capacity。因此 budget 调整改变了实际激活空间及每请求计算中的 KV 保留需求，日志 token capacity 增幅不能直接理解为物理 KV 字节增幅。需复核实际块使用、抢占和运行表现。

C720 真实结果 TTFT 9.54 s、TPOT 24.90 ms、TPGS 222,968.34、缓存命中 95.43%，对 D 16K 的同并发 TTFT 改善 3.44%、TPGS 增长 2.09%。两 D 分配等待分支由 601/614 降至 306/245，KV 峰值约 97%，实际抢占从 4/1 次降至 0/1 次，故 SLO 数值达到、固定门禁仍未通过。mixed 执行均值 49.52/48.99 ms，较父配置 47.93/48.23 ms 接近，保留了 mixed Graph 的性能。当前 D 8K 两实例实际 Graph query >4096 的占比仅 2.53%/2.26%，budget 4096 为下一个有证据的单变量候选。维持 slots 224、Graph 1344、P budget 16384、原条件参数及 Mooncake 池，先测已暴露抢占的 C720，核对实际容量、SLO、混合执行和零抢占，再进入自身边界搜索。

D 4K 实测 KV 显存 68.20 GiB/卡、group-aware capacity 44,602,111 tokens，Graph pool 实际 15.07 GiB。C720 TTFT 10.30 s、TPOT 24.91 ms、TPGS 218,366.56、缓存命中 95.37%，实际 KV 抢占 0/1 次，固定门禁仍未通过。实际分配等待分支继续下降至 196/166，但 D 物理 KV 峰值 99.60%/98.37%、Waiting 75.96/82.80，预算命中增加至 4.20%/5.84%，本地/远端 TTFT 2.42/12.06 s。进一步降低 D budget 在该负载已出现 SLO 性能代价，保留 D 8K 为较优的 token budget 方向。

后续在 D 8K 父配置上单独切换 Conditional policy 为 `isl_bounding`，保留 absolute effective ISL 4096、ratio 0.60、D busy 0.85。此策略仍允许满足 ISL 条件的本地 Prefill，排除由 P busy 信号单独放行的重 Prefill。根据 C720 的 P 实际排队低于 0.50 s、较重本地请求占实际未命中计算量一半以上的证据，验证重 Prefill 转回现有 P 后 D 空间与计算是否改善。新候选需验证真实旁路事件的 effective ISL 分布、远端路径的 NIXL/调度等待、P 压力和固定门禁及自身性能边界。

实际 `isl_bounding + D8K` C720 达到 SLO 与零抢占运行门禁，TTFT 9.37 s、TPOT 24.06 ms、TPGS 225,306.05、缓存命中 95.41%。较 `isl_or_load + D8K` 同并发 TPGS 增长 1.05%，实际抢占从 1 次降至零，两 D 分配等待分支 306/245→192/238。本地旁路比例 18.31%→16.14%，有效 ISL ≥4096 的本地请求由 449 降至零，本地/远端 TTFT 1.75/11.29→0.40/11.10 s。P 的实际队列提高到约 1.18/1.23 s，D Waiting 从 65.04/81.72 降至 61.46/70.04，mixed 执行均值 49.52/48.99→46.74/45.49 ms。上述证据支持将重 Prefill 交回 P 的决策，D 物理 KV 峰值仍高，需确认自身边界。C780 TTFT 13.50 s、TPOT 25.12 ms、TPGS 219,354.03，实际 D 抢占 2/2 次，D Waiting 93.64/102.24，KV 启动等待 61.88/68.24，零 NIXL 失败。当前 C720 同时通过、C780 超标且固定门禁失败，采用已测区间整数二分，不重复任何有效样本。

仅 frontend 条件路由变化时，使用同窗口已停止且 Worker 计算参数完全匹配的 D8K 运行目录作为 kernel cache seed，核对原 manifest 与 readiness SHA，并保留候选自己的冻结参数。实测新策略装载用时 9 分 46 秒，较早期相同 D8K Worker 约 18 分钟初始化减少约半数，实流、IPC 及跨角色 KV 回读通过。后续同类参数对照优先采用经过验证的父候选缓存刷新。

最优已验收 Conditional 2P2D 的最终整数边界为 C720（C721 TTFT 10.37 s、TPOT 25.17 ms 超标且实际抢占为零）。相邻整数点及 C723/C727/C735/C750/C780 的有效原始证据均离线复核，一轮有效样本直接保留。C720 使用 D slots 224、Graph 1344、D budget 8192、P budget 16384、`isl_bounding`、ISL 4096、ratio 0.60、D busy 0.85 及 Mooncake 90% 水位，TTFT 9.37 s、TPOT 24.06 ms、Total TPGS 225,306.05、八卡 1,802,448.43 tok/s、Output TPGS 1,785.72、缓存命中 95.41%，实际抢占、NIXL、Mooncake 失败为零。MFU 全机均值 7.92%，两个 P 9.20%/8.84%，两个 D 6.73%/6.91%。该点两目标仍低于四 TP2 C1096/259,413.57 和 Conditional 1P3D C932/262,803.42。当前低并发补测形态优先 Conditional 1P3D 与四 TP2，剩余 2P2D 容量及准入优化纳入后续自主探索。双 TP4 先采用 slots 224、Graph 1344 和 Mooncake 90% 水位，保留 Engram GPU、原 16K budget、DSpark、IPC 与 RDMA，基于修复 IPC 的历史 C477 对照从 C576 粗扫，再确认自身整数边界。

### 双 TP4 224 slots / Graph 1344 的确切边界

双 TP4 新配置启动后各实例实际 KV profile 79.27 GiB/卡、group-aware capacity 38,902,944 tokens，功能门禁通过。C576 TTFT 原始值低于 10.00 s，报告四舍五入为 10.00 s，TPOT 35.85 ms、TPGS 145,382.97、缓存命中 95.03%；C640 TTFT 13.48 s 超标，随后 C608/C592/C584/C580/C578/C577 各有效超标样本依次闭合边界。C577 TTFT 10.47 s、TPOT 36.93 ms、TPGS 142,383.57，实际抢占为零。所有正式样本均单轮并通过离线复核。C* C576，T* 145,382.97，八卡总吞吐 1,163,063.78 tok/s，Output TPGS 1,121.83。全机 MFU Mean 5.33%，两实例 5.07%/5.59%。C576 两实例 slots 阻塞约 30%/28%，GPU KV 峰值约 68%/82%，等待启动 KV 加载均为零，mixed 执行约 125 ms，纯 Decode 约 17 ms。后续优先研究槽位准入与长 Prefill 分块对自身边界的影响。

与四 TP2 C1096/T*259,413.57 比较，当前双 TP4 的 C* 低 47.45%、T* 低 43.96%，两目标均未满足优于四 TP2 的条件，因此本轮未触发 Conditional 1P1D。三个优选形态按自身相邻整数边界生成低并发网格：四 TP2 C1024/512/256/128，Conditional 1P3D C512/256/128，双 TP4 C512/256/128。按已验证的配置身份检索历史结果，以上网格均尚需正式补测；先最优配置、再 Baseline。

四 TP2 最优配置的首个降档 C1024 已完成单轮有效采样。通过与 C1096/C1097 历史正式样本的实际关键配置、数据集及 Seed 一致性核对，并复算历史 raw。C1024 平均 TTFT 6.31 s、TPOT 39.72 ms、Total TPGS 267,845.63、Output TPGS 2,012.96、缓存命中 95.26%，正式 19,529/19,529 请求成功，实际 KV 抢占、Mooncake 读写及 Master 分配失败为零。预热导出错误 9 个独立记录。C1024 用于低并发性能曲线；该配置的优化目标仍以 C1096 自身边界 T* 为准。其余三个最优低并发网格与 Baseline 待补测，后续参数充分性和整体性能收敛验收继续进行。

## 2026-12-24　降档网格的历史去重与路由控制

已复算最优四 TP2 C1024 原始请求并核对冻结配置、轨迹版本和种子。低并发降档命中既有样本时先做同配置复核。三个优化候选网格共 10 点，其中复用 1 点，新增 9 点。四 TP2、Conditional 1P3D、双 TP4 的 Baseline 达标锚点分别是 C904、C711、C477，需补 3、3、2 档。旧配置相邻超标样本与观测或事件传输环境存在差异，不能据此宣称当前诊断配置边界已闭合。

四 TP2 的 KV-aware C1024 到 C1096，Total TPGS 下降 3.15%，输出生成计数的稳态变化小于全量输入输出口径。已核验活跃 Prefill 差异和本地、外部 KV 读取构成变化。least-loaded 作为路由单变量验证，冻结每实例 224 slots、Graph 1344、16K budget、共享池 90.00% 和真实模型配置。两种路由对照需区分前端可用指标与实际 Worker 复用量，CPU 排程核验不等于真实模型 SLO 通过。

## 2026-12-25　同拓扑下的路由比较和 Prefill 权重

单机八卡，四 TP2、224 slots、Graph 1344、16K 调度预算、2 TiB Mooncake RDMA，90.00% 水位。AgentX 同一数据集，seed 42，每并发一个正式 900 秒窗口。先测三组最优再测三组基线，按各自已知达标档位向下取 2 的幂至 C128。17 个新测点全部通过，161,166 个正式请求成功，四 TP2 C1024 复算历史同配置记录后复用。分别保留冻结计划、计划前有效档、本轮新档和未测档。逐轮离线审计时，用排队前的记录计算计划内复用，避免将刚测完的档位误报为重测。

| 四 TP2 候选 | 达标 C* | 相邻超标 | 平均 TTFT（秒） | 平均 TPOT（毫秒） | C* 的 Total TPGS | 八卡总吞吐（tokens/s） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| KV-aware 默认 | 1096 | 1097 | 9.91 | 41.18 | 259,413.57 | 2,075,308.59 |
| least-loaded | 1096 | 1097 | 9.58 | 40.51 | 264,398.36 | 2,115,186.84 |
| KV-aware，prefill_load_scale 1.50 | 1097 | 1098 | 9.40 | 39.97 | 269,331.76 | 2,154,654.06 |

least-loaded 从 C1096 开始，依次测 C1152、C1124、C1110、C1103、C1099、C1097。并发上限持平，达标边界吞吐比默认提高 1.92%。现有四个实例在 C1096 的执行槽位阻塞比例仍约为三成，两种路由同时存在，单看阻塞比例无法预测路由收益。需分别复算单实例活跃输入量、缓存复用、KV 等待和调度的变化。

保留 KV-aware 并将前端的 --router-prefill-load-scale 调到 1.50，归一化运行目录及任务标识后所有 Worker 参数相同。在默认 KV-aware 首个超标点 C1097 先做单变量筛选。通过后独立测试 C1104、C1100、C1098，三档均因 TTFT 超标。候选相对 least-loaded 达标并发增加 0.09%，对应吞吐增加 1.87%。调权的单变量对照对象是默认 KV-aware。单轮边界用于本次筛选，单轮取样未量化重复测量的波动。饱和边界也不代表低并发吞吐峰值。

复核时从同一档原始窗口读取 total_tpgs，该字段已经按 GPU 数归一化。八卡吞吐乘 8，不能再次除以 8。未满足相邻档验收时仅列已测下界。对第二份独立计算程序，用精确已知的 C1096 每卡及八卡绝对值校验单位，百分比一致仍可能掩盖单位偏差。

## 2026-12-25 · 公开单机八卡 DEP8 配置的候选依据（待本地复现）

已从 InferenceX 官方最新快照及历史接口核对公开 DeepSeek-V4.1-Flash 单节点 B300 八卡曲线。2026-11-10 发布的旧 checkpoint 聚合 DEP8/EP8 配置 C1280，平均 TTFT 4.52966 s，平均 TPOT 21.47 ms，Total TPGS 625,966.02，Output TPGS 4,690.82，测量窗口约 3,630 秒，来源 [官方 GitHub Actions run 42108214901 attempt 2](https://github.com/SemiAnalysisAI/InferenceX/actions/runs/42108214901/attempts/2) 及 [官方 API](https://inferencex.semianalysis.com/api/v1/benchmarks?model=DeepSeek-V4.1-Flash&date=2026-12-25)。API 的 TP8/EP8/DPA 展示对应真实 [历史 recipe](https://github.com/SemiAnalysisAI/InferenceX/blob/87a237ac8e6b1d2b9e56a7d69597144fdb7618d5/inferencex-e2e/benchmarks/single_node/srt-slurm-recipes/dsv41flash/vllm/b300-fp4-mtp/agentic.yaml) 的 TP1+DP8+EP 并行、`FLASHMLA_MEGA_ATTN_DSV41`、`deep_gemm_mega_moe`、`deep_select`、V2 runner、`prefill-schedule-interval=96`、64K budget、8K long-prefill threshold、Engram 跨 DP 及 NUMA 绑定。样本早于 1214，公开窗口与合成接受长度策略和本任务存在差异，C1280 只是公开实测达标下界。12 月 14 日后的公开 B300 AgentX 记录全部为多节点；公开 [PR #5648](https://github.com/SemiAnalysisAI/InferenceX/pull/5648) 是 exact-1214 的 B300 DSpark 接受长度采集提案，抓取时没有 GPU 测量。

将该配置作为高优先级复现候选，固定本任务 1214 权重、900 秒正式 AgentX、真实接受长度及 KV 正确性，核对现行镜像和各层参数支持。若复现接近公开结果且优于本机当前最优，则闭合自身相邻 SLO 边界并重新比较、Profiling、推导可达上限和继续 RSI；若差异显著则按实际形状、GPU/通信、缓存/调度、模型版本及负载差异查因。该公开源资料与本地复现实验分别记账。

### DEP8 外部 rank 的单节点通信拓扑和启动诊断

单机 8 卡的公开 DEP8 配方采用 TP1、DP8、EP8。在将其适配到 Dynamo 外部 DP rank 时，必须先验证通信拓扑，再比较模型吞吐。单一进程容器的内部 DP 与多个独立容器的外部 DP 在 NCCL 主机识别、共享内存和 GPU 设备可访问性方面存在差异。

已验证的 PyNccl 启动微基准使用相同 vLLM 镜像和 NCCL 2.31.2，八个 rank 每个提交一个 1 元素 all-reduce，并逐 rank 校验最终求和为 36。仅在已独占的 8 张实验卡执行。四组通信条件的观察结果如下。

| 条件 | 实际传输或异常 | 验收 |
|---|---|---|
| 独立 IPC、每容器只挂载一张物理 GPU | NCCL 识别 8 个节点，采用 NET/Socket | 8/8 求和正确 |
| 共享 IPC、统一物理主机 NCCL_HOSTID、每容器仍只挂载一张物理 GPU | P2P/CUMEM 选择成功，导入 peer shareable buffer 时 CUDA 101 invalid device ordinal | 未通过 |
| 共享 IPC、统一 NCCL_HOSTID、挂载全部八张物理 GPU，CUDA_VISIBLE_DEVICES 仅本 rank | P2P/CUMEM | 8/8 求和正确 |
| 同一条件下全部 CUDA 设备可见，由各 rank 明确指定其 GPU | P2P/CUMEM | 8/8 求和正确 |

实施外部 rank 配方时，仅在确认同一物理 NVLink 节点上的 rank 之间统一 NCCL_HOSTID 和 IPC；同时区分 NVIDIA 容器设备挂载与 CUDA 逻辑枚举。允许 CUDA IPC/CUMEM 导入 peer GPU 设备，但通过 CUDA_VISIBLE_DEVICES 限制每个 rank 的执行 GPU。冻结每个 rank 的物理 GPU 计划，并在模型实际加载后按 GPU UUID、容器进程 PID 核验显存主要分配所在设备。

曾观察到完整模型启动停在 CUDA stream synchronize、各 GPU 仅初始少量显存而持续忙碌；当时权重加载尚未开始。应取得实际两端 rank 栈、初始化与通信日志，再使用轻量微基准缩小问题范围。NET/Socket 的一元素通信通过不能证明生产负载下通信充分；最终仍需真实模型初始化、共享 KV 回读、正确的 API 行为及同口径 AgentX。启动失败与轻量微基准均不构成正式 AgentX 吞吐样本。

NCCL 主机与 P2P 行为的可复核来源为 NCCL v2.31.2-1 `src/misc/utils.cc`、`src/transport/shm.cc`、`src/transport/p2p.cc`，以及 NVIDIA Container Toolkit GPU 枚举文档。通过源码定位、受控微基准和完整模型验收的链路形成复现经验。

完整模型在通信修正后已到达 Engram 跨 DP 分片的 GPU 对称内存分配，并报不同 rank 的逻辑设备 ordinal 重叠。PyTorch CUDA Symmetric Memory 通过 hostname 与逻辑 device index 判定重复。各 rank 即使绑定不同物理 GPU，如果分别只看见本卡，则逻辑 ordinal 都为 0。下一候选统一 GPU 逻辑编号空间，候选专属 vLLM device 映射将外部 TP1 rank 指向对应唯一逻辑 GPU，限制适用范围并验证原路径与负例。完整模型及对称分配验收仍在推进，暂无有效 C1280 正式样本。

实际 PyTorch 对称内存复现进一步确认，独立容器的 PID 和文件系统分别生成同名 /tmp/symm_mem-1，跨 rank 句柄交换挂起。统一逻辑 GPU 编号、共享 PID 命名空间和同一个候选专属临时目录后，八个 rank 均完成实际 symmetric_memory.empty、rendezvous 及跨 rank GPU buffer 内容读取。候选 source patch 的八 rank 映射、原行为保留和错配负例均通过 CPU 检查。版本化的实验补丁和验收状态见本模型诊断目录的 external-dp-device-mapping。当前完整模型与正式 C1280 验收仍在推进。

包含唯一 rank 设备映射、共享 PID 及候选专属临时目录的完整 8 rank 模型已跨过 NCCL、Engram 分配并实际装载权重，后续编译及服务功能验收推进中。负载验证之前保留修复状态，不将该启动里程碑写成 AgentX 达标。

### DEP8 草稿专家权重过滤与非零 rank KV 事件

实际 1214 checkpoint 索引中，三个 DSpark MTP 层各128个专家，主模型384个专家。vLLM 0.33.0 的默认 loader EP prefilter 使用主模型计数；DSparkV41DraftModel 复用配置但实际草稿专家映射为128。用实际源函数和 checkpoint 索引复算，EP8 下原过滤只有 rank0 的16个草稿本地专家正确，其余7 rank 各16个均被排除。修正仅对 DSparkV41DraftModel 读取 dspark_n_routed_experts，原主模型仍每 rank 48专家，修正草稿每 rank 16专家。CPU验证8个 rank 及主模型保持原分区。修正后的真实模型加载日志显示48/384与16/128两条预过滤记录。标准真实 DSpark 的接受数据和正式 C1280 后续验证；旧权重错误候选不计入有效 AgentX。公共相关问题与验证可参见 vLLM #70841、#72728，InferenceX #5091。

完成模型、KV 和 CUDA Graph 捕获后，原生 vLLM ZmqEventPublisher.offset_endpoint_port 在非零 DP rank 拒绝 ipc:// 地址，导致 rank1–7 无法启动事件发布器并使 rank0 等待 DP Coordinator。候选独立补丁对 IPC 增加 rank suffix，保留 rank0 与 TCP/inproc 原映射。CPU覆盖八个 rank，独立 ZMQ PUB/SUB IPC 实际传输 8/8 通过。Dynamo legacy 订阅调用同一个 helper，完整功能门禁要求每个 rank 独立定向 block-bearing 请求产生实际 stored 事件、source mismatch 为0、跨 rank Mooncake 真实 KV 回读及 API 推理。未完成这些门禁不得将单 rank 就绪当成 DEP8 完整就绪。

### 2026-12-25 · DEP8 C1280 正式复现与瓶颈线索

前述 NCCL/P2P、Engram、DSpark 草稿专家过滤和 IPC 地址修复后，八个 rank 实际完成部署与真实 GPU 绑定，八个定向请求分别产生独立 stored 事件，source mismatch 为 0；一个 worker 写入 94,985 token，另一个 worker 的 99,983 token 请求真实复用外部 94,976 token，2 TiB Mooncake 池实际 RDMA 计数增长，无查找或写入失败。原生 API 12 项门禁通过。CPU 全八 rank 权重分片单测通过，启动过滤日志由 rank0 统一打印；正式回放八个 rank 的真实 DSpark 计数均增长。

固定 1214、8 B300、AgentX 1.0.14、393 根、Seed 42、900 秒的 C1280 首轮 27,498/27,498 正式请求成功，Evaluator 对原始回放与诊断证据离线复算一致。平均 TTFT 9.81 秒、TPOT 30.25 毫秒，每卡 Total TPGS 392,681.56、Output TPGS 3,104.53、缓存命中 95.49%。相较历史已闭合四 TP2 C1097 的 269,331.76 TPGS，当前已测达标并发下界提高 16.68%，吞吐提高 45.80%。仍需相邻超标点才能报告 DEP8 自身 C*。公开旧 checkpoint 单机 B300 C1280 的 TPGS 为 625,966.02，使用不同回放窗口、内部 DP8、vLLM-router、合成接受长度 3.51。实际本地 RPS 29.25 对公开 37.85，平均 token/request 为公开 81.16%，两者解释 TPGS 的 62.73%；本地实际草稿验证含目标 token 的平均长度 3.27。

正式完整指标显示八个 rank 平均 Running 77.62–102.15、平均 Waiting 21.58–27.69、GPU 活跃 KV 峰值 23.08–27.00%，除一个同步采样外均在 192 slots 以下，实际 scheduler 仅 B rank 记录 483 次 active slots 等待（3.05% 调度步）。每 rank cadence defer 事件数/总调度步数为 94.20–97.35%，平均余 token budget 63,945.22–64,289.38。mixed 步耗时合计 267.11–331.12 秒，纯 Decode 合计 356.36–433.88 秒；Graph NONE 647–652 次，局部 unpadded 小于等于 8190 的 NONE 197–363 次。优先验证跨 DP 对齐、大 Prefill burst、真实 kernel/资源瓶颈及 Graph 回退原因，slots 当前有实测余量。八卡逻辑 FP8-reference observed MFU 均值 13.32%，GPU activity 98.34%，显存 activity 29.44%。后两项为活动统计，硬件实际 HBM bytes、算术计数与 Roofline 仍需独立校准和诊断采集。

本地 GPU 前缀命中率为 81.56%，外部残余查询命中率为 76.02%。Dynamo 路由原始最佳可选 prefix 与实际选中 prefix token 的累计比为 85.95%。固定源码 05d33cc7 中 `non_max_overlap_selections_total` observer 仅安装在 PD 的 Prefill worker 类型，Aggregated DP8 的零值不能用作最大重叠选择证据。路由估计前缀与 worker 实际 cache reuse 分别记录。公开固定配方使用 vLLM-router 0.1.14 的 consistent hash，现有 AgentX `X-Correlation-ID` 在同 session 内稳定且进入哈希键；Dynamo 原生 affinity 需要明确 session header。尽量保留原有工作负载，通过原生路由能力或明确 opt-in 的服务端映射独立对照。实际收益取决于本地缓存局部性、rank 负载及跨 DP 同步，须正式验证。

检查冻结的 Frontend 版本发现历史 staging 复用旧 Thinking core，未继承后续已验收的 DSML 及工具结果控制字符修复。历史性能比较保留原配置身份和原始证据，完整上线功能状态待验证。新的生产等价 core 以独立配置冻结镜像、SHA 和既有验收证据，真实运行再次通过控制字符、Thinking、工具调用、API、共享 KV 及实际路由门禁后再进行正式对照。后续实验初始化直接核对该模型最近生产发布清单，避免从旧窗口复制过时的 core。

### 2026-12-25 · 生产等价 Frontend 与跨 DP 执行步复算

独立生产等价 Frontend 候选使用完整已验收的控制字符修复 core，冻结其他实际配方。原生 API 12 项、工具结果 NUL/控制字符 11 项、Thinking SSE 10 项、实际缓存映射 8 项均通过，八 rank 真实 GPU、共享池和 IPC 门禁通过，原版本的确定性 DSML 11,064/11,064 已验收。同并发新配置 C1280 的 28,643/28,643 正式请求成功，TTFT 9.45 秒、TPOT 27.06 毫秒、Total TPGS 412,908.32、Output TPGS 3,253.35，使用口径缓存命中 95.52%。相对旧 core C1280 实测吞吐提高 5.15%，真实 RPS 提高 4.16%、实际 token/请求提高 0.95%。两个配置各一轮有效正式样本，仍有闭环回放时序与实际请求组成差异，不能从该同比单独推断 core 改善了哪一执行阶段。

使用冻结的 per-rank 迭代 ID 及实际结束日志时间对齐。旧 C1280 15,849 个共同步均通过时间对齐，global mixed 815 步各 rank 最大 elapsed 均值 647.69 ms、求和 527.86 秒；全局纯 Decode 15,034 步均值 19.47 ms、求和 292.66 秒。局部仅 Decode 但其他 rank 含 Prefill 的步，平均耗时 301.96–636.26 ms，全部 rank 纯 Decode 时本地均值 15.68–16.93 ms；B rank 局部 query ≤192 分档，分别约 526.83/13.91 ms。最新生产等价 C1280 独立样本 16,360 个对齐步，global mixed 576 步均值 882.88 ms、求和 508.54 秒，纯 Decode 15,784 步均值 19.16 ms、求和 302.40 秒。跨 DP mixed 干扰在两次真实样本均出现，但各 rank 单独 Prefill 的执行形状和 skew 显著变化。旧 B 是较多小混合步的来源，新样本该现象减少，slot 假锁存、跨 rank release、cadence 和预算候选应依据最新实际分支与对齐证据排序。上述各步最大耗时是实际引擎迭代参考量，需结合 GPU 时间线确认关键路径与重叠。

共享池事件确切证据包括真实 IPC 中 GPU group 8 的 medium=GPU，以及 Mooncake 写入 group 0 的 medium=cpu（小写）。固定 Dynamo v1.7.1 ZMQ preprocess 只接受已定义介质，未知介质直接过滤。旧 C1280 的同一 885.43 秒正式计数区间，8 rank `dynamo_component_kv_publisher_zmq_filtered_events_total{event_type="stored",reason="unknown_medium"}` 增量合计 1,156,808，与 Mooncake 实际 save_put keys 总数精确一致，失败 key 为 0；共享池真实 readback 已通过。普通 per-worker 事件索引没有应用这些 CPU stored 事件。共享池 metadata 要考虑全局 owner、Master 对象事件及驱逐，不能只改变 medium 大小写，实际路由 shared cache 感知与性能需独立验证。

基于公开 consistent hash 的 session 局部性机制，完成候选独立 native opt-in patch，原始源码及完整继承补丁核对，实际锁定 Rust 编译及 1,202 项原生协议测试、7 项 Header 和既有 2,226 项 DSML scanner 通过。镜像实际 import 通过。隔离 CPU HTTP fixture 使用相同新 core 与锁定镜像，DSML 11,064/11,064、工具结果控制字符 11/11、Thinking 9/9 通过。显式约定 `X-Correlation-ID` native affinity alias、hard TTL 3600，原生 Header 优先级保持不变。8 rank 模型、GPU、worker 参数、DSpark、Mooncake、原调度配方保持一致。在同一完整功能版本基础上对照真实 session rank 绑定、GPU-local/外部 KV 命中、路由、SLO 及吞吐，依据实际性能决定是否晋级。


### 2026-12-25 · 原生 Session affinity 实测与原始公开复现

完整 native opt-in 候选的真实八 rank 门禁通过。两组不同 correlation ID 各三次实际模型请求分别承接同一 rank；显式原生 session ID 与变化的 correlation ID 同时存在时也连续三次绑定同一 rank。承接身份由串行请求前后真实 Worker 完成请求计数增量确认。生产等价 core 和 hard affinity C1280 配方保持相同模型、GPU、缓存池、真实 DSpark 和 worker 参数。

单轮正式 hard affinity C1280 共 23,077 个成功请求，Evaluator 原始回放、协议与指标复算通过。TTFT 8.31 秒、TPOT 45.71 毫秒、Total TPGS 315,132.76，较生产等价 KV-aware 的 412,908.32 下降 23.68%。GPU 本地 prefix 命中率从 82.08% 增至 94.69%，路由实际/最佳候选 prefix 比从 86.45% 增至 99.48%，外部残余查询命中率从 75.66% 降至 9.56%，实际 usage 总命中率从 95.52% 降至 95.23%。八 rank 请求数变异系数从 2.15% 增至 14.53%，平均 Waiting 变异系数从 4.37% 增至 50.78%。global mixed 对齐步数由 576 增至 2,773，跨 rank 最大 elapsed 求和从 508.54 秒增至 675.67 秒。局部性策略提高本地缓存命中，但负载偏斜、mixed 执行增多及 TPOT 上升同时出现。当前 hard affinity 未晋级。两点各一轮，hard affinity 正式窗口后半段同时进行低 CPU/I/O 优先级、受限速的原模型资产下载，存在资源共用及闭环请求组成差异，保留该条件和原始证据。 按原模型下载开始时间切分，两次同长的前窗没有资产下载，global mixed 296→696 步、最大 elapsed 求和 233.78→274.61 秒，说明前窗也已发生跨 DP mixed 干扰变化。hard affinity B rank 的 active-slot 等待步 3,196/11,853（26.96%），对照为 0/16,267；具体 prefill-capacity latch 状态仍须直接观测。后窗不能仅从同期现象确定下载的独立影响。

实际 SM103 MegaAttention 即使 CLI 为 `--kv-cache-dtype fp8`，也将泛化 dtype 解析为后端首选 `nvfp4_ds_mla` 并写回 CacheConfig。rank0 启动日志直接证实，其他 rank 同版本同配置且均分配 112 GiB、报告 24,270,464 GPU KV token。SWA 记录为 MXFP8、压缩 KV 为 NVFP4、indexer 独立使用 MXFP4。实际 dtype、记录格式及每 rank KV token 容量应按源码和运行日志冻结，避免以泛化 CLI 名称作为量化对照。

为避免多项差异同时存在而无法解释公开性能差距，后续先完整复现历史 InferenceX C1280 原本口径。原运行 42108214901 attempt 2、InferenceX commit `87a237ac8e6b1d2b9e56a7d69597144fdb7618d5`，原 vLLM cu134 镜像 index digest `sha256:76a533475156ffdb3656ccc389d0c71f5cec16897c0f490ac43e4f379c4b4f0d`。原模型为公开未加版本后缀的 DeepSeek-V4.1-Flash，已核实运行日之前最新 HF revision `314113f8a7dadb388215396ba5fbee2c610a04d6`；其 48 个权重分片与初版权重一致，ModelScope 对应 LFS SHA-256 及大小全部核对一致。原运行实际 staged snapshot 未提供完整本地 hash，明确保留此来源限制。原仓库、部署依赖源码、vLLM-router 0.1.14 与 AgentX 1.0.13 已独立锁定并核验。原始 matrix 以 no-eval 生成的 C1280 fingerprint 与公开记录 b5c5b1414596518638e1e6a9e357ff527a011193b01eb9cc6e4f2221e60fe63f 完全一致。原始镜像固定 digest 已实际拉取，R580.196.07 宿主驱动下默认 NVIDIA runtime 的 8 张 SM103 GPU BF16 GEMM 探针全部通过，无需调整驱动；镜像实际 vLLM 为 0.33.0rc1.dev806+ga2bcb5657.d20261105.cu134。原始模型下载及独立旧版客户端 bootstrap 正在推进，原数据集完整 trace blob SHA-256 与固定 revision 已实机复核。原始复现必须执行实际原脚本或等价的单机调度适配，并保留所有适配差异。

后续从 InferenceX 447890 的公开 reproduce artifact、完整 `recipe.lock.yaml` 和实际运行日志找到了精确身份。原 checkpoint 为 `dba1be0a40aa45a94ad051997016db3960a90277`。逐文件核对 48 个权重分片、52 个 LFS 哈希、模型 config、模型索引和 tokenizer 文件均与 314113f8 一致，另有五个小文件变化以及两个新增文件。按精确 revision 独立构建 88 文件快照，对相同文件使用原已校验文件的 hardlink，对不同文件验证原 Git blob 和 SHA-256。原公开实际 Python 为 3.11.18，实际安装包 129 项与基于原运行日期重建的 wheelhouse 逐版本完全相同。原 router 使用 `http://10.0.8.240:6100`，原 client 使用模型 registry 名称及原相同地址，Slurm 分配 192 逻辑 CPU。原始源码生成器的 worker CLI 56 项与公开实际 CLI 完全匹配；router argv、client argv 和实际 recipe env 同样逐项验证。原 0.1.14 router 使用 worker URL 构造 consistent-hash ring，因此回环地址变更可能改变 rank 分配。精确快照、Python 3.11.18、registry tokenizer、129 项依赖、393 根轨迹以及任务私有网络 IP、均衡 192 CPU 的真实预检已通过。本机宿主驱动和 CPU 型号、Docker/Slurm 调度模式与原平台不同，继续披露。

原始 AgentX 1.0.13 的 HF raw cache 离线下载成功仍不足以保证 `datasets.load_dataset` 可用。实际构建原锁定 Arrow cache 后，确认固定 trace SHA 与 393 根轨迹，同一 raw/Arrow 数据逐字段递归核对，浮点差仅解析舍入（最大绝对差 5.82e-11 秒），其余字段一致。正式复现使用独立数据缓存及原脚本。原 AgentX 1.0.14 后续迁移已用同一个 3.11.18 运行环境做 CPU 门禁，实际 129 项依赖仅 agentx-harness 由 1.0.13 改至 1.0.14；之后仍须正式单变量回放验证。

公开历史镜像自身的 DSpark expert weight filter 存在额外的正确性风险。根据实际旧镜像 loader、filter、原模型索引和默认 linear expert placement 离线复算，target 384 专家与 draft 128 专家使用同一 target 本地专家索引时，rank0 草稿 144/144 heavy tensors 均保留，rank1–7 各 0/144；当前公开 synthetic acceptance 3.51 可能掩盖此缺陷。原始公开 synthetic 先按原配置复现，之后在进入真实 DSpark 的迁移前单独应用并验证旧镜像专属最小修复，以及逐 rank 的真实 draft 权重与接受率；不能仅按 synthetic 结果评价真实草稿模型质量。

第一轮近原版 C1280 已使用原 3600 秒正式发送、原 AgentX 1.0.13 与原 native ITL 实测结束，原始聚合及独立原始请求复算 19/19 项匹配。成功 139,722 个、错误 0 个、原 grace 截止取消 78 个，在全部成功记录的 3,629.96 秒实际窗口内，TTFT 4.38 秒、TPOT 20.77 毫秒、Total TPGS 638,231.98、Output TPGS 4,785.25、原 server GPU prefix hit 95.95%。相对公开原值 Total TPGS 提升 1.96%，Output TPGS 提升 2.01%。本轮使用 314113f8、Python 3.11.16、回环 worker URL、256 逻辑 CPU，后续找到的精确锁不同，分别保留两种身份。本结果采用公开历史 synthetic 接受率和旧 checkpoint，单点未建立本地正式合同 C*。

同一近原版 3600 秒回放的首 900 秒、第二个 900 秒、第三个 900 秒和第四个 900 秒 completion 分段 Total TPGS 分别 533,788.25、678,671.88、649,571.83、695,082.48。按统一 start cohort 与 40 秒 grace，首 900/全 3600 秒 Total TPGS 比 82.22%，平均输入 token 109,840.62/131,655.00。闭环轨迹随时间成熟导致每请求 token 数增长，需真实单变量切换正式窗口，不能用连续回放的前缀统计替代独立 900 秒测试，也不能把该时长效应归因于服务框架。

原 SRT collector 的原始 1 秒八卡 DCGM 数据完整，实际 standalone 外层编排初次遗漏了正式聚合之后原 InferenceX 的 native power adapter。保留原聚合和 SHA-256 后，基于原始 power manifest 与 samples，使用同一个原 commit 的 `infx.results.agentic.power_adapter` 在聚合副本执行正式 join。原版 power validator 及独立物理积分 11/11 字段一致，平均 862.65 W/GPU，整机正式窗口能量 25.12 MJ。独立复算依赖完整真实采样，无需重新发压。后续单机 Docker 适配须在客户端退出、原窗口写入及 collector finalization 后显式执行原 outer power adapter，再验证聚合 SHA 和独立字段。

精确锁定第一尝试在任何正式发压前失败。原 vLLM 的 GPU→NUMA 自动探测在已有受限 CPU affinity 时提前退出，`--numa-bind` 继续调用 worker 启动，因没有 NUMA 节点列表而引发 RuntimeError。实际硬件拓扑 GPU 0–3 位于 NUMA 0，GPU 4–7 位于 NUMA 1。192 核限制下每节点 96 逻辑核，使用原实现支持的显式 `--numa-bind-nodes 0 0 0 0 1 1 1 1`，对应实际硬件拓扑。CPU-only 容器中使用相同 cpuset 与 numactl 证实两节点实际 affinity，保留无正式样本的首次失败，独立重新部署验证八 rank GPU UUID、CPU affinity 和内存节点。原 recipe 参数及 benchmark 配置保持，额外 NUMA 节点列表作为实际硬件适配记录。

近原版原始 server metrics export 的实际 series 归因发现，6100 worker metrics 与 8000 router metrics 镜像了同一物理 engine。prompt/generation、request success、KV 查询命中、draft proposal、draft tokens 和 accepted tokens 的全部同 labels 对完全一致。prompt_by_source 的 24 对也全部一致，accepted_by_pos 的 40 对有 4 对存在小差异而两个 endpoint 合计一致。因此原官方口径保留供复现，物理绝对计数与逐 rank 分析显式选择 6100 worker endpoint。近原版实际物理域 prompt 18,412,626,221、generation 139,769,675、结束请求 139,800、draft proposal 39,833,012、draft tokens 199,165,060、accepted 99,977,088，原镜像聚合不能直接作为全机物理总量。正式吞吐仍基于 139,722 条成功请求及其记录的真实 token 和时间窗口。

原始历史 vLLM a2bcb Rust frontend 的公开源码中 `/v1/messages` 与 `/v1/messages/count_tokens` 为 not_supported，`/v1/completions`、Chat Completions 和 Responses 存在。v0.36.0 的原生 Rust 路由已通过 #64998 等更迭实现 Messages 和 count_tokens。真实 v0.36 源码的 CPU parser 全部 746 项上游测试、server 941 项、Messages 27 项与 V4.1 renderer/multimodal 25 项专项均通过。使用实际 1214 tokenizer 对 11 组本地历史 DSML 向量做 1,185 次字符切分及 311 次真实 token 切分。正常调用 187/187 正确，in-data 嵌套 XML 字面参数 229/229 精确保留，ASCII 107/107 原始标记可见，无 invoke 95/95 parser error 且无 tool events，XML invoke、XML close 及 length cutoff 分别 142/142、153/153、126/126 parser error 且发生过 tool events。quoted/literal 保持原文。该 CPU 结果反映实际模型 tokenizer 下的协议行为，仍须真实 HTTP 复核。原 0.1.14 和新版 0.1.18.1 router 的独立 CPU stub 均能转发 Messages 普通与 SSE，然而透明 Messages fallback 路径未透传原始 request/session/correlation 标识及 Anthropic version/beta 等 header。两版 typed Chat 实测透传了这些 header。最终选择原生方案前须完成真实生产 HTTP/SSE、Thinking、历史 DSML、控制字符与多模态等合同验收，并按实测必要性选择版本升级或兼容层改造。

模型权重从历史 dba 切换为 1214 的预检确认实际两份 tokenizer.json、tokenizer_config.json 和 config.json 字节完全相同。公开 #77408、#74618、#70767 报告 1214 的 BOS 敏感短 prompt logits 问题，尚不能据此认定目标 B300 的实际结果。把原公开 token ID 输入、BOS 去除/替换、长度对照、原 Day0 普通短/长文本、真实逐 DP rank 计数纳入独立模型切换功能门禁。旧 native Rust Completions 实际支持平铺 token ID、logprobs/selected token IDs 与 X-data-parallel-rank。正常完成探针后，仅在隔离候选自身通过开发模式 reset_prefix_cache 广播清理本地 prefix cache，确认所有 rank success 与无在途请求。正式 AgentX 从与父点对齐的初态开始。公开 #77409 ROCm 方向的专家路由 guard 尚属研究候选，不能直接应用至 NVIDIA 且不应默认为模型变更。

公开原 C1280 与本机近原版的实际 aiperf.log 用相同 event-loop monitor 250 ms interval、25 ms threshold 独立划定正式 3600 秒发送窗口。公开 62 个 warning（worker 60、timing manager 2），p50 42.51 ms、p95 139.90 ms。近原版 75 个（worker 73、timing manager 2），p50 46.52 ms、p95 142.32 ms。不同进程的 warning 延迟存在重叠。这些数值用于判定客户端调度现象，正式性能和错误仍依据逐请求记录与对应 SLO。

原历史 native 源码的 profiler-enabled Rust frontend 会注册 POST /start_profile 与 /stop_profile，并对所有连接的内部 DP engine 广播 utility 调用。独立诊断可短窗启用 Torch CPU/CUDA trace、真实模型形状观察、逐 GPU kernel 活跃区间及原子类目。必须把实际 trace 与硬件 CUPTI/NCU 计数窗口隔离或验证同范围，选择目标候选真实瓶颈和 shape 做算子级实测，保留各 rank 原始 evidence。逐 GPU 计算活动/空闲区间并集、类别独占时间与重叠时间，保留原 kernel 名、launch shape 和可唯一关联的 CPU launch latency。ragged shape 的脱敏 CPU 观察与真实 GPU counter 应独立采样并控制观测开销，区分 sparse indexer TopK 与 MoE router TopK。以上 API/源码读取与 CPU 测试均不作为目标模型真实 GPU 性能、功能或 Roofline 验收。

迁移以原始 C1280 的原模型、原内部 DEP8、原 vLLM-router、原 synthetic acceptance 3.51、原 AgentX 1.0.13 的 3600 秒正式窗口为基准，按完成的原始复现及实际差异逐项调整 checkpoint、真实推测解码、正式负载协议和生产等价共享缓存/服务。研究点与本地正式 SLO 边界单列，不直接将历史原始 synthetic 结果当作 1214 最优。

精确历史 C1280 复现已验收。原实际 checkpoint dba1be0a40aa45a94ad051997016db3960a90277、Python 3.11.18、129 个包版本、原公开 URL 与 192 逻辑核、原 3600 秒发送及合成 DSpark 3.51 配方均冻结。第二次启动实证八个 worker 对应 GPU0–3/node0、GPU4–7/node1，实际 CPU affinity 每节点 96 逻辑核，并通过进程 NUMA 内存映射验证本地内存绑定。宿主 CPU/driver/NIC 和 Slurm 到 Docker 的适配明确保留。原请求公式得 636,373.47 Total TPGS/GPU、4,767.77 Output TPGS/GPU、TTFT 4.39 s、TPOT 20.89 ms；相对公开 625,966.02 提高 1.66%，相对有效近原版变化 −0.29%。正式成功 139,384，正式错误 0，原 grace 截止取消 99；预热记录 14,174 中有 33 InvalidInferenceResultError，单独记录。原始聚合的 19/19 字段独立复算一致，原始 recipe fingerprint 一致，原功耗窗口 8 卡覆盖及 11/11 字段复算一致，平均 865.70 W/GPU，实际整机能量 25.21 MJ。物理 worker endpoint 6100 验证全部 8 rank，prefix 命中率 95.92%，外部 KV 0，实际每验证步含目标 token 3.509983。正式 event-loop warning 86（worker 84、timing manager 2），p50 41.53 ms，p95 154.00 ms。独立锁定点与原公开结果达到复现要求，后续从其父点依次迁移 AgentX 1.0.14、900 秒、草稿过滤正确性、真实 block、真实 standard、1214 checkpoint 与生产服务功能，保留缓存初态与实际运行身份。连续发送首 900 秒 cohort 522,456.27 TPGS，3600 秒 cohort 634,574.26 TPGS，其平均输入约 109,794 与 131,581；时长造成的 trace maturity 具有实际量级，需独立 900 秒实验确认。

原生 vLLM v0.36 兼容 DSML 候选已在精确官方源码上实际实现并用真实 1214 tokenizer 验证。CPU 全 parser 747/747、server 941/941，通过真实原生 renderer 和 reasoning parser 的 HTTP wire 88/88 条（11 个历史向量 × Thinking on/off × Chat/Messages × stream/nonstream，每生成 token 单独送入模拟 engine 输出）。异常标记无原始内容泄漏或不完整 tool call 输出，quoted/literal 与 valid nested 参数语义保留。仍须部署独立实际 GPU 候选完成全量历史异常 corpus、控制字符、生产 HTTP、真实模型和共享 KV 门禁。

原生历史迁移 O1 的第一次尝试在预热阶段 DP6 worker 抛出缺失 CUDA CUBIN，随后 1,278 条预热记录中 1,277 条错误，正式无样本。实际 DeepGEMM ae4fd25d036a86042ac4bbfc01e2e0fa5fb362b6 的 DeepJIT submodule 3732a3b9a0a2e5126396908a362ba5abdf043b2f 源码 cache/disk.hpp 先在 root/tmp 下生成完整产物、写 .committed 再把整个目录 rename 至 root/cache；任意 rename 错误被当作其他 rank 抢先提交，清理临时目录并返回目标路径。候选仅将 root/cache 作为叶子挂载导致 EXDEV。D004 原镜像中 CPU-only 实验复现 leaf 的 st_dev 不同、rename errno 18；改为同一整个 JIT root 挂载后两者 st_dev 一致且原子 rename 和结果文件可见。原 66 个缓存目录都含 kernel.cu、kernel.cubin、meta.json 和 .committed，失败目标不在 seed 中。保留失败日志，采用新的整个候选专属 root 及相同已验证 seed、原配方与客户端版本重试，后续正式 GPU 结果另行验收。仅修复部署适配，DeepJIT 编译实现不改。重试的真实 GPU 预热已通过首次原报错形状，专属缓存目录从 66 增至 67，原相同 digest 992760160293c765b74dc4f8a7c1b241 的 kernel.cubin（73,296 字节）、kernel.cu、meta.json 和 .committed 均实际生成，预热开始 30 秒返回 85 请求、错误 0，证明修复实际生效。

### 2026-12-26 首轮 8 小时业界调研

实际调研从 12 月 25 日 16:34:44 至 26 日 00:36:03（8 小时 1 分 19 秒）。28 个主题发起 32 个有界 Claude-code 任务，22 项正常完成并保存证据，10 项非零，另 2 项非零任务有可审阅材料。核心 Agent 并行核查，累计委托运行 18.23 小时。官方 InferenceX 最新查询 318 行与前次字节相同，当前最高可复算已测单机八卡 B300 AgentX 点为旧 0909 C1280 625,966.02 TPGS，精确原配方复现已独立达标。公开来源检索范围内尚无真实 1214、8 B300、真实 DSpark5、900 秒、2TiB RDMA 与完整 API 的同口径性能点。阶段报告《20261226_DeepSeek-V4.1-Flash-1214_单机八卡B300_8小时业界调研阶段报告》及来源、原始结果与 SHA 由实际任务保存目录保留。

后续按 O1–O6 完成固定口径迁移、生产共享 KV 与 API 等价验证，根据真实 service/kernel profile 决定优先级。候选包括按 rank 实际 load 和 cache 亲和的路由控制、DP mixed step 与 prefill hold（vLLM #66927）、DP consensus（#74376）、草稿 expert load 正确性、ragged indexer/DeepSelect（#66352）、EPLB 及 MXFP8×MXFP4 mixed operation、小 M GEMM autotune、Engram lookup（#66552）。目前既有 hard affinity 对照虽提高 GPU-local cache（82.08%→94.69%），同时请求完成 CV 2.15%→14.53%、等待 CV 4.37%→50.78%、TPGS −23.68%，说明必须联合评估实际 rank 偏斜。旧 controls global MAX-rank 迭代耗时代理 mixed 508.54s/62.71%，decode 302.40s/37.29%，给出后续关键路径耗时缩减量级。Mooncake #6623 涉 TENT 同机 GPU↔CPU 误选 NVLink 再 fallback RDMA 的公开机制，只有实际路径与错误一致时进入候选；SGLang #57435 的 SM reserve overlap 微基准虽缩短约 20–27%，公开 1214 B300 真实路径并无该 overlap 且总体吞吐下降，须先证明本地 CTA 冲突。所有公开或 CPU-only 数据按来源和适用条件记录，最终仍需真实 1214 SLO 边界与硬件计数、实际形状、Roofline、资源屋顶和受控有效优化完成收敛证明。

公开原版 54 个条件 trace 情景已经用实际请求 output/expected 比例校准。C1280/3600s 以实际平均时延模拟 630,831.54 TPGS，实测 636,373.47，差 −0.87%；低延迟情景 1,075,781，零 service 松弛情景 1,304,029。C1280/900 固定时延情景 537,122，与连续首 900 秒 cohort 实测 522,456 差 +2.81%。这些是固定 trace 依赖、条件服务时延和发送窗口的时序敏感性分析，尚未计真实 GPU 资源约束，须用正式 900 秒及 1214 数据和实际 GPU profiling 重新校准。

后续原生 v0.36 迁移的独立 CPU 证据进一步闭合。精确 official commit 770a0d5eab903ce8c34f7fd24334cb190dabae94 的联合 DSML、工具结果控制字符与 Anthropic effort 兼容候选实际 release 构建，原 upstream parser 746/746、chat 630/630、server 942/942，此前独立 DSML candidate 真实 1214 tokenizer 的全部 token 边界 HTTP wire 2744/2744，combined release engine-free render 的 controls 11/11、Anthropic effort 默认及配置各 9/9、multimodal 9/9。控制字符负向普通 user NUL 返回 400，原 tool-result printable projection 与旧生产语义一致，正常 literal prompt token SHA 与独立 DSML 候选相等。多模态 Chat/Messages 的图像顺序、placeholder 与 token SHA 在相同图片输入下实际 CPU 验证一致。尚须真实 v0.36 GPU 权重、vision encoder/output、完整生产历史 corpus、2TiB RDMA 与实际性能。旧 a2bcb Python engine 的实际镜像源码和新版协议确认 EngineCoreRequest 基本相同，但 old EngineCoreOutput 的 new_logprobs 域被移除而 packed_logprobs 改为外层批量字段，finish/stop/events 等位置变更。真实 old msgspec 合成终止帧被新 v0.36 Rust EngineCoreOutputs::from_frames 拒绝，独立新帧成功，证明不可直接用新版 Rust binary 替换旧 engine。后续需使用同一官方 commit 770a0... 的整套 image 与经验证的候选 frontend 配对，按独立 runtime 变量记录实际变化。原 CLI 30 个 flags、五个 nested JSON key 的源静态检查已通过，新版原生包含符合条件的 BF16 prefill DeepSelect 与 Engram 大 batch lookup 改进，真实 GPU 路径及收益仍以 profile 对照为准。

O1 单独迁移 AgentX 1.0.13→1.0.14，真实原 checkpoint、模型/服务、3600 秒口径保持，129 项包版本仅该项变化，精确原版 8 rank FlashInfer 调优 JSON 逐字节相同。第二次启动预热实时 14,174/14,174、错误0，785.73s，随后完整正式发送 3600 秒及原 40 秒 grace。成功 140,329、错误1、截止取消96，原正式指标 TTFT 4.36193s、TPOT 20.58ms、642,016.60 Total TPGS/GPU、4,809.34 output，原始公式19/19及功耗11/11独立匹配。相对精确 O0 TPGS +0.88676%，RPS +0.67775%、每请求 token +0.20761%，均为实际单轮差异。物理端点 cache 95.9441%、合成 AL3.509971，完成请求 rank CV 3.55%（O0 6.66%）、prompt CV 4.06%（O0 9.61%）、generation CV 2.33%（O0 9.34%）；正式 event-loop warning 65（O0 86）、client 1.623核（O0 1.661）、862.79 W/GPU（O0 865.70）。小幅变化包含真实 rank workload/缓存分布差异，保留机制与资源指标而不夸大单次比较。

O1 唯一正式错误从原始 structured error 的 type=Internal Server Error/code500/90 字节 canonical message 及 SHA 独立复核，原 vLLM-router 0.1.14 源码 src/routers/http/router.rs:854 记录 send_client_request 失败、867–871 返回 HTTP500。相同时间唯一 router ERROR 来源854，worker 源码 coordinator.py:394 为乱序 stats step 警告，没有 engine fatal 证据。可明确归因 router→worker HTTP 发送失败，原 reqwest Display 只提供 URL，底层 socket 失败原因未闭合。实际原 0.1.14 wheel CPU loopback 注入 upstream EOF before headers、TCP RST、损坏 HTTP 响应、2 秒请求超时均返回同样的 canonical 500 正文；健康请求前后 200，证明原 Display 不能区分这些机制。后续正式本地 route 若仍遇类似错误，按实际源链增加低敏错误类别、超时/连接判定和状态观测，保持请求重试策略。保留正式服务错误，按原公开回放 1/140330 的有效性阈值通过；最终本地完整合同继续执行零实际服务错误门禁。另有 41 个原始预热 InvalidInferenceResultError，独立于正式统计。

O1 连续首 900 秒 start cohort 加40秒 grace 协议归一吞吐 529,861.28 TPGS，完整3600 cohort 640,202.92 TPGS；平均输入110,377.34与131,854.83。独立900秒 O2 已启动，评价该单变量的实际吞吐时需同时与 O1 全窗和 O1 同940秒 cohort 的实际形状与输入对照，不能将全窗自然 trace maturity 差异当优化回退。正式验收仍采用 O2 自身原逐请求导出 span。

O3 草稿 expert 修复的实际加载证据预检发现，同 old image 的 loader EP weight filter 使用 logger.info_once 默认 scope=local，原 O2 实际日志只显示 ep_rank0，不能从这一条推断其余 ranks。原实际 logger.py 源支持 scope=process，明确改为该单条加载日志的 process 范围，在已验证的 DSpark EP 分区修复上仅增加日志观测。新完整候选 SHA 789b89e3826a793aa1ea895d1c0b6a2c5ac0736de8fac7852fcf6dfcb88c40a4，真实旧 loader 方法与真实 checkpoint index 的 16/16 rank/architecture 组合 CPU 回归、16 个 process scope 记录及禁用过滤路径均通过。冻结 O3–O6 新 patch identity；实际 worker 加载日志验收必须同时覆盖全部 EP rank 0–7 的 target48/384 与 draft16/128，并拒绝相关矛盾数值，才可发压。 O3 真实 GPU 加载于 02:30:45 已实际记录 16/16 正确组合（八 rank target48/384、draft16/128），process-scope 确认观测覆盖。实际请求和正式性能随后独立验收。原 O2 沿用原冻结 runner 与权重，旧的修复文件及 manifest 均保留。

O2 自主单变量将正式发送 3600 秒切换 900 秒，保留精确原模型、原 native DP8/EP8、真实客户端1.0.14、合成 DSpark 与路由、编译缓存及独立新 KV 初态。实际 02:09:46.191 至 02:24:46.229 发送，02:25:26.194 完成收尾，成功35,729、正式错误0、原 grace 取消86，预热原始错误31。原 InferenceX 逐请求记录19/19及功耗11/11独立匹配，TTFT4.09755s、TPOT21.24ms、实际原导出 span929.6647s、534,248.92 Total TPGS/GPU、4,235.78 output、GPU-local95.22%、平均846.91W/GPU。与 O1 完整3600秒原口径 TPGS−16.79%、RPS−0.59%、平均输入−16.33%、平均输出−11.40%。同940秒归一口径实际528,374.85，O1 连续首900秒 diagnostic cohort529,861.28（−0.28053%），RPS−0.24848%×每请求 token−0.03213%。此独立实测证明原全窗差异主要来自 trace maturity 与请求组成，保留两种时间分母与独立 case。

从 O2 起，原历史聚合公式和任务书固定 verify_agentx.py 同一份 raw 的独立复算分别记账。O2 本地 verifier 实际固定协议14/14、直接 SLO pass，AIPerf 实际导出940.002466s、528,373.46 TPGS/GPU、4,189.20 output、TTFT4.09755s、逐请求 TPOT21.24040ms、P90 interactivity15.46。当地吞吐与原534,248.92差异主要为实际使用的时间窗口。原 native engine 未报告逐请求 cache read usage，使用真实物理 worker endpoint 的 source counters 作缓存诊断。当前仍为历史权重和合成 DSpark 桥接点，完整本地生产候选须继续迁移并验收。

原生 DP8 实际 GPU 身份验收在 O2 成功实证。Worker_DP rank/EP logger 容器 PID、Docker host 进程成员、实际 /proc NSpid 链与 NVML GPU UUID 一一关联，且 host PID 与 UUID 均和实际部署 receipt 一致，最终 actual mapping DP0–7→physical GPU0–7。后续统一 native MFU parser 要求该实际映射，支持 merged docker UTC time log 中的各 rank scheduler/model intervals；正式重叠 model 观测同时验证 real_batches 等于 successful_shape_batches、无 failed/unsupported batches，all_tokens 等于 scheduled_tokens。输出完整 30 秒共同 model bin 数及覆盖，CPU 实际旧 estimator 与真1214 config 的合成乱序 rank 映射、缺 rank、UUID漂移、不完整 model interval 负例均验证。完整目标 C* 的真实 model shape、物理硬件采样仍需实机验证。

O3 仅修复 DSpark V4.1 draft 专家加载过滤与对应全 rank 观测，保持 synthetic acceptance 和精确历史权重。第一次加速预热起始中止，原始 1,380 条预热中有 6 条 InvalidInferenceResultError 和 4 条 ClientOSError(104, Connection reset by peer)，无正式样本。后续断开在广播取消之后，未发现对应 engine/CUDA fatal。第二次同配置部署确认全部八 rank target48/384 和 draft16/128。正式 03:09:34.542 至 03:24:34.542 发送，03:25:14.544 结束收尾，成功35,854、正式错误0、grace取消97、预热原始错误31。原聚合 TPGS 538,051.42 (+0.71175% vs O2)、output4,250.33、TTFT4.07421s、TPOT20.78ms，原始记录19/19与功耗11/11独立复算通过，平均852.86W/GPU。任务书 verifier 同 raw 14/14，940.002021s，531,943.70 TPGS/GPU、4,202.08 output、TPOT20.78316ms，8 rank 物理身份和草稿计数均复核。实际合成验证长度3.51002，不能用此合成接受率推断真实草稿质量。

O3 重试的任务专属网络命名空间实际每5秒采样：router 8000 和18000 的 Send-Q=128，worker6100=4096；somaxconn/tcp_max_syn_backlog=4096，tcp_abort_on_overflow=0。初始预热 listen overflow/drop 均0，加速预热起始各增36，剩余预热与正式发送均无新增。正式发送 EstabResets 无新增，grace 收尾随97个截止取消出现 reset +189、TCPAbortOnClose +94、TCPAbortOnData +1；分别统计。原0.1.14 wheel实际128的监听队列，公开 router #712 的同类 agentic 错误，以及本实验 burst 计数支持入口容量优化，第一次 reset 的确切底层路径仍未知。不能以理论源码锁定依赖推断覆盖已发布 wheel 的实际行为。

独立 O3b 选择严格仅增原0.1.14 wheel的 router client port 8000 listen backlog 为4096，原路由策略、pool、timeout、retry、模型、合成 DSpark、harness 和任务网络均保持。原进程专属 LD_PRELOAD shim 只拦截目标端口，目标原镜像 CPU 编译 SHA a1c9062f7b40cb1cfd2c3f8201129961f8c1b515b5bb8ac206d8a7caa197474e；实际 8000 Send-Q4096，18000保持128。原 wheel 的独立 CPU accept-queue 因果实证：暂停接收，256并发连入原队列仅129连接，新队列256/256，恢复后 API 回归通过。O3b 需独立真实 900 秒正式对照、原/本地公式、实际端口 gate、整个预热和正式发送零 listen overflow/drop、本地正式零服务错误、SLO达标且吞吐无显著回退；之后才能自动进入 O4 real-block、O5 real-standard 与 O6 1214 checkpoint。真实运行效果仍需此独立样本。

O3b 实机独立对照已通过。03:34:57 真实 router 8000 Send-Q4096、18000=128、worker6100=4096，shim 原128→4096的调用日志与 TCP sampler ready 全通过。八 rank target48/384、draft16/128，无矛盾加载计数。03:49:53.998完成预热14,174/14,174、实时错误0，780.06s。03:49:54.459 至04:05:34.461正式900+40秒，成功35,860、正式错误0、grace 取消102，预热原始 no-content 错误34独立。原聚合538,841.66 Total TPGS/GPU、4,251.90 output、TTFT4.05986s、TPOT20.50ms，相对 O3 +0.14687%；固定任务书 verifier 全14/14，940.001567s、533,101.37 TPGS/GPU、4,206.60 output、TPOT20.50046ms；物理 GPU-local95.2475%、合成验证长度3.50987、平均855.03W/GPU。原 request 19/19、功耗11/11及八 rank 草稿计数离线复核通过。

O3b 实际完整预热（初始、加速开始和剩余阶段）及正式发送的 ListenOverflows、ListenDrops、EstabResets 均无新增；O3 的加速预热起始前两项均+36。O3b grace 收尾的 reset +139、TCPAbortOnClose +69、TCPAbortOnData +1，与102个截止取消同期。当前一变量有效改善突发连接容量，吞吐无明显回退，保留修复用于后续真实 DSpark 实验，不能由对照推定首次 O3 reset 的唯一原因或称缓存/API功能已通过。O4 自动进入真实 block 验证的父点条件涵盖实际端口 gate、原及本地复算、全部八 rank 草稿加载、完整预热与正式发送零 listen overflow/drop、零正式服务错误、SLO、相对父吞吐变化幅度。

O4 仅将冻结历史原模型的 synthetic 3.51 变为真实 block rejection，删除 synthetic_acceptance_length，保持 DSpark5、probabilistic draft、adaptive=false 与 O3b 监听修复。实际8 rank target48/384及draft16/128加载、端口 gate 通过，预热14,174/14,174实时错误0、耗时828.83s；04:32:16.972至04:47:56.976正式900+40秒成功35,429、错误0、grace截止取消73，35条预热原始 no-content 错误另列。原公式533,742.75 Total TPGS/GPU、4,262.35 output、TTFT4.12562s、TPOT22.03ms，相对O3b T−0.94627%、RPS−1.14244%、ISL+0.18884%、OSL+1.40438%、TPOT+7.46%。同任务书逐请求公式14/14、940.003070s、527,738.32 TPGS/GPU、4,214.40 output、TPOT22.02912ms，平均856.998W/GPU。原记录19/19、功耗11/11、实际八 rank 草稿计数独立通过。物理GPU前缀命中95.20277%，真实 proposals9,304,622、draft tokens46,523,110、accepted23,167,092，含目标bonus平均验证长度3.4898477，位置接受比例81.2313%、62.7179%、46.6606%、33.9642%、24.4085%，各位置累计求和相较accepted总计残差−213，保留真实指标采样口径。实际每输出token的proposal代理变化+0.614%，不能仅凭AL变化解释TPOT。完整预热及正式发送均无新增 ListenOverflows、ListenDrops、EstabResets，grace收尾单列 reset+83/Close+41/Data+1。

实际 a2bcb GPU V2 rejection_sampler.py SHA c46fcba6…、rejection_sampler_utils.py SHA5fdc5e…表明标准方法逐token真实拒绝；block 使用累计概率比以及中间 valid 非greedy行的全词表 residual kernel。独立有理数 CPU reference 在两个构造条件分布中逐一枚举729条完整序列，两种真实算法与直接目标分布的概率差均精确为0。实际 block 增加的全词表工作与更深位置接受之间需通过GPU kernel耗时、FLOPs/HBM及真实负载形状验证；合成和真实 block 的平均验证长度接近不证明两者服务耗时相同。保持任务书真实standard要求，O5仅改变 block→standard，实际自动守护于04:51:25.382晋级开始装载，O6随后仅改为固定1214权重并执行真实质量门禁。

自动守护可以在原正式点完成后独立离线复核冻结原始记录与功耗、实际八rank草稿专家与真实方法/接受计数、固定本地 verifier、均值SLO、零正式服务错误和完整预热/正式发送的TCP overflow/drop。仅通过全部条件推进冻结的下一单变量；保留自动决策 receipt、原始证据摘要及源码/manifest SHA，避免重复有效点。真实接受或输出分布的单变量变化允许性能变化，需以端到端实际结果和同口径请求速度×每请求tokens分析，若服务、功能或SLO门禁未通过停在 analyst 阶段继续调查。

O5 仅将真实 block 切换到任务书要求的真实 standard rejection，保持历史权重、probabilistic DSpark5、adaptive=false、全部实际专家分区及 O3b 监听修复。预热14,174/14,174实时错误0、771.09s。05:12:50.464至05:28:30.466正式900+40s，成功35,063、正式错误0、grace取消60、预热原始错误41另列。原聚合525,987.92 Total TPGS/GPU、4,242.47 output、TTFT4.17071s、TPOT23.42ms，较O4 T−1.45292%、RPS−1.02710%、ISL−0.43826%、OSL+0.56651%、TPOT+6.31%。固定任务书14/14通过，实际940.001609s、520,040.24 Total TPGS/GPU、4,194.50 output、TPOT23.41831ms。原记录19/19与功耗11/11独立复算，平均854.14W/GPU；物理GPU prefix95.23342%，真实proposal9,432,561、draft47,162,805、accepted22,774,297，AL3.4144341，相对真实block−2.16094%；位置接受81.1584%、61.4866%、44.6001%、31.7440%、22.4532%，位置累计对accepted残差−120。每输出token实际proposal代理增加2.2034%，TPOT仍需实际kernel和mixed形状证据辨识，不能仅从AL推数值。实际完整预热/正式发送 ListenOverflows、ListenDrops、EstabResets 无新增，grace收尾reset+117、Close+58、Data+1。O6独立自动guard通过并于05:31:41.277启动固定1214权重实际装载及质量门禁，O4/O5桥接点保留。

AgentX理论时序模型需使用真正的原始源请求坐标。原公开历史聚合的root-only expected输出长度比例须保留原口径，但直接用其重建复杂subagent轨迹会产生明显输出长度错配。精确 AgentX1.0.14 导出 source_trace_id、source_outer_idx、source_inner_idx 与原始393根、98,827请求标量索引校验，O4正式35,429/35,429、O5正式35,063/35,063精确匹配。O4实际/原记录输入1.000775473、输出1.0000003155，O5输入1.0007773756、输出1.0000003170。原始逐请求按实际input/output token联合桶聚合TTFT/TPOT/E2E，保留真实请求数、分位和source哈希；均值E2E不可由平均输出长度乘平均TPOT直接推定。O4 source-aware条件时序C1280 mean508,242.55 TPGS（实际527,738.32，−3.69%）、P50 517,277.13（−1.98%）、P10 737,268.45及zero-service relaxed 1,161,519.83；这些是不同参考队列时延的条件情景，实际GPU、HBM、通信和调度资源约束须再补实测。native请求usage cache_read覆盖为0时需记录缺字段，并使用真实物理worker prefix计数，不能报0命中。

独立bridge硬件诊断应在真1214 standard完成后使用实际成熟负载窗口，保留正式样本身份不混入C*：明确诊断身份、真实DP rank容器PID→宿主/NSpid→GPU UUID、全rank model/scheduler观测、先实际known-byte/known-FLOP计数器校准，设备PM捕获同实际成熟窗，另起独立短Torch全rank profile及算子采样。硬件FLOP/HBM/time同一Range路径才能标same_range；若来自已经验证的相同形状replay，独立标identical_replay。cold L2事件时间与steady range字节不能直接组合为同Range实测点。混合MXFP8×MXFP4使用实际源指令/硬件计数和独立已知形状校准，避免将纯FP4名义峰值用于混合算术。完整生产等价winner需再次以同样方法实际profile并复核瓶颈是否迁移。

O6 单独切换至真实 1214 checkpoint（1589ebaad349c28fa53ee02584ff0b48c1728522，55 文件资产验收），保留真实 standard、probabilistic DSpark5、adaptive=false、原 native DP8/EP8/TP1、AgentX 1.0.14 和 900 秒。八 rank 目标加载 48/384、草稿 16/128；服务模型 alias 仍是历史原版，实际权重身份依据资产和挂载证明。预热 14,174 实时成功、错误 0，838.74s；正式 34,632 成功、0 错误、80 grace 截止取消，原始预热记录 11 个错误独立保留。原聚合 515,043.47913 Total TPGS/GPU、4,113.42894 output、TTFT4.18138s、TPOT23.72ms，较 O5 −2.08074%（RPS −1.29306%、每请求 token −0.79800%）。固定本地 verifier 14/14，实际940.002201s、509,548.57525 Total TPGS/GPU、4,069.54353 output、TTFT4.1813837s、TPOT23.7204998ms、P90 interactivity14.83301，SLO 均值通过。原始指标、功耗及公开聚合独立复核通过，实际物理 GPU prefix 95.19683%、AL3.299986（较 O5 −3.35188%），proposal9,573,625、draft47,868,125、accepted22,019,207，位置接受 79.157/59.017/42.040/29.243/20.541%，实际 request completion rank CV11.17%、851.95W/GPU。正式与预热新增 ListenOverflows、ListenDrops、EstabResets 均为 0，grace reset/close 另列。实际 source 坐标对齐 34,632/34,632、23,626 distinct，actual/recorded 输入1.0007802385、输出1.0000002941。O6 是无共享 CPU KV、language-model-only、旧 native API 的真实 1214 性能桥接点，完整生产合同及 C* 边界待继续。

实际 B300 短 prompt 质量门禁：真 1214 原始 token IDs 定向八 rank 的 34 个 raw canary 和 2 个普通短/长控制均完成，常规 READY8729 精确、各 rank 验证和 prefix reset 成功。在八 rank 的公开短 BOS 探针上，带 BOS 时换行 token201 概率 9.280056% 为 top1；去掉 BOS 后 token342（空格 I）概率99.999976% 为 top1。selected expected token342 从0.159672%至99.999976%；JSON 后续 expected token11476 从0.0006335%至99.9873%。实际固定 filler 的长度 32/64/128 仍为 newline，129/130/200/500 转为 I，吻合模型实际 sliding_window=128、旧 SWA 起始 max(pos−127,0) 的边界，compressed 路径仍可能保留历史信息，相关性不能替代因果证明。裸 BOS 的 top1 与短 BOS 不同。保存相同原始 IDs、定向 rank、top5/selected logprobs 和普通控制，以后同一 checkpoint/new runtime 复核、明确实际质量差异；不采用改变专家路由或权重语义的未经合同验收措施。O6 的普通控制和原始输出传输通过，短 BOS 现象单列为实际质量风险，不能据此宣称该配置已经生产等价。

O6 完成后独立 guard 以全部离线证据、真实草稿专家/方法、SLO、零正式服务错误、实际 TCP 计数及质量探针通过作为条件，再顺序开展 CPU RDMA 小容量严格字节一致性、已知硬件 HBM/FLOP 校准、成熟真实负载服务至算子 Profiling。最终 2 TiB native 共享池须以实际 provider 容量、明确 HCA/网络模式和物理传输计数验收。跨 rank Decode KV 功能门禁用实际 connector 启动记录的 hash block 和 prefix-cacheable 各组 chunk 的 LCM 作为完整 store unit，定向源 rank 生成跨越多块的实际 token 序列及已完成写入后，在另一 rank 实际 external prefix/read key 命中并和唯一盐值冷 continuation 逐 token 对照。资格探针和正式发压使用独立冷缓存初态。CPU 小池 SDK 字节一致仍须结合物理 HCA 或 transport 计数证明 RDMA；如隔离网络无法进行实际 RDMA，保留失败证据，host 网络适配另作控制变量并验证路由 hash 身份和端口。


真实 1214 native 独立成熟诊断（C1280，720 秒）：实际 27,599 成功、0 正式样本错误、79 grace 取消，仅作诊断。实际八 rank 通过容器 PID/NSpid、宿主 PID 与 GPU UUID 绑定。共同 24 个 30 秒 bin、有效模型观测完整、无真实 batch 观测失败。节点平均每 GPU 逻辑 804.34 TF/s，FP8 名义参考 17.87%、FP4 5.96%；逻辑 origin 分解 routed MoE 45.51%、shared 7.59%、attention projection 27.14%、sparse attention 8.17%、indexer dense 6.24% + candidate 0.52%、Engram linear 2.62%。YOCO tail/all 实际 rows 24.73%，trim 逻辑 FLOP 减少 38.96%。EP 跨 rank 后的 per-rank origin 逻辑量与实际物理 GPU FLOP 应分列。全局 uniform eligible 的 132,188 个真实 rank-step 均为 FULL Graph，local eligible 134,013 中 132,188 FULL（98.638%），实际 NONE 包含 peer 请求或 local incompatible；不将这些 step 结论直接外推至生产新 runtime。

成熟请求中的真实 12 步 decode Torch trace 八 rank 全量返回，活动 GPU union 占约87.14%，主 persistent MegaMoE fused kernel 每 rank 480 次，设备 wall 时间35.264%（类37.40%，原始实际 grid 148 CTA、512 threads、221,572B shared），各 rank均305–339us、p95 335–387us。实际 BlockScaled GEMM 10.48%、fused core attention 10.75%、MegaMHC 7.02%、DeepSelect selection 1.351%、global index map 0.314%、sparse remap 0.031%。TopK 仅这一纯 decode 窗份额有限。验证实际 prefill/mixed 的 logits、ragged shape、通信和物理专家负载后再判断优先优化方向，使用相同真实执行路径避免误把 MoE routing TopK 归入 sparse indexer。旧实际 a2bcb 已有 BF16 prefill DeepSelect guard。

真实设备 NVML 名称 NVIDIA L20D、SM10.3、CUPTI chip GB110 八卡，使用实际 GB110 指标目录而非 GB100。CUDA13.0 已知512MiB流式复制，PM 6.701531 TB/s，对真实wall 6.701086 比1.000066，coverage99.8884%；独立 Range 读写相对已知字节 1.0000556/0.9999718，CUDA event 6.728016 TB/s。BF16 UTCHMMA、FP4 UTCOMMA 两已知 shape math 比均1.0；初次 FP8 合并指标名不适用实际 GB110，FP32 torch GEMM 的 scalar 指标不足，须独立校准。实际13.4 mixed MXFP8×MXFP4 grouped48×128 FC1/FC2 原生正确，Range bytes 2.76518GB/1.51653GB，同硬件时间727.392/515.008us（3.8015/2.94467 TB/s）、已知逻辑算术 1594.25/1125.85 TF/s，独立 steady 2421.08/2095.21 TF/s。两点的 FLOP 是逻辑 shape，HBM/时间为实际 Range，真实 hardware math 尚待补齐。不得用纯 FP4 名义峰值评价 mixed 形态。

实际成熟服务 PM 13.0、13.4 多次严格采样均失败，20 秒详细原始记录显示首 image 有微小14–516ns相邻重叠、正时长与单调；counter image 2048 换代后出现严重回退/重复/零时长。保留失败集合。真实13.4独立不 reset 的动态已知字节校准（5ms）取得12,004唯一 samples，两个732/1055ns相邻重叠由实际 previous sample 同 image API requery 的−731/−1054ns映射且接续边界吻合解释，union overlap excess 2.98e−8，anchor drift1120ns，读写字节比1.00004856/1.00001688，覆盖99.98735%，active各段0.997318–0.999814，idle/active1.59e−6，五项资格通过。后续仅匹配实际 binary SHA、SDK/chip/interval 且满足该重新映射解释、union覆盖和严格唯一/正时长/单调条件的服务窗可用于同窗硬件 HBM。原 service capture 尚无合格值。

实际 Mooncake 小容量物理链路资格：私有 Docker 网络 QP RTR 失败；host 模式 CPU-only CUDA driver runtime、相同 SDK 0.3.14 的两个物理 HCA 16MiB PUT/GET 完整字节一致，idle HCA 零，held-reader 传输窗 CQE 错误均零且实际 HCA 读/写计数和 payload 对应。独立 reader teardown 产生 response CQE/flush，生命周期分列。独立 host-loopback HTTP worker/router、相同模型服务作为网络控制点；新增共享候选须实际 master_total_capacity_bytes 和唯一 segment_total_capacity_bytes 都是2^41且为已验证 provider，保存真实内存状态与物理传输结果。

官方 v0.36.0 镜像 amd64 digest c2e25b009b8319d13555ef770547208444d6d5d8ab6eed6ef407871863a32ec1，实际拉取检查 OCI commit 770a0d5eab903ce8c34f7fd24334cb190dabae94，Python 3.14、torch2.14.0 cu132、CUDA13.2.75、Mooncake SDK0.3.14 CPU import 成功、无可见 GPU、关键源 SHA 匹配。新 Rust frontend 不能直接替换 a2bcb engine，实际 Python msgpack positional 输出布局改变并由新版真实 Rust decoder 拒绝旧帧。新版 DSML+controls+effort+self-closing 候选 a846e5658a76cde44da787ddf00b71197229fda79b882f6e370c13e5fd7e2648，实际 CPU parser747/chat630/server945、真实 token 边界2773 与新增HTTP1552、既有2744和20 controls/effort均通过。原0.1.14 router 透明 header 修复同版完整扩展 18a28569fcaf60a5e561f290eb69fb56e1358213e1558bd34758012c9695ce99（实际 CPU 八逻辑 worker、Messages/Responses unary/SSE/metrics/typed Chat、backend auth/DP gate）。新 runtime 仍需真实 GPU、真实全 API/质量、2 TiB RDMA/存储语义及同口径正式样本验证。


Host-loopback 网络独立无 KV C1280 原版口径526,781.10138 TPGS，较原 O6 +2.27896%，35,330成功、0正式错误，实际固定本地14/14，TPGS520,983.62011、output4181.08767、TTFT4.107152s、TPOT22.572381ms、P90 interactivity15.1381，较O6本地+2.244%、AL3.29622、GPU local95.22239%、860.857W/GPU。Host网络监控为全 host namespace，预热/正式send listen overflow/drop/established reset均未增加，grace单列；原始预热16个错误另列。实际 source 坐标35330/35330，23938 distinct，actual/recorded输入1.0007799702、输出1.0000002862。此点仍无2TiB和新API。

旧native实际2TiB功能门禁：Master和唯一segment分别2199023255552 bytes，真实provider SDK自检通过、实际VmRSS2147653904kB，VmPin4295036348kB为双HCA注册统计，宿主MemAvailable从4097816336至1947883168kB。真实八rank统一hash/store unit 128。第一次跨rank0→1/1→2各ext1536、load12、failed0且greedy与冷请求一致，第三组实际读回门禁通过后续写不一致，保留失败，无正式回放。第二次新冷池使用已停Worker的完整校验编译缓存，8组相同raw prompt/独立salt、8组固定变化prompt，全部16组实际ext1536、load12、failed0；相同8组 cached-vs-cold 0/8一致，变化4/8一致，partial-tail和同时重复key独立对照均通过。两HCA实际传输分别rx read/write 1588/32116（汇总之读写）、port xmit数据统计两HCA均增加，传输窗全部四类CQE错误为0。实际独立池/功能审计拒绝晋级。相同raw的8组诊断中源本地GPU KV命中1536、external0/load0，greedy与跨rank外部完全一致；源和目标冷请求两次重复均相同却与warm不同；跨rank prefill-only同warm。实际首token cold目标3676 logprob−1.9898293，223 −2.8648293（margin0.875）；warm 223 −2.2041357、3676 −2.6416357（这两token gap0.4375）。实际原始IDs、各路径命中、重复/selected/top5和完整原始数据均保留；差异实证出现于本地prefix复用与冷计算路径，不能从传输计数成功推断语义正确。旧2TiB未进入正式性能排名。

公开#64584描述DSv4.1 bounded SWA replay cache-hit 与冷prefill的实际logprob漂移，#71845为后续设计候选；实际新v0.36 CLI确认 --swa-bounded-replay 默认True、--no-swa-bounded-replay可选，会改变SWA缓存与decoder tail replay行为。新v0.36先独立在无共享KV host文本配置上验证完全相同raw fixture、8rank同rank forced-decode local/cache/cold/prefill-only与首token概率，严格质量通过后再进入正式桥接及同runtime独立2TiB变量；若默认仍失败，保留实证，以关闭 bounded replay 单变量复验，并重新验证实际缓存组、资源、MFU和SLO。另#77604的profile/serving KV group layout变更可能影响缓存的replay元组，当前TP1/DP8尚未证明实际命中该机制。

GB110实际原CUDA13.4 Range补校准：纯FP8两个shape2MNK精确1.0；mixed FC1 dense/grouped、FC2 grouped精确1.0，非零实际计数均UTCQMMA FP8→FP32 family。dense FC2实际JIT模板Mtile160，把逻辑1024行按7×160计算1120，硬件105,696,460,800 math ops严格等于2×1120×5120×2304×4。真实模板、CUBIN SHA校验；math与HBM/time需要分开的同工作量replay，同Range联合组因多pass被拒绝，真实dense/grouped Range扰动分别明显不同。官方NCU 2026.4.1原runfile实际D004下载、575579433B/SHA a82ab142...通过，专属目录解包；实际两个单GPU FMA probe由同一静态FFMA的第四次launch得到SASS predicated-on指令134217728和268435456，精确预期、CPU参考输出正确，NCU scalar FFMA资格通过（2 FLOP/inst），CUPTI Range零值依旧失效。实际GB110 PM math单metric及与HBM合组均CUPTI_ERROR_INVALID_PARAMETER，后续用已验证HBM PM与同实际shape逻辑算术，Range/NCU独立实际kernel math列示。

新v0.36 combined selfclosing native二进制与旧0.1.14 router透明header扩展已D004传输SHA验证通过。CPU ABI/实际目标依赖、原wheel独立overlay后import/CLI通过；CPU无设备运行vllm serve --help 因平台推断失败，保留该预检，单卡SM10.3 actual help=all全部30原worker flags存在；实际vendored DeepGEMM mega_moe.ext 原生fp8_fp4/bf16 API均含 num_tokens_for_block_m，真实GPU capability10.3、torch实际2.14.0+cu132。新旧runtime必须配对迁移、真实模型/API及KV功能门禁继续。

v0.36 paired 实际默认 SWA 资格两次独立启动：第一轮八 rank 真实 target48/384、draft16/128 均完整、Graph捕获和Router registry实际通过，端口6100/8000 Send-Q4096及18000 Send-Q128；仅旧wheel的128→4096 shim文字日志不存在，旧门禁错误退出，未发送功能或正式请求。精确重建0.1.14 API扩展18a28569的锁定Tokio/Mio在Linux调用listen(-1)，同实际CPU二进制的独立sentinel与HTTP/rank验证确认这一机制；旧wheel仍实际请求128。新版实际第二轮以ss -ltnp的8000和18000同任务router PID1、实际Send-Q、somaxconn4096、TCP计数监控及精确扩展身份作为证据，全部通过。应根据真实监听有效容量与进程身份验收，不将旧版特定日志作为不同实现的必要条件。

实际v0.36同样发现DG编译缓存根语义变化：DeepGEMM pin462baad、DeepJIT6e4bba，先尝试DG_JIT_CACHE_DIR、DJ_JIT_CACHE_DIR，无显式值时使用$HOME/.dj；实际容器首个compiler cache在/root/.dj/cache，既有/root/.cache/vllm/deep_gemm目录为空。实际第二轮server ready后独立快照73个完整commit、292文件，含每项.committed、kernel.cubin、kernel.cu、meta.json，逐项身份及SHA保留。再启动应以任务私有whole /root/.dj确保tmp/cache同文件系统，并仅将同runtime已完成编译对象和核验的FlashInfer/Tilelang缓存复制到新候选；KV池仍从冷初态开始。缺失旧挂载缓存如实记录，不把不同DeepGEMM版本的对象复用为性能优化。

实际v0.36默认True本地prefix gate第二轮8/8 rank确定性失败：每rank decode-local与prefill-only local均命中1536、external0及路由计数有效；两种warm输出相同为223,27,68,26,68,26,617,779，独立fresh0-hit均为3676重复8次。rank0冷首token3676 logprob−2.1792843、223 −2.8667843（gap0.6875）；warm首token223 −2.0908387、3676 −2.4658387（gap0.375）。新runtime/Router升级并未解决默认bounded replay的实际执行语义差异，未进行正式样本。独立第三轮只切换--no-swa-bounded-replay，保持真实模型/DSpark及prefix cache，必须实测实际命中、相同raw质量、API与观察覆盖；若通过，再冻结合格设置和重验2TiB外部路径及资源。当前不宣称第三轮通过。

v0.36 同raw局部前缀第三次功能对照仅关闭SWAbounded replay，8/8 rank 冷/首次decode-local/独立prefill-only greedy同为3676重复8次，首 token 一致。实际首次decode-local仅命中1024（原1041 prompt完整块），之后同salt再请求1536及独立prefill-only1536，external0，严格完整生成块复用仍0/8，未进入正式。实际CacheConfig.prefix_cache_retention_interval默认0；实际SlidingWindowManager.reachable_block_mask及coordinator.cache_blocks只保留prompt语义边界/共享junction，独立CPU从原函数执行实际SWA32/alignment64或128 的1041+513/1555数据，interval0预测1024，None和128为1536；prefill-only三种均1536。实际目标image argparse验证字符串None可解析为None且默认0，第四次保持no-SWA、仅显式--prefix-cache-retention-interval None密集保留，8rank原strict探针1536 local decode/prefill均通过、external0、fresh0、greedy/首token一致。实际旧与新default的差异得到针对性验证。关闭bounded replay也失去旧decoder tail trim，不把原逻辑FLOP节省套入新设置；密集检查点的有效GPU/CPU缓存空间/读取/逐rank分配需真实正式验证。2TiB跨rank完整外部生成块及API仍独立门禁。

第四次真实新版文本API22/25通过。原0.1.14 DP8透明header extension的GET /v1/models出现HTTP500，实际错误url为http://0.0.0.2/v1/models；精确router.rs中proxy_get_request选择first worker.url()保留DP伪@rank，现只将该函数改用已有base_url()，其他typed/transparent policy和headers不变。新同版完整extension 3dd8cd56d85834391606be98dc259b12db9b445d812e2e42f2ca7dac691e5c71，原header候选保留，真实CPU DP8无key11/有key11、DP1 GET4通过；实际D004原router镜像独立wheel overlay、SHA、ldd/import及CLI验收通过。两项Thinking-on失败均源于后加入探针使用budget256/max768；原模型冻结Day0没有要求支持低于1024，actual v0.36 Python/Anthropic Rust验证预算≥1024。正例改为1024/max2048，原256作为明确400负例继续验证，并保持SSE思考/正文和正确终态的实质检查。实际新版再次功能资格期间无正式样本。

新版独立Graph/allocator观察v2固定五实际源SHA，manifest340d2822b0d74faf1de148faa84895106523393b141042fbef6cdbd7ab70a2e4。使用既有真实DP CPU vote矩阵，额外记录global/local eligible和FULL、local/peer/shape/explicit fallback及invalid/skip；不加CUDA sync/collective或dispatch，不把rank-local复制当全组。两个实际allocate_slots调用点均按每次attempt/None分运行和waiting的sync/async计数，真实失败即时带时标日志，成功路径无需额外逐步日志。CPU差分11场景、原shape九场景/36 pair及scheduler三场景完成。实际no-SWA+dense相同8rank 32个定向forced请求，每1024输入/768输出，实际每rank形状/调度覆盖完整；独立post-ready完整MODEL窗3120 real rank-step/同数global观察，3073 globally uniform eligible全为FULL、47 PIECEWISE、0 NONE；各rank实际391 allocator attempts/0失败。跨启动bin包含预热未捕获情况，不做正式外推。正式按相交10秒区间零eligible差值的非负上界、实际覆盖及每rank失败即时事件精确核对全窗，未flush的区间不得忽略。新观察门禁通过，后续全候选统一同源。

最新实际第五次paired新版独立文本功能门禁已完成：修复后的Router及合法Thinking预算正负探针26/26通过，严格同raw decode/prefill local1536、cold0与贪心首token同值8/8，原始prefix receipt SHA4c32618802d9ec2008e5062e606a1c2c1417137f594c00d20a655ab0384ca75d与第四次字节一致。真1214 raw transport与普通短/长质量控制及八rank探针、cache reset和Graph/allocator smoke均通过；实际gate receipt74ea523da3294d8c0bbbcbe66de464f55494822d9062e726ecc8456c7b91036b。允许独立C1280/900秒host no-KV桥接以分离paired runtime、正确缓存策略及原生API的实际性能；此轮仍不含2TiB外部或视觉生产资格。正式候选复用该已停门禁同runtime逐项核验的FI及73个DeepJIT commit/292文件，fresh KV。下一轮在同runtime/正确性设置固定后单独开启2TiB RDMA，随后视觉受控迁移及真实SLO边界。


新版真实文本门禁进一步核对了旧 O6 与 paired v0.36 的34个完全相同 raw input、DP rank 和 selected logprob IDs。实际 transport 34/34、greedy 33/34，唯一变化为公开短 BOS 边界 probe length129 旧 token342 到新 token201。普通短/长质量控制、每rank及cache reset通过。保留异常边界的真实差异，不根据API门禁覆盖推断模型所有输入逐token等价。当前同正确共享缓存策略的原生无共享桥接未完成正式采样。预热阶段8rank一次11秒级采样均7×65536 scheduler/model rows，实际model尾行等于全部458752行，旧形状估计的尾行仅7296–7936；全部真实allocator失败0。观察限于预热，关闭bounded replay的开销仍须通过完整固定正式窗口比较。

旧七个已完成900秒原生迁移实测点的逐成功记录均未导出usage_prompt_cache_read_tokens；独立复算该字段覆盖0，物理worker的实际GPU cache hit范围95.1968%–95.2475%。原verifier累计cache_read初值0不可据此解释实际miss。v0.36精确原生Rust CLI支持--enable-prompt-tokens-details，真实源码从PrefillStats给出local+external，显式开启控制usage序列化；SSE最终include_usage提供完整字段，中间累计usage不包含缓存详情。独立真实编译CPU profiler/usage测试12项PASS。计划在完整视觉及API候选显式开启，配套同一原始raw cold、external/local生成块和Chat最终SSE的实际物理增量比较，固定verifier不改，独立复算正式成功usage覆盖及物理域和窗口差异。此功能仍待真实GPU验证。


真实1214模型MFU逻辑估算发现层集合偏差。实际text_config.num_hidden_layers为40，但compress_ratios含43项，后3项是DSpark草稿层，真实草稿专家128、top3，而原冻结estimator逐43项均使用target的384/top6及目标投影等维度，与既定目标模型MFU语义不一致。原7fd66f47…估算器及已发布数值保留，新172d68a0…版本按实际num_hidden_layers限定目标层，兼容旧无字段配置，非法count拒绝；时标、实际GPU、模型形状、分位统计与FP8/FP4参考峰值均保持原口径。真实旧native 24个30秒完整bins、成熟4 bins与旧external三个C1280逐bin逐rank复算原结果误差0，新component和总量最大相对误差5.74e-16。原/修正FP8 observed分别native17.874%/17.448%、成熟17.782%/17.386%、external旧13.322%/12.987%、controls13.986%/13.635%、hard11.115%/10.847%。实际1156组形状×trim/untrim共2312个算例、缺count兼容和四个非法count拒绝CPU回归完成。后续同一正式点输出原冻结估算与修正纯target两份审计，不重发压。草稿执行另用真实draft配置和执行形状计量，保留物理EP目的地与逻辑DP归属区别。


新版保真no-SWA+dense无共享文本C1280固定正式实测已完成。原14,174预热为固定计划，实际AgentX warmup phase完成14,174/14,174、0取消和0错误，耗时8,978.22秒，独立raw预热21条错误另列。900s正式发送3,796条，发送完毕成功1,832，截止940s共1,863正式成功、1,933取消、0正式错误。原聚合、独立原raw复算19项、原功耗11项及本地14项协议均通过。实际本地TPGS18,834.98、Output96.07、TTFT77.83s、TPOT362.07ms、P90 interactivity0.55，SLO失败。直接原host父点520,983.62，下降96.38%，actual RPS-94.73%及真实请求长度组成共同导致。正式GPU physical源全窗prefix query hit11.64%、按prompt source local hit12.46%，外部0；同一真实12:02至send-end :6100累积counter增量命中1.54%，预热后半增量命中更低，不能用瞬时日志替代全窗。8rank实际逻辑corrected40层MFU30 bins为28.12% FP8，actual1,265.62 TF/GPU/s，虽然有效请求吞吐显著下降，目标逻辑执行量仍增加。全局uniform eligible1,609/1,609 FULL、无实际KV分配失败和物理抢占，逐rank identity及真实形状完整；严格原始Graph时间窗以5ms timestamp seam模式通过。当前是完整协议有效的SLO失败点，无2TiB外部及视觉资格。继续独立同保真配方2TiB实际功能gate，勿恢复已经实测不保真的bounded replay来掩盖退化。

实际worker-docker.log除有时区的Docker前缀，也含35条日期单独前缀及其他无解析时标的行。原formal-runtime审计把日期字符串解析为offset-naive导致与UTC边界比较失败，独立检查这批行无错误marker、无落在正式窗口的非时标续行。版本化离线工具对无时区时标独立计数，保留原错误行SHA；存在可能位于正式窗口的无时标错误以最近上一条有时区前缀保守关联，不捏造真实时间。原冻结脚本保留，修正版重新离线收集21份实际证据并通过，未重测GPU。真实SLO失败但协议完整的样本也应可做源坐标与请求长度/时延桶诊断；保持原验收status fail及14项协议/原raw SHA和逐记录计数及token和不动，独立版本化scalar/source脚本显式接受pass或fail并输出真实SLO状态。当前1,863/1,863实际精确源匹配，1,658 distinct source。


同保真配方的实际2TiB共享gate首次已启动专属池和模型权重加载，但在KV connector初始化前后旧观测代码访问KVCacheGroup.kv_cache_spec.prefix_cacheable导致AttributeError，八rank worker失败并清理，未发送功能或正式测试请求。实际v0.36 KVCacheGroup提供kv_cache_specs集合及group.prefix_cacheable属性；原实际worker源码5b72145e…多处以该属性判断。原观察文件ec4cd16f…只增加一条日志的字段不兼容，修正候选c49afc14…仅替换该属性为group.prefix_cacheable。CPU原AST提取新增日志并去除后逐字节还原真实原worker，实际属性fixture三个cacheable选择与chunk输出全部通过；独立核对Mooncake coordinator/cacheable_groups投影、token_db同group顺序及hash/chunk/scheduler对齐。继续同模型、真实DSpark5、no-SWA+dense、2TiB RDMA，不改实际connector逻辑，独立重试。新增启动阶段geometry诊断只在功能gate挂载原coordinator最小日志版，异常记录后继续；不进入正式性能源。首轮并不证明RDMA读写/缓存功能失败，后续仍须实际严格跨rank完整生成KV及冷重算、真RDMA验收。


新版保真同配方2TiB共享文本gate第二轮实际通过。全8rank实际真实模型与原生API26/26、真1214质量/普通控制及统一Graph观察通过。真实的固定和多样化16组跨rank环形回读，每组期望/实际external hit1536、local0，目标加载44对象/0失败、源写396对象，warm/cold贪心8 tokens逐一等；分歧尾部common1088实际1024命中且无越界、并发重复key两个目标各1152及41 loads且0失败。Master与单Segment实际2,199,023,255,552B，HCA真实rdma read2088/write320677、实际接收1,404,402,824B/发出629,612,564B，四类precleanup CQE错误均0；功能gate receipt266006684...、独立pool audit43b97abb...，并保留实际原始KV/quality/observer/geometry SHA。实际8rank物理pool每卡949014 slots×126720B约112GiB；cacheable 8组SWA32与1组Full128，hash32、scheduler/store128，额外circular group8 token不可cache。按真实层页大小全dense保留情景GPU约32670B/token、2TiB共享padded payload约23600B/token，容量条件不代表实际工作集；需结合实际master分配/逐key/eviction、worker源分域与带宽。已经冻结通过功能gate的真模型/同runtime编译产品，独立共享正式样本使用新的2TiB池和KV初态。

正式共享第一次尝试在通过功能gate清理后，老脚本对固定loopback端口6100/8000/18000/9401逐个无reuse bind时遇EADDRINUSE，未创建pool、模型或发送请求。实际复查无该任务残留监听、原四个精确bind全部成功，保留无正式样本的首失败receipt，直接以同一不可变manifest与原检查重试。此类临时端口状态需等待拥有者实际停止和原bind探针通过，不能依靠删除其他服务或改变监听语义。当前共享正式retry2运行中。

第二次正式共享启动完成实际模型和router，仍未发任何性能请求：几何验证将8个异步rank日志的外层到达顺序作为身份，导致明明每rank block128/hash32/cacheable chunks32×8+128/store128全部相同却报不同。原实际gate顺序6,7,5,0,2,3,4,1，formal顺序7,1,4,0,3,5,2,6；独立逐rank排序后实际字段完全一致。新版本只按rank排序外层并要求恰好8个不重复真实rank，保留每rank内部chunks顺序与store_unit；真实两receipt复算相同，修改hash/修改store unit两负例均拒绝。正式、边界及独立profile runner同修复，保留首/第二次失效启动与未发压证明，第三次相同性能参数重新启动。


实际保真Dense 2TiB同配置正式第三次启动成功，统一900s AgentX脚本开始。早期预热原始master与worker/HCA低频同endpoint采样已经发现容量和留存压力：04:52:05→04:54:58 172.37s，新增14,456,798对象，实际83,871.95/s、allocated增长7.67564GB/s，接近按真实geometry和冷prefill行速率估计；实际live平均91,516 B/key。随后70.14秒2次淘汰4,416,371 key和404.17GB，Master新分配失败32,264与八worker save_put failed keys完全一致，原先5296 already_exists不属于该分配失败。实际live增长1,393,513+evicted4,416,371=5,809,884 put_end成功；Δallocated+evicted=531.70GB，真实密集写入/淘汰闭合。实际12次EVICT日志均need_mem_eviction=1，memory_ratio可低于nominal high_watermark0.95，mean 11.61秒，实际另HCA per-port数据低于400Gb/sec标称且新增CQE均0。当前Dense全回放零failed keys诊断未通过，任务书正式900秒读写错误门禁仍须独立验证。保留完整正式对照。下一同保真模型/DSpark/2TiB/无近似SWA、池master高水位0.95/eviction0.1/lease TTL30000与router等配置不变，优先独立稀疏Prefill periodic1024及完整保留新生成Decode检查点共同策略，三实际源SHA对应工作版本，已CPU实际mask及geometry 252+52项回归，未进行真实GPU。除原16组合法1536、冷重算、divergent/concurrent gate，还对H1408/1664/2176非周期生成块的首次外部及首次源local与cold精确比较，各8rank并独立验证真实RDMA/零失败计数。依据实际命中、对象增长、evictions/alloc fail、lookup latency、同一真实SLO及TPGS验收。另原生selective lease flag默认false、当前实际容器env缺省，原SDK batch_probe_key可调用、actual selective_lease.py SHA e5202842…；只在稀疏候选后仍有实际lease/eviction压力时另做单变量完整门禁，不与1024共同启用。


真实0.3.14 Master镜像help确认OFFSET默认，实际RankLocalStoreLayout剔除层间padding；三类未padding对象84480/101376/113920B精确解释15个现场allocated bytes/live-key组合，实际初期PUT约91516.18B/key与几何91516.12B/key一致。公开同版3-bit bin与2TiB粒度1024B模型经原C++函数逐1..262144B与独立计算对照，三类分别保留90112/106496/114688B；每128密集检查点33对象可见payload/reserved=3020032/3194880=94.5272436%，首实际need_mem_eviction=1触发memory_ratio94.5273%，configured high watermark95%。实际reserved未单独导出，此为强数值吻合的allocator假设；后续按真实失败及淘汰验证。现行密集预热之全局key churn、实际分配失败和物理链路证据继续保留；4-bit bin和0.90水位目前仅条件备选，1024首轮保持同0.95水位、比例及TTL。

源级393根、98827真实源请求顺序条件模拟，全raw prompt-only的128/512/1024/2048/4096检查点按上述模型reserved约8.303/2.598/1.645/1.173/0.932TiB；旧host实际成功35330源坐标加权的1024/2048/4096相对密集额外重算16.0/37.4/77.6 tokens/request。旧host 23938 distinct成功源加独立generated完整块上界的dense/512/1024组合约4.763/2.030/1.574TiB。实际回放分支重合、生成与prompt重合、淘汰、命名空间和并发工作集未知。该模型支持1024首测及必要时继续2048或4096的候选排序。后续周期按实际缓存读写错误、eviction、保真命中、SLO和TPGS选择，生成完整块门禁保持原约束。


Dense保真2TiB共享文本C1280正式实际完成，原14,174预热phase成功/0取消/0错误，耗时7,969.21s，raw另22预热错误。正式发送4,522，发送截止2,563成功，940s phase最终2,593成功、1,929 grace取消、0 phase错误；固定14项协议、原聚合/原raw/功耗均通过。实际本地T25,082.76、Output145.16、TTFT56.50s、TPOT243.87ms、P90 interactivity0.76，相对保真noKV父点T+33.17%，仍SLO失败。实际prompt-source local25.38%、external5.01%、真实DSpark AL3.1254、全8rank实际身份/真实40层逻辑MFU 30共同30s bin，FP8 observed26.14%、FP4 8.71%；4,458/4,458实际全局uniform-eligible均FULL、实际allocator失败/抢占0、平均每卡834.68W。成功源2,593/2,593精确匹配、2,334 distinct。此前实际16组生成KV跨rank/RDMA功能门禁通过，但当前正式内部823秒真实SavePut失败819,520、与Master alloc完全相同，LoadGet0；原AIPerf phase域save_put失败849,789、load_get0；whole raw物理6,456,158失败。正式SLO与零读写失败均未通过，不能晋级。文本桥接仍缺视觉和逐请求缓存usage。

任务书零Mooncake读写错误以正式900s为准，预热/发送/完成grace及整个回放分别保留；whole零失败是正式零的充分条件，whole非零不单独否定正式。实际1.0.14 phase exporter分别输出metrics/profiling及warmup_metrics，并以前一采样作为delta reference；首次出现的lazy label若无前一样本可能以首次value作基准。独立audit对真实物理:6100完整scrape记录实际UTC起止与容器ID、PID/启动时间，绑定已验证GPU/rank receipt；严格8rank及每实际完整label的calls/keys/bytes/failed family，单调及出现/消失身份核验，允许新完整label在之前全量scrape中未存在。Whole完整raw before/after或完整物理scrape超集bracket为零可证明正式零，两个正式内部实际scrape的正增量直接证明失败，边缘无法精确归属则待验证。原phase/warmup采样与整个回放计数保留。原任务协议和原raw evaluator不改。CPU正负、实际40 series/4个ops、实际跨窗口失败证据均已独立复核。

长回放原物理HCA before/after rx_write_requests两端均出现负差，原审计以counter reset拒绝并保存真实错误。独立57点原始计数复核每端各两次高位4.16–4.27B降至低位18–128M的32位回绕形态，按相邻mod32的bytes/write约4.12KiB与未回绕实际区间一致；公开Linux v6.6.102 mlx5源Q-counter字段0x20及be32_to_cpu，实际vendor kernel未逐字节同源验证，不直接把whole reconstructed当精确硬件门禁。原始signed值保留，v2仍记录whole断点/实际capacity及其他域审计；正式内部无下降实际HCA读468,072/写1,184,276,516、两端口物理收4.897TB/发2.448TB、四类CQE错误均0，明确仅真实物理counter和观察区间。结合已验收8rank跨实例RDMA功能与两TiB实际容量，直接证明该段运行的RDMA功能。最终正式缓存失败另按实际SavePut证据判定。原Dense有效失败样本不重测。

同一Dense受控样本原始聚合及独立验收完成，GPU真实空闲/四loopback原bind通过，已启动独立1024 sparse prefill + dense generated保真text gate，实际manifest c54ef9ec…与candidate三源证明2b60f54a…，原真实DSpark5、池2TiB、master水位0.95等参数保持。仅此策略变更，先原合法1536×16、分歧/重复与额外非周期1408/1664/2176×8；功能与正式性能仍须实测。


实际1024 sparse prefill + dense generated候选首门禁原16/16固定/多样环形、实际几何及API/质量探针通过；新增H1408/1664/2176各8组严格0/24，源rank local均完整H、外部恒H−128，源实际PUT106/172/304，目标LoadGet失败0。H1408/2176各8组warm/cold贪心8 tokens一致，H1664八rank外部与本地greedy3676，cold38237。原失败receipt2f4e6d54...、raw9aa43e60...，未启动任何正式回放。此后隔离密集父配置相同H+2 raw followup、source总长H+1/2/8/18/32，两个源rank共30组实际诊断（rawce9166d6...）：H1408/2176生成到H+1外部少128，H+2及以上完整；H1664生成到H+1/+2外部少128，H+8及以上完整。本地30/30始终完整H，22个full external与local八步top5及对应token logprob逐值相等，cold重复30/30稳定。证明最后自然结束块发布遗漏先于稀疏变更；实际同共享几何、最后33对象未发布。H1664密集父配置full external/local logits 3676 −2.141459、38237 −2.453959，gap+.3125；两次独立cold logits 3676 −2.592009、38237 −2.467009，gap−.125，两个源rank一致，不能以简单tie或外部传输错误解释。保持原严格生成块与冷重算门禁，增加实际prefill-only/生成KV/same-full-prefill source与cold复跑诊断。

实际0.36计算源DSpark继承DFlash，speculator_config源 draft_kv_depends_on_lookahead=False，hash lookahead0；Mooncake Store scheduler实际 register_finished_lookahead_save 早退，原自然结束可能在最后对齐块完成后没有下一次cached request metadata。独立opt-in KSEO_MOONCAKE_FINAL_DECODE_SAVE=1最小候选 scheduler实际源5f643aa6…→07e1a49f…，仅hash lookahead0、自然STOP/LENGTH且save_decode_cache，保守使用已计算且确认完成的token边界并复用原finish handoff/pin/ref/multi-rank release，原default和old lookahead行为一致。实际原ReqMeta、hash/offload、生命周期195 CPU cases，以及实际SWA mask、ChunkedTokenDatabase枚举12组合最终33对象全通过；原GPU idle no-forward路径和pending_push已实际source确认。当前修复candidate同时保留原1024三源策略、原Master/2TiB/模型/DSpark/真实Graph设置、所有严格功能探针，先实际独立门禁。GPU功能/质量和性能尚未验证，必要时进一步按真实执行路径定位H1664差异。


独立1024保真周期Prefill与密集Decode候选叠加末块发布修正的实际同模型门禁：原16组跨rank生成KV及分歧/并发重复正常，额外H1408/1664/2176×8实际external完整24/24且local完整24/24，source PUT各由106/172/304增加33个至139/205/337。H1408/2176冷热严格贪心8/8各通过，H1664严格0/8，保留整轮supplemental失败及无正式请求。另两rank×三个H×三类来源18组实际external/local first top5逐值一致，H1664 Graph冷重算选38237、3676与38237的相对logprob差−0.125，生成KV与prefill-only/same-full-prefill缓存扩展差+0.3125/+0.125；实际完成最后自然结束的完整生成块修复与不同执行路径的质量问题应分别验收。

独立原密集父配置Eager诊断32次实请求、16份实际40层×5 selected position1665/ID3676向量全部齐全，entire arm on/off first logits精确。20组向量对照无缺失，其中两个rank的cold重复及跨rank、生成与prefill-only外部和源本地4组共10组全部200阶段逐位相同。1666行cold对2行warm的Attention输入逐位一致，首差为第0层纯SWA输出，BF16 max abs 0.0078125、relative L2 0.0001438605、cosine 0.9999999897，后续层可能放大。两种warm源首次差第1层Attention，relL2 0.0105493；统一Engram hash/mask全部相等。Eager冷及两类warm均选择3676，logprob gap +0.5625/+0.25/+0.9375；Graph冷选择38237。Eager禁Graph同时改变实际计算路径及可能数值，独立诊断不纳入正式。不能直接将差异归因于Mooncake传输、压缩TopK或Engram hash。应使用同Graph相同raw、无实际命中、真实1664+2调度与本地/外部同形短扩展进一步闭合。在未完成该因果及功能验收前保留原strict失败。

分块控制应区分实际调度预算和模型/Graph缓冲预算。试图以max_num_batched_tokens 1664控制单请求冷重算，使原Graph显式8190的捕获列表按预算裁至1536，实际VllmConfig启动直接拒绝、零请求。原镜像engine/arg_utils.py实际明确CLI --max-num-scheduled-tokens，Scheduler使用该值作为token_budget；独立修正采用1664 scheduler budget，保留原max_num_batched_tokens 65536、Graph捕获列表、模型和所有其他参数。以逐rank实际scheduler prompt/computed/scheduled/output计数和实际local/external零hit证实分块，保留首启动失败和后续实际结果各自身份。


原Graph同raw H1666的调度预算1664实际控制已完成，四rank各两条fresh cold计数确认local/external0，24条实际scheduler日志精确为8个cold 1664+2及8个warm仅2。全部8个cold first logits token3676与5项top logprobs逐值等于本轮prefill-only local/external，也精确等于先前原稀疏配置原Graph的prefill-only/same-full-prefill；生成来源warm首top5同原Graph生成KV首top5。原Graph整1666行冷prefill选38237，实际仅分块1664+2选3676。同Graph无cache控制复现cached prefill-only数值变化，实际生成与prefill来源数值路径另单列。原历史严格完整冷比较16/24，不修改旧失败。实际控制 raw4eeefc19…、schedule audit bc326e26…，原始8rank日志与物理验证一致。

新同配置1024稀疏+末块发布完整文本功能门禁实际通过并独立复核，receipt53a93d34…、11项证据。保持原固定API26/26、模型质量、原16严格跨rank生成KV及divergent/concurrent用例与8rank Graph/allocator smoke。新增24组H+1自然结束检查点完整外部/本地长度，所有8步token IDs、token logprobs与top5逐值等同，H1664全8rank的prefill-only本地/外部及原同Graph无命中1664+2参考first top5精确、generated first也精确真实源路径参考。完整冷对照严格16/24独立记录。实际额外独立RDMA读3776、写190600、四类CQE增量0，真实2TiB容量。此为基于实证的补充功能资格，不改变固定AgentX Validator、SLO、正式读写错误/抢占/Graph/模型语义或原固定跨rank业务门禁。正式独立C1280 900s已经以相同实际合格source/env和只含编译产物的核验seed启动，仍需实际cache、吞吐、SLO及正式零错误验收。


完整文本功能合格后的实际C1280固定900秒、940秒本地导出结果：1024稀疏+自然结束末块发布保留方案从真实空池开始，14,174 phase预热成功/0取消/0错误、1512.90s（密集父点7969.21s），raw另16预热错误。正式13551发送/11869截止完成/12801最终成功/750 grace取消，实际0正式请求错误，固定14/14协议、25份原始/独立证据、适用固定13/13。原客户端仅在grace取消credit回收出现10s timeout告警/ERROR，与实际服务错误独立，计数闭合。原始本地T161,137.37、Output1,020.53、TTFT15.405s、TPOT113.446ms、P90 interactivity3.2765，SLO失败；比密集T25,082.76为6.42倍，尚未成为完整上线/最优边界。真实GPU本地92.5093% + external2.1774%，真实DSpark AL3.192707；实际目标40层逻辑MFU 30bin FP8 observed mean9.81949%、覆盖99.99578%。正式全局uniform Graph门禁（实际日志5ms seam容差）、KV allocator/preemption/service错误0。真实2TiB整轮读写失败0、全部8rank活动及正式包含窗物理RDMA验证通过，无HCA回绕。正式之后pool约1.875TB、无eviction，较密集显著改善；实际固定SLO仍需计算/调度和CPU查找瓶颈定位。

实际正式内覆盖891.123秒的独立Mooncake同步lookup计时21813次、537,988,440 keys、每次约24,664 keys、SDK服务均34.79ms、rank活动占比平均10.646%及各rank8.85–13.97%。该计时不含Python candidate key生成/ZMQ，暂不能直接当服务关键路径。按真实full-local eligible计数、独立profile的实际CPU/GPU/DP/mixed/TopK耗时，以及固定有效cache hit与zero-fail门禁，选择progressive lookup、调度和kernel候选。原生lookup_async可超时fallback miss，且非必然等价；省略本地已覆盖请求的RPC虽不影响当前新增外部命中，但可能影响Mooncake lease/未来淘汰，不当作透明修复。正式保持原配置，后续单变量与实际独立功能门禁。当前选择补齐完整视觉/Day0图文准入及cache usage元数据，保持同实际正确2TiB/1024/finalsave/真实模型/DSpark、固定同协议，再定位成熟完整服务资源和SLO边界。保留现有有效文本样本，不重复测试。


完整生产能力候选实际独立功能gate通过（receipt affab369…，13份收据）：从真实稀疏1024+末块修正文本父点，只增加vision、原600图准入策略和native prompt cache usage字段。实际native API28/28、原Day0图文准入8/8（600正例渲染/count及601前端拒绝）、真实五组本地/外部counter与OpenAI非流式/最终SSE usage、模型质量、真实2TiB/RDMA和8rank Graph smoke均通过。原16共享/分歧/并发及24完整非周期生成块的真实证据与文本gate逐字节相同，原整段冷重算严格16/24保持记录。同版本vision新增compile autotune较长，实际停止且合格gate的host task-owned aux cache 399 files/24,984,613 B按原receipt、实际镜像和逐文件SHA核验后复制至全新private目录，跳过lock/tmp并不携带任意KV或请求数据。新完整C1280固定900s正式已启动，后续实际性能与全部usage记录覆盖及SLO还需复核。

真实最终native a846e565同源码、真实1214 tokenizer、CPU fake engine HTTP旧Dynamo确定性11,064项语义映射完成。实际canonical全2744/2744通过，映射旧2840项（2664种独立token路径+176重复）；另8224旧字节切分独立重编码的实际native alternative输入全执行，7316同语义、908差异、0映射不一致或遗漏。保留原专用控制token位置/身份6996/6996通过；切穿改变DSML id128825或Thinking结束id128822的1228种输入中320同语义、908不同。旧映射同语义10156/11064，全部9740种独立保留合法控制token身份的native HTTP通过。原旧override可以传任意char边界、新native使用实际token归属，原始两个协议差异逐项保留。引用/普通拼写应保留字面；真实控制block与普通内部marker混合生成、普通Thinking结束拼写后无真实控制的质量风险仍须独立实际生成/截断验证并保存token身份，不改变真实合法控制及原业务门禁。

同文本正式原实际SCHED观察全包含891秒量级：容量latch约28.98%、defer约70.23%、active-slot stop27.51%、token/input预算stop仅1.58%，平均剩余约62,370/65,536 budget，waiting步99.32%，latch与slot stop区间相关 .96，而token stop相关约.10。实际global eligible均FULL，非全局FULL较多含因peer的mixed NONE，容量受限local latch/无decode豁免可在非cadence步放行。实际scheduler CPU/wall约60ms/step（约22.68% rank时间，含sync lookup不可重复相加）。原native PrefillHold可通过interval=1且enable_prefill_hold=True选择与local cadence96互斥的DP同步估计release；采用独立成熟profile真实mixed与CPU critical path再进行单候选对照，保留同模型/正确缓存和固定SLO协议。


用户于2026-12-26明确授权移除/替换Dynamo、vLLM、Mooncake及任意组合；按实际效果和共同功能要求决策。历史实际C1280 Dynamo外部DP8完整图文+Mooncake2TiB T412908.32、TTFT9.451s、TPOT27.065ms，与旧native内部DP8 text无共享host T520983.62、TTFT4.107s、TPOT22.572ms，T比1.261742=request rate比1.233460×每请求token比1.022929；但实际engine镜像身份不同、外部8worker与单容器内部DP、图文和共享、路由以及原native保真cache后来失败，不能证明26.17%归因于单独Dynamo。当前v0.36 native完整共享保真路线也必须基于同模型/真实DSpark/共享容量/输入状态的实际测量，严格区分纯HTTP代理额外开销、框架请求平面、外部DP布局、路由与cache分布及真实GPU算子影响。替换共享层仍需2TiB RDMA物理、完整生成KV回读并且读写失败0的相同实际语义，替换其他框架也须通过原API/模型功能和固定数值协议。


完整 native v0.36 生产配置实际 C1280 正式回放完成，完整图文与 cache usage、自有真实1214/DSpark5 standard、2 TiB RDMA/保真1024稀疏+生成末块发布、固定 AgentX 1.0.14。真实14,174预热成功、0阶段错误/取消，1451.94秒。正式13,613发送、12,938成功、675协议取消、0实际正式错误，独立940.003267秒导出；另17原始预热记录错误。25份原始及独立证据通过，14/14协议、16/16固定运行及功能检查通过，验收SHA 61a1c71c…。T163,727.45、Output1,057.80/GPU、平均TTFT15.232秒、TPOT111.499毫秒、P90 interactivity3.4523，SLO失败；相对同C1280文本父点T+1.61%。全部12,938成功请求有cache usage，逐请求读1,159,088,128/输入1,223,279,994=94.75248%，物理本地92.43709%+外部2.21463%，计数窗口与取消边界独立。真实AL3.214492、目标40层FP8逻辑MFU共同30个30秒区间均值9.91247%。正式Graph全局可捕获均匀覆盖、GPU KV分配/抢占、实际服务和2 TiB共享读写零失败均通过；实际正式物理RDMA及全8rank活动通过。完整功能父点已具备有效超标边界证据，以独立720秒成熟Profiling定位DP mixed、CPU同步lookup与GPU kernel，再控制策略并搜索各自相邻SLO。

Dynamo同引擎独立兼容性检查已实际在精确v0.36目标镜像、runc无网络、0可见GPU执行。官方ai-dynamo1.8.0和ai-dynamo-runtime1.8.0实际wheel SHA固定且只在临时本地overlay解包；12/12真实模块导入通过，包括AsyncLLM、instrumented_scheduler、handler、worker_factory、worker和frontend。真实引擎仍vLLM0.36.0、torch2.14.0+cu132、Mooncake0.3.14，收据SHA4f86b8e3…。发行包声明10项未满足，包括vLLM0.35与pydantic版本、可选/未安装依赖；CPU导入通过只覆盖当前导入路径。后续真实worker启动、同真实渲染token、完整API/2TiB共享与正式性能须独立验证，不能依据导入结果直接宣称Dynamo性能优劣。CPU普通渲染8项与当前native实际相同，工具结果NUL/0x1F和literal DSML/Thinking归属两类官方路径不同；同源renderer局部修复的CPU实测与官方原始对照均保留，完整core构建与实际运行待验。


完整native C1280独立成熟720秒诊断实际14,174成功预热/0阶段错误，1489.28秒；诊断8,003成功/1,105 grace取消/0阶段错误，760秒记录，独立正式样本身份不变。原GB110 PM60s capture docker exit0，7/8严格旧时标门禁通过，GPU6在实际 `capture_before` 到 `capture_started` 的67.47ms Start调用期间已有完整样本，旧domain判定失败。独立按真实Start括号严格排除首异常样本及返回前/跨边界的完整采样，GPU2排除2个、GPU6排除7个；旧实际动态known-byte校准结果逐值一致、回退和重查询/无reset/无overflow等原资格保持，独立实际八卡共同55.98068秒窗口重新验收通过（receipt74477a38…）。同30秒实际 HBM样本最小覆盖99.96756%，八卡物理带宽5.11764TB/s、每卡0.639705TB/s，目标40层逻辑468.316 TFLOP/s/GPU与同窗AI732.08逻辑FLOP/B；476客户端完成、427开始且451完成请求更早开始，物理worker完整采集片455另列。真实FP8 UTCQMMA math的PM config-only与math-only/combined HBM均实际拒绝 CUPTI_ERROR_INVALID_PARAMETER（receipt80403114…）；实际此前独立Range/NCU kernel计数与service目标逻辑FLOP+物理HBM不同量测来源，继续明确区分。

原Torch start200/128步自动capture后explicit stop及emergency stop失败，保留原controller false。停机后实际8rank gzip trace逐SHA、完整JSON及kernel/TopK形状审计恢复成功（collection4583b51a…），无需重复独立诊断。Kineto初版子串匹配把GPU mirror误作同CPU范围；actual DP0确有128 CPU `user_annotation`（真实PID/TID，0重叠）及三个 `gpu_user_annotation` stream的128/109/1镜像范围。修订精确CPU category并匹配实际每rank PID/128 steps，八rank全128通过局部完整性；仅10/128唯一八rank共同CPU范围（118歧义），其中9 mixed max-rank平均292.69ms、单个pure decode42.66ms，只作为所覆盖子集证据。异步提交/并发CPU范围仍需实际同global DP step路径或collective观察闭合。128-step trace加权rank-wall中MegaMoE class union59.31%、GPU activity73.81–77.31%、DeepSelect TopK0.53%；每rank target384/top6的两个真实模板M240 80×40、M192 48×40次，路径和形状同时变动，不能按原始kernel均值归因block M。第一候选结合完整正式scheduler 27,210 rank steps、scheduler59.90ms/22.98% rank elapsed、wait99.36%、defer70.06%、capacity29.15%、slots27.77%、token budget1.47%、剩余62,398/65,536，进行原native DP同步 PrefillHold mode单变量实际对照，固定其余模型、cache、API、Graph与窗口，真实功能及各自边界仍需复核。

Dynamo1.8同v036真实参数解析在runc/0GPU环境被vLLM DeviceConfig设备默认推断拒绝，原失败收据保存。独立实际8GPU可见仅平台CLI parse（无engine/weights初始化）三variant内部DP8、TP1、MM、模型aliases、tokenization、prefix cache及适用8 rank KV publisher端点实际解析通过。原比较失败仅 `KVTransferConfig.engine_id` 的独立默认UUID4，供应的原CLI JSON无engine_id，原四个真实生成ID各自唯一；同版本实际源码及独立精确归一化25项检查通过（75e67a21…），保留原raw差异与各variant真实值。实际Dynamo完整API/运行及性能还须独立门禁。


SGLang候选镜像 exact amd64 dev-dsv41-flash-agentx manifest 59ccc464…acab7、registry config a3932893…3a12，经实际node image inventory确认73层，原本地共享7层、缺60 distinct diff IDs约18.82GB压缩体量、实际Docker盘余4.47TB。隔离GPU空闲时DockerHub直接连接失败，镜像代理同digest实际pull成功且config ID与73层匹配，receipt b870723b…。实际该未改动镜像CPU no-GPU/no-network、批准1214 config与模型expert几何、CLI noSWA/真实DSpark5、2 TiB独立store linker配置和SDK方法、600图准入/cache report及tokenizer先决10/10通过，四条真实native显式thinking/chat历史token ID逐一相同（CPU raw receipt914e9cb8…）。后续真实全API、长上下文、生成KV跨rank完整读取和物理RDMA、固定900秒协议及自身相邻边界须独立验收；当前首先依据已实际profile的native同步PrefillHold候选，SGLang准备成果独立保留。


实际原C1280成熟诊断的DP Gloo递归倍增进一步闭合。目标实际 `distributed/utils.py` 与公开 exact 源 SHA0624d268…一致，3组recv/send对应实际8rank xor peer stages。基于 reciprocal peer 时间重叠和每步完整8rank组件，无局部序号假设，实际127/128步匹配（唯一残缺组件排除），126个mixed、1个纯decode（Profiler实际捕获子集）。混合最大rank CPU execute均449.45ms，rank内Gloo区间union均180.85ms；其中peer prefill、本地decode的548 rank-step，CPU execute305.95ms、Gloo194.98ms，覆盖该类CPU时间63.73%。实际同rank0局部1152行且序列长度分桶相同的40个peer mixed均361.40ms与233.87ms Gloo，纯decode仅一条14.44ms/7.90ms。Gloo为实际同步等待与通信区间，rank union不能作全局时间求和；基于同步干扰机制选PrefillHold。新的实际候选仅将原96 local cadence换为interval1、enable-prefill-hold=true、TTFT权重1、maxwait1秒（实际CLI互斥模式），保持原所有源、Graph、2TiB、cache策略、真实1214 DSpark5及完整图文/usage。真实完整独立gate收据6387923c…，13项实际证据和实际argv检查通过；原16组共享结果及24组生成块非周期结果与已验完整父gate逐字节相同，独立新物理RDMA、API、质量、8rank和Graph smoke通过。固定C1280 900秒正式新冷池回放已实际启动，收益、SLO及自身相邻边界尚需实际验收。


实际同步 PrefillHold 完整 C1280 正式点验收（2026-12-26）：固定原完整 cadence96 父点同镜像、真实1214 DSpark5、无近似SWA、稀疏1024及完整末块、112GiB×8 GPU KV、2TiB RDMA、全API/图文/usage。原预热14,174/0错误/0取消，1505.23秒，正式900秒发送14,304，940秒最终13,213成功、1,091 grace取消、0错误；26项实际证据收集及17/17适用固定验收通过（acceptance ea2dd08a…），whole shared读写失败0、全8rank实际分配失败0、抢占0、真实AL3.18670，usage覆盖13,213/13,213。实际 Total TPGS 163,473.43（父163,727.45，−0.16%），Output TPGS/GPU 1,039.85（父1,057.80），平均TTFT9.32s（父15.23s、−38.81%，已达10s），TPOT111.32ms（父111.50ms，仍超50ms），因此该C1280正式SLO未通过。完整30s形状累计全局eligible FULL22,072/22,072，局部eligible实现FULL 97.72%（父71.84%），实际FULL/PIECEWISE/NONE rank steps 22,072/80/4,338（父15,559/1,832/9,902）；纠正40 target层逻辑MFU FP8参考10.14%（父9.91%）。rank0实际30个policy日志合计wait2758/cost338/deadline172/cold58/no_decode13/blocked1，首观察区间可能包含预热，计数不直接折算耗时。同步release显著改善TTFT与图模式，TPOT与吞吐未出现对应改善；继续按实际mixed/纯decode分组耗时、预算/分块及MegaMoE和CPU lookup贡献定位，与低并发共同SLO边界及其他完整工具链进行受控比较。

SGLang exact amd64候选真实D004无GPU CPU二次验收已通过：八个overlay实际原镜像源码SHA及新增helper不存在、候选编译、最终CLI（内attention DP8/EP8、page128、显式NUMA/HCA、真实DSpark5 verify6、禁近似SWA、600图及112GiB目标）核对闭合。十条真实同tokenizer renderer对照9/10精确，tool-result NUL案例355原native token对351实际、ordinary user NUL在renderer被接受；保存差异，等待真实服务API及必要修复。该CPU证据只授权初始实际功能评估。

历史Dynamo controls C1280（实际vLLM0.33.0，真实DSpark5）保留原SLO通过及同口径412,908.32 TPGS；原14项raw协议、28,643/28,643 usage、八rank preempt0、已有物理RDMA prefill共享与窗口计数证据有效。旧aggregate ready的完整Decode生成块独立readback字段为空，当前需按该实际pin补真实生成块同raw local/external/cold级质量及实际allocator/Graph/正式边缘计数证据。读取真实原镜像config/cache.py SHA55f26e0…确认swa_bounded_replay默认true，model_state91bc578…真实说明last-window rebuild，配置未显式禁用，具有需实际验证的保真风险。不得将其他镜像的失败外推，也不得因补功能重新执行已有效的C1280正式性能样本。

实际 SGLang dsv41 输入控字符补丁经过真实D004无GPU独立容器验证，原serving_deepseek_recipe.py 02878b1b…→候选bfa75ba8…，新增helper d64d26a7…；原镜像SHA及新增helper缺失、候选编译通过。采用已通过的native per-tool文本part二进制C0/C1转义，普通剩余NUL拒绝；合法Unicode控制文字和其他结构保持既有语义。挂载候选后十条真实同tokenizer输入ID对照10/10精确，ordinary NUL实际ValueError，renderer ed733250…；原官方9/10独立证据保存。尚需实际GPU和完整API/物理缓存功能与性能门禁。

实际v036 TopK独立GPU microprobe：从已验服务Torch raw trace rank0 CPU op提取三种真实rows/width/K及BF16类型，实际安装indexer_topk.py9349af6f…；直接op 1146×16384 K512、1146×524288 K512、1146×131072 K2048的synthetic ragged输入选择数/唯一性/分数multiset均通过，独立CUDA Event分别26.38、211.59、139.92微秒。两个真实维度上下文pipeline质量通过，dense block+token选择74.21/507.05微秒，sparse select+remap31.94/32.20微秒。实际镜像CUDA13.2/CUPTI130201，而原已验Range采集库为CUDA13.4构建；本轮所有Range Enable返回INVALID_PARAMETER，不能据此计算真实HBM字节或Roofline。保留event测量及全部失败，后续使用实际匹配SDK或已验Nsight Compute独立核对硬件计数。Synthetic shape与服务活跃长度分布、真实服务时间占比独立记录。

随后同一实际SM103节点独立运行已验官方NCU2026.4.1.0，三种TopK kernel capture均实际exit0、单kernel、输入/输出quality全通过。原采集器错误将raw-page wide CSV当成长格式指标行，原失败收据保留；离线按实际CSV表头、ns/byte单位、唯一kernel/CC、原stdout及SHA重验3/3通过，无GPU重测。K512 1146×16384实际27.648微秒、读156,416B/写4,352B、0.005815TB/s（未控cache/clock、工作集热态），K512 1146×524288实际215.904微秒、读730,185,728B/写2,304B、3.3820TB/s，K2048 1146×131072实际141.856微秒、读186,397,952B/写11,520B、1.3141TB/s。真实设备显示名NVIDIA L20D、CC10.3与原节点物理UUID相同。该采集为单kernel硬件time/HBM与独立event时序，synthetic ragged与实际服务活跃长度分布区分，不能将热态低HBM流量视为低硬件带宽能力或虚构TopK FLOP。

### 替代框架真实资源、SDK 和质量门禁（2026-12-26 夜）

SGLang exact dev 59ccc464…acab7 首次实际八卡启动显示 raw chunk65536 在attention DP8后为每rank8192，192活动槽×DSpark校验6。原自动显存比例0.589215、MegaMoE cap67200的目标/草稿对称缓冲分别38.97/20.14GiB，合计59.11GiB，原112GiB KV比较预算实际仅19.27GiB。原启动无正式样本，保留实际失败及全部八卡数据。根据真正已安装源码及SDK 1920 token alignment，将cap独立修正为11520（涵盖8192+192×6）并显式设置显存比例0.80，保留独立112GiB预算限幅。实际下一启动八卡缓冲6.81+3.52=10.33GiB（减少48.78GiB），未限幅可用133275215462B，全部实际限幅120259084288B；完整目标及草稿Graph捕获、实际rank/UUID/专家分区、NUMA通过，Graph后物理每卡余约50GB。真实缓存报告区域118257398272B，实际linker注册数据118238302720B，每rank独立保留，不能重复相加。编译产物从同一实际镜像和任务停止前稳定快照种入各attempt私有根，2171项79030985B逐SHA核对，原始缓存、模型及请求KV不复制。原始预算与真实修正收据SHA2df05ede…、6f4cc010…、独立81ae9940…。

真实 CUDA SGLang DSV4 的已安装模型override强制页256（NPU分支128），paged SWA实际断言256；CPU CLI原128只能证明原始参数。第二次真实启动另因误用128门禁失败，原始证据保留；实际同一八rank日志及rank proof重新按原生256物理审计8/8通过 af19b88b…。明确原生256的实际存储单位，保持原1041输入+513生成且H1536完整复用的16组；额外按本引擎完整生成页测试H1280、1792、2304和真实H+1（8rank共24组），旧128布局特有H1408、1664、2176证据独立保存。继续验证divergent H1024、并发生成共享H1280和物理RDMA、逐请求usage、固定模型/容量/SLO。原生256并不改变既有2TiB共享功能要求。旧隐藏owner字段实际上不存在，启动观察器按真正DevicePoolEntry组件及packed SWA transfer-layer mapping证明3个草稿buffer，其他无明确owner统计为null。实际原镜像字段不适配与数值失败不能混为一谈。

实际第三次功能验证通过物理几何、双模型别名、Day0图文8/8、34 raw quality传输与2普通输出。原完整API 29/30，普通用户NUL正确HTTP400，但Chat原生扁平错误缺原冻结合约的nested error；需真实修复并再次验证。实际所有8 scheduler flush日志成功，立即采样留下实际DP0上次full占用率6.51166e-6（按真实dp_rank标签核验）；实际已安装idle指标发布30s throttle，等待同8rank两次全零并保留原瞬时失败。Mooncake实际SDK0.3.14 cb1aae26… 的batch_get_session_end为单int，与session_start和range_get的逐key列表不同；原观测器将scalar标为unclassified失败。独立实际同SDK零GPU、隔离network-none的64MiB嵌入master CPU TCP实测正确写、读、range数据、session_end=0、未初始化=-1。只依据实际逐次标量码计数与session_end次数守恒，未知/非零一律失败，不能回填旧观测未记录的status。实际CPU mounted修复具备nested API、scalar观察器及严格动态字段验证，真实生产功能仍须通过。

真实原16 H1536用例全部实际完整source/target命中及PUT/GET路径，13/16 cold贪心一致，15/16 source-local与外部target一致，原观测器scalar仍unclassified。varied rank4源local首token223/3676 logits精确并列，target5 external与cold都选3676；varied rank3、5 warm与full-cold首token选择不同。保留全部原始失败，进一步对同物理目标rank外部→再次GPU-local、目标独立generated→GPU-local、源/目标两次cold、prefill-only来源与反向外部路径逐token和selected logits比较，结合实际形状区分rank/分段数值与真实KV语义。未经实际同形、完整生成KV与零错误证据不得晋级正式性能。

Dynamo1.8同v036同引擎候选的完整继承修复core1a4a5d77…已完成实际CPU HTTP 11064/11064 malformed DSML、11/11控制字符、9/9 thinking、10/10原生renderer token ID。D004实际v0.36镜像保持原engine，使用两官方wheel与独立只读overlay无依赖降级，真实0GPU ldd及12模块导入PASS（smoke432bbf62… overlay bee8771b…），实际CPU fake-worker explicit单endpoint workerID+DP0–7与raw prompt/output token IDs 9/9通过。这是同DP8/同真实1214、保真1024与生成末块、同2TiB物理RDMA、同固定负载的实际框架比较先决。未获得真GPU服务与900秒正式性能前不量化Dynamo因果。

第三次原生256完整实际专项42组全部执行，物理缓存命中/写读/不越界/双目标并发检查全部通过，40组原及新对齐完整页中的source-local与target-external token一致39/40，全部42组strict warm/full-cold一致38/42；新增H2304 dp6为external/local八个38237、cold八个3676，第一对logit差+0.1875/+0.125与−0.1875。原varied dp3、dp4、dp5及此case均保留原失败。独立divergent H1024和concurrent H1280真实输出及完整tier正确。原观察器全部42未合格的唯一SDK分类错误为未记录实际scalar session_end返回码；其他真实逐key PUT/GET、最终transfer及观察错误为0。真实全raw SHA04c2c40f…；五个OpenAI/SSE usage逐请求实际cached_tokens与物理值0/外部1536/本地1536/0/SSE本地1024完全相等，严格4/5，外部用例仅旧scalar未分类，真实usage SHA7a2e2286…。保留严格未合格的原收据77d54e0b…及全11件实际证据。下一独立真实功能gate只调整确切普通NUL nested error、真实SDK scalar分类与flush等待；同实际镜像CPU7/7并对raw/usage/diagnostic严格动态状态直方图CPU6/6实际通过。独立同目标rank数值诊断覆盖上述4个真实失败，再完整新功能证据。实际engine、权重、真实DSpark、原生256缓存及2TiB/112GiB容量均保持。独立全量复核40c48c7f…验证所有原始SHA与真实tokenizer/fixture身份，43次旧session_end调用（1155 keys）未分类，其他SDK错误计数为0。API、raw及usage实际请求阶段两HCA RDMA CQE/flush增量为0，raw HCA0 read5922/write234007、RX1,144,399,464B/TX149,868,364B，HCA4 RX/TX与对端字节吻合。usage结束至worker停止后的pool-close采样中各HCA resp_cqe_error增加1024/flush增加1020且无read/write/byte活动，单列实际teardown；正式必须在真实发送/grace结束、worker teardown之前独立闭合物理计数。尚未进行SGLang正式发压。

12/26 公共更新独立查证vLLM当前release仍v0.36.0；open PR74749 snapshot-prefix真实B300 TP2 AgentX 1024 sessions的main→PR prefill322.4→321.6K/GPU、out2368→2354/GPU、TTFT p50 5.69→5.84秒、p99 57.9→59.1秒，使用131072 context、spec off、server counters和高档480秒，需与本任务八卡、真DSpark与固定900秒SLO分别记录。公开源明确spec+connector组合不支持该snapshot且SWA sparse decode末窗不保存，当前完整生成KV功能先决不能直接满足。公开V41数值对照亦观察到分支执行变化时非bit-identical，支持实际同物理rank、同计算形状和teacher-forced等控制，不能代替本机实际质量失败归因；RFC68016当前AMD适配，NVIDIA实现待完成。公开审计88756bc1…，后续依据真实诊断择候选。

第四次实际SGLang修正已通过全API30/30、Day0 8/8、实际34 raw/普通2/8rank，原raw v5↔v6全部34输出ID相同。实际flush初始DP0占用仍为旧值，同八rank31次观测，30.178944s首次全零，31.216773s第二次全零，证实真实统计发布延迟。四组同目标rank的生成缓存诊断实际72/72物理路径及真实SDK逐次标量状态符合，56对完整8-token输出比较48对一致（varied dp4 14/14、dp3及dp5各11/14、H2304-dp6 12/14）。其中dp5同一源rank、同salt、完整H1536 GPU-local自身重复也发生首token翻转；dp3外部目标与同目标再次本地、独立生成来源出现差异。此为真实质量风险，当前尚无合格SGLang正式样本；按独立短诊断进一步核对实际PUT→GET对象/offset/size物理摘要、同目标真实prefill shape及当前受保护本地FULL/SWA索引对应真实活跃请求行的字节。摘要仅覆盖实际读取的物理页及边界，不代表模型语义或实际执行的attention indirection；D2H同步扰动只可用于隔离诊断。

实际SGLang dev CUDA 13.4.49的cudaPointerAttributes ABI在runc无GPU环境实编译确认88 bytes、alignment8，type/device/devicePointer/hostPointer偏移0/4/8/16，localityDomainOrdinal/unused union偏移24，long reserved[7]偏移32且必须零初始化。原仅24-byte ctypes声明CPU对照拒绝，未进入GPU进程（原证据5705345c…、实际header25bb7dea…）；真实同镜像修正声明通过88-byte逐字段layout与libcudart符号导入、reserved全零的CPU检查（实际ff2b4aa4…）。诊断仍需实机逐指针type/device和copy完整性证明。保留实际镜像头文件SHA及动态库真实版本。任何独立GPU读写诊断前均按实际安装ABI及实机设备身份校验，避免假设历史结构。

原native 3dd8… full C1280已停止router原始INFO路由日志，严格落在真实正式900秒内部16,226条实际路由事件，完整记录原日志SHA c56b248d…、无解析错误。13,532条长度60的key明确源于x-correlation-id，3500个不同SHA全部稳定落同一rank，实际八rank顺序[1765,1613,1801,1474,1788,1541,1774,1776]，与真实phase sent13,613的窗口边缘及采样计数分列。2694条同一真实request:null SHA全rank7，没有可靠endpoint日志，独立列出null-body路由，不能计作生成rank7负载不均。原hash policy实际上按header优先级（x-session-id/x-user-id/x-tenant-id/x-correlation-id/x-request-id/x-trace-id），引擎替代比较需保持实际AgentX session affinity与body canonicalization；同模型和相同DP不代表路由因子一致。Dynamo round-robin单内部DP8仍为实际同引擎桥接，严格框架A/B需用双方相同真实ring、同代理路径与确定rank，或记录真实路由分布及方法差异，保持相同模型、缓存、功能和性能口径。

Conditional 1P3D已有C932通过并有C933超标；新P max-num-batched-tokens 32768候选已冻结实际Compose与8GPU/RDMA配置cd724c32…，与真实历史C932 input-config d5e794e2…逐字段核对仅P预算的两个对应字段24576→32768和候选名变化（实际diff df0c9163…）。独立实机长冷prompt/满预算P step、P→D NIXL、实际物理GPU显存及错误资格验证准备完成，尚未进行新配置正式样本；真实P满预算、无运行错误后再搜SLO，不因历史预算命中就预报可达吞吐。

第四次SGLang actual v6完整原生256功能验证终止于UTC16:01:50.414，12件全收据逐SHA验证（receipt1f5be160…、raw622d39bf…、usagef0a50734…、独立完整8540a701…）。42/42实际物理tier/原始token输入/PUT/GET路径正确，真实SDK/观察器错误计数全部0；43次batch_get_session_end共1155 keys、真实0返回43次。严格完整序列39/42，external↔source local 37/40，差异为原varied dp3、dp5与H2304-dp6，原v5 dp4本轮通过。真实五项OpenAI/SSE usage与物理cold/1536 storage/1536 device/0/SSE1024 device逐一守恒，外部session_end追加1次实际0。原v5已失败的未分类状态不回填。实际raw阶段HCA0 read5922/write234007/RX1,144,395,200B/TX149,869,924B，HCA4 RX149,869,920B/TX466,176,328B；包括同目标诊断、API、raw、usage的实际请求阶段四类CQE错误均0。worker teardown后、pool清理前观测各HCA resp_cqe_error增加1024/flush增加1020且无字节、读、写活动，照实独立保留。由于模型输出差异，完整功能未通过、没有正式SGLang性能样本。保留严格质量差异，并在单独实际2TiB、8rank/112GiB、同Graph后开展dp3/dp5的真实物理字节与同计算形状检查，不用于正式计时。

对历史真实正式内部router日志再按exact native fbi_hash、每worker160 vnode固定健康环进行离线真实key逐条复算：实际x-correlation-id 13,532/13,532、request:null 2694/2694均与原真实目标rank相等，实际1280 ring点且0跨rank碰撞。直接同hash转接器的独立CPU两臂已在真实修复Dynamo前端与native stub上各16/16同原始body逐字节、8rank及实际SSE终态通过，真实Dynamo backend显式worker/dp_rank匹配。串联原Rust router的typed body给Dynamo原实现时真实增加五个不支持默认字段并返回HTTP400，原失败保留。两臂新正式比较仍需完整真实引擎功能、相同原始负载和同转接器实际路由hash记录，现有historical无该代理的C1280作为独立参照。

独立实际原生256 ABI88字节/形状诊断完成18/18物理路径与同计算形状（receipt c09f060a…、shape-repeat f3a49b5a…、raw digest archive f906278b…、独立ed702136…）。实际364个GET范围/28,717,056B与完成前对应源PUT逐key和offset/size的SHA均一致，无缺失/歧义/不同摘要或观察错误；当前本地10条真实readback，四对同rank重复中源各134范围/12.991MB、目标各91范围/7.179MB全部相等，源/目标共享91个实际范围跨rank全等。真实同target、同H1536 raw、同prefix/extend[[1536,19]]、相同global vote/forward mode的generated和prefill-only来源，不同salt下对应逻辑页90/91范围SHA不同（DP4/6两组，包含5种pool及早期逻辑页）；dp6实际生成来源首选38237、prefill来源3676，dp4均3676。说明历史缓存构建路径形成可测物理内容差异，实际共享传输及重复local稳定性有直接证据；整个范围可能含padding，尚不能将差异定位为某一kernel或每byte有效KV污染。插桩改变时序，实际本轮同源重复输出一致不能豁免原v6非插桩真实失败。全请求阶段实际RDMA零CQE，首次完整SGLang仍不晋级正式。后续实际源码核对FP8量化、prefill/decode路径与小型候选条件，在其他候选并行推进时CPU研究。

实际Dynamo 1.8继承修复core与同vLLM0.36内部DP8首次完整真实功能门禁收完12件（receipt4f00af6e…、raw177d3221…、pool09cacb8c…、独立8ee75b39…）。同engine目标/草稿专家、真实八GPU/NUMA及949014×126720=120259054080B每卡物理KV，与原native相等（112GiB配置仅30208B取整差）；双模型别名、Day0 8/8、实际质量、独立usage及smoke通过。原API 25/28，真实Responses thinking-on非流式usage reasoning_tokens24但output无reasoning item，SSE无reasoning event；Chat NUL正确拒绝HTTP400但为flat error，保留真实三案失败。原42全生成回读物理tier/PUT/GET/RDMA成功，40/40 ext/local token完全相等、33/42 literal strict cold一致；H1664八rank及divergent-tail一案冷输出差异。原全部raw失败含观察器引用不存在的`resp_cqe_flush`、`req_cqe_flush`；实际D004 installed名为`resp_cqe_flush_error`、`req_cqe_flush_error`，两非flush原逐案指标0，整个真实功能请求窗口两HCA四类CQE增量0独立确认，teardown各resp_error+1024/resp_flush+1020独立报告。新观察器按真源名CPU正负门禁冻结，不能改旧raw检查结果。实际Graph全8观察中仅早期16:23:06Z窗口全局eligible→FULL缺8/rank，当时local_graphs_unavailable=11；以后实际所有eligible/FULL完全相等，正式仍需完整窗口zero fallback与真实allocator零失败。不同并发/质量门禁的物理证据和正式SLO分开。当前实际Dynamo1.8尚未完整通过API和strict质量，没有正式样本；官方ModelRuntimeConfig engine-specific开关responses_emit_raw_reasoning true的真实CPU fake HTTP on/off 12/12通过，Chat错误结构修复独立core构建正在推进；H1664/divergent同形真实控制独立准备，原失败全部保留。

另依据原真实native C1280 profiling中混合dp step实际max scheduled rows与CPU max时间相关 r≈0.8646、超过16384 rows的39/126组占实际next-start gap约49.5%，冻结同hold完整候选`max_num_scheduled_tokens=16384`，真实父hold无该选项，保留max-num-batched-tokens=65536、Graph/模型/功能/保真缓存、pool及真实DSpark。独立新gate manifest a15d72d6…，只在真实完整功能通过后正式对照；相关关系不能直接预报TPOT或吞吐。

2026-12-27 凌晨，历史原Dynamo1.7.1/vLLM0.33 aggregate controls独立完整生成KV补验真实40条（receipt8f849043…、raw002de3ce…、独立5ff0bd1c…）。40/40物理rank、PUT/GET、HCA实际读与真实四CQE全过；原16组H1536均完整external，ext/local完整输出10/16、严格冷对照5/16；另24组H1408/1664/2176的外部cache恰好H−128，源local全部H。旧C1280 412,908.32 TPGS、TTFT9.45s、TPOT27.06ms的真实历史正式性能样本保留，完整生成KV功能未晋级。实际旧源码确认默认SWA有界重放及正常完成最后生成块保存路径缺失。重新适配同旧版实际manager、Mooncake coordinator/worker/scheduler/connector五源保真候选（602d1aa3…），明确no-SWA、1024稀疏prompt及密集生成检查点、自然成功结束已提交对齐范围的save/pin与异步pending保护。D004实际旧镜像stock/candidate默认/开启CPU验证8/8、23/23、22/22，实际仅平台CLI解析已确认13/13，独立Compose e4adbffd… 8个worker真实GPU/NUMA/HCA和父argv除cache namespace、3个CLI token外完全一致，2 TiB/112 GiB等保留。原5/40真实失败和无GPU修复证据不赋予新候选生产资格，继续独立真实共享门禁。

同vLLM0.36的Dynamo1.8第二轮实际独立API修复（core cd6d10c1…、vllm main54a8b2a8…、overlay8a1a2d51…，实际CPU12模块及原HTTP回归通过），真实GPU full receipt996674f8…、raw8009be46…，原28项API全部通过，真实Day0、alias、质量、usage及smoke通过。实际42/42外部缓存tier及物理读写，准确4类CQE均零，literal strict 33/42，40确定性组所有external/local token完全一致；H1664×8及随机divergent尾部×1差异仍保留。独立H1664同raw/同engine/同Graph分块诊断 receipt d2653eb0…、shape0dbeac272…、独立0fca7119…，完整8rank两种source origin，32实际请求48步真实marker；冷无hit实际1664+2与prefill-only warm首步完整top5精确相等。生成源及prefill源的正常与独立cap运行对应logits均精确，原整段cold literal差异保留。单token目标rank在短诊断实际FULL=0，原诊断总判定false，shape对照true，正式Graph资格独立。原随机divergent仅存prompt SHA，无法复原原ID，追加预先冻结合成8组完整ID的正常及单请求标记cap1024同形对照；当前未具备新的正式性能样本。同engine round-robin与同hash A/B必须各按真实路由和900秒固定验收。每案证据记录不同形状的数值偏差、真实物理正确性和原严格失败，禁止从CPU结果推定端到端收益。

Dynamo1.8/v036 独立预定义的8组真实分歧尾部同服务诊断收完原始raw05a153cb…、终态08f85812…、独立修订调度审核01de041a…、本地同原source重算918b6377…。8组完整实际ID与冻结tokenizer重新逐项匹配，全部原始物理tier/PUT/GET/错误、external/local/canonical 和冷整段严格token一致。真实88请求144调度marker，其中120为1089 prompt边界之前的精准1024+65或整段行，另24个是原异步DSpark在首output尚未提交时的真实post-prompt计算步1089+6，独立严格按原请求标识/边界和步长校验为0异常。初版将这24步误纳入首prompt形状故原audit false，保留原失败和修订审核。原两随机分歧失败仅有不可逆摘要，不能声称复原该样例；结合真实42 raw全物理、H1664同形受控证据，实际完整正式acquisition资格包a75d9060…已在目标节点逐19件SHA+manifest验真。三正式计划同原AgentX 1.0.14 wire 900s、C1280，依次实际Dynamo RR、相同header hash/原body/8rank/同代理的native与Dynamo匹配臂，目标镜像真实无GPU adapter导入、同image nofile 1048576/1048576；须各自实际性能及完整正式零错误门禁，不由CPU判断端到端Dynamo负面影响。

Conditional 1P3D P预算24576→32768候选（独立manifest cd724c32…）实机独立预算gate a0c89fd1… 全8通过。真实33024 prompt、源P实填32768 context rows单步266.03ms且后255 rows、D实际33024 prompt和8输出、真实2次NIXL、错误零；单次请求期间P GPU均250548/275040MiB，不能当完整峰值。旧C932真实活跃形状预算命中49.84%而非近似理论可达；直接同口径C1024正式首次有效结果（raw/audit独立，T255345.19、TTFT13.63秒、TPOT32.05ms、18496/18496正式成功、332宽限取消/0正式错），原14/14协议、各worker调度/Graph/执行budget/MFU/分层证据和Conditional路由、Decode回读全部复核；原warmup runner无错误，而raw有9个InvalidInferenceResultError、无取消，明确单列。实际Mooncake master alloc与各worker读写、NIXL/preemption及运行时异常为0。相对旧P24576 C932 T低2.84%且TTFT高43.72%，不同并发及请求构成不能直接归因；独立共同ISL/OSL/cache分组，without-local-event重权TTFT高57.35%，对应P/D等待压力显著上升，local路径变化较小（实际C1024独立比较aa2c7f39…）。现行旧v0.33源码已核真实allocate_slots两个None是物理分配前容量拒绝、BlockPool实际缺块抛异常；原scheduler只计waiting None，不能推断running分支全窗零数量。该限制与正式可观测实际物理失败、preemption分开。保持真实C1024超标点，下一C932同新候选、同旧正锚点固定协议独立测一次，决定进一步探索。

同时已独立从既有12/23历史原P24576 C1024有效raw复用同并发控制（独立配置审计313db74d…、实际同并发比较ab8e28d1…），旧258039.84/TTFT13.71s/TPOT31.66ms与新255345.19/13.63s/32.05ms均超标，T相对下降1.04%，TTFT改善0.64%，P活跃行速+8.16%、P queue−11.44%，同分层本地/非本地TTFT−4.12%/−5.77%，local选择比例变化。仅P预算差异；实际部署/cache namespace及编译seed来源独立保留。无需重新测试旧有效C1024，当前新候选继续同新旧最优C932实际验证。

P32768同新配置C932真实正式有效超标，旧P24576 C932已测达标，独立正锚点比较97f14e22…：旧T262803.42→新254553.67（−3.14%），TTFT9.48→10.20秒（+7.59%），TPOT30.79→31.81ms（+3.32%），18,569/18,569正式成功、232宽限取消、0正式错误，原14协议、资源、分层、路由、Decode跨实例与MFU证据独立复核。原预热phase无错而raw导出12条InvalidInferenceResultError，单列留档。真实P活跃行速+6.89%但等待/queue/峰值KV压力提升，按共同长度与cache分层非本地TTFT仍上升6.44%。两个新有效超标点C1024/C932已保留，未取得较高达标并发，预算候选不晋级，C*未闭合，PD当前最佳保持原P24576 C932/C933。停止本轮PD继续低档重复，转高价值独立同v036引擎Dynamo C1280与same-hash matched两臂。真实首轮Dynamo正式启动前当前模型55文件size/小文件SHA、trace/AgentX1.0.14 wheel/固定客户端源/power真实资产全部核验98b57554…，20件实际qualification包及原失败保留，RR实际C1280开始部署；尚无Dynamo正式性能结果。

Dynamo1.8/vLLM0.36 同引擎round-robin C1280实际正式控制器初次独立启动遗漏了历史HuggingFace Arrow缓存的实验隔离复制。真实模型、专家、GPU/NUMA、2TiB物理池和功耗采集均已启动，离线客户端在dataset配置阶段退出、未开始发压。复用已冻结的四个Arrow文件与dataset_info.json，保存逐SHA、硬链接原inode及独立metadata复制证据。实际同客户端venv无GPU离线加载393行通过，修正版控制器在第二次独立真实部署成功读取393/393源轨迹。第二次又发现独立资源采集器将身份硬编码为attempt1，故真实monitor产生ValueError，原profile_export为0字节/0行，无实际预热/正式。第二次真实日志、容器生命周期和GPU已清理证据完整保留（receipt3b65e9d2…、客户端7cf3b980…、monitor199f03ce…）。修复资源采集器按实际canonical attemptN目录匹配`-aN`容器前缀（SHA9b25166a…、CPU 8/8），实际attempt3只读身份检查、冻结资产检查通过后重新启动，原工作负载、模型、路由、物理采集及验收口径相同。两次均未获得正式样本，独立记录无效轮后可以保留同一配置的首次有效正式运行。后续独立实验在真实部署前确认实际离线dataset依赖和各采集器身份与attempt编号相符，以减少这类无效启动。

第三次Dynamo1.8/vLLM0.36实际round-robin入口、vLLM内部DP8负载感知调度的C1280，完整预热14,174成功/0错误1644.16秒，正式900秒+40秒宽限、16,688成功/514取消/0错误，原逐请求raw 119,140,324字节（SHA3af98b76…）、server metrics JSON 1,234,447,628字节（SHA5b75a446…）及原功耗均完整。独立原始记录复算固定14项协议全部通过，T218,554.19、平均TTFT22.43秒、TPOT69.27ms，SLO失败。原native sticky同引擎C1280约163,727.45 TPGS，路由不同，不能把变化归为Dynamo本身。正式内同身份五次实际前端采样纯preprocess平均0.20秒，worker网络入站约0.20ms；882秒物理采样rank输入CV2.05%对原sticky11.44%，GPU-local输入29.19%、external65.71%、local-compute5.09%，零实际存储失败、零allocator/eviction，提示路由/缓存层及调度影响。Dynamo入口64MiB tokenizer缓存为实际fallback，单独1GiB候选CPU回归通过，仍待独立性能证据。原正式结束后的聚合器校验ROUTER_METADATA恰有name/version字段，旧plan额外mode导致聚合exit1；原始完整结果、失败终态receipt3bebd72a…和原功耗collector publication_valid保留，离线修正元数据并用原版工具完成聚合/独立验收，不重复正式回放。后续同路由两臂v3计划将完整mode/源码SHA保存在计划元信息，实际聚合环境只传name/version，固定请求体和路由不变。Native matched已启动实际独立对照。

RR原完整正式记录的离线恢复于独立CPU/无网络/零GPU、原client image/venv/原数据只读完成，原版聚合、power adapter、独立指标、公开口径、独立功耗全部exit0，recovered receipt5e6383cc…、aggregate2517cd4a…、evaluatoraa373768…。原失败receipt3bebd72a…未修改。真实固定SLO fail维持，原公开时窗929.89秒T220,929.86与任务书940.00秒T218,554.19分别保留。真实早期两条rank-proof尚未生成的采样显式排除后24同身份完整、正式Mooncake失败0与严格物理HCA 882.91秒全部CQE0，独立4b4e9c38…。真实allocator原DP3严格时间重叠误差仅26.3微秒超出5ms，精确原相邻seam净0.3746ms及实际scheduler monotonic/log/clear证明逻辑区间独立、真实错误0（原严格false保留，独立27c9a6cf…）。真实RR 5条工具parser WARN均“invalid DeepSeek V4.1 parameter header”后恢复buffer，精确5/5 raw成功且无实际请求error，原raw无finish/工具/正文内容，无法证明语义完整，原runtime严格false保留，不能晋级。CPU真实quoted/fenced与ordinary token来源差异证据及quote-aware开关候选原全11064通过；另一新core仅对证明是真实未引用的malformed header明确返回错误，CPU原回归通过，但真实正式零错误仍须独立验收，保持paired原核心身份。

同原实际模型与2TiB共享配置、统一哈希策略和原请求体的第一臂Native C1280正式完成，原benchmark exit0、原独立评估/功耗完成，冻结14项协议全部通过；13,741成功、812宽限取消、0正式错、实际T173,716.08、平均TTFT12.87秒、TPOT105.17ms，SLO失败。物理共享池严格零失败、allocator通过、真实preempt/worker/router错误0，Graph全窗exact seam覆盖false/原5ms tolerance true、实际global eligible零fallback分列。真实中立适配器正式14,553条发送完全一致、13,741个raw成功request ID哈希一一精确匹配、全部8rank且每同一session key仅单rank。实际两次独立回放产生随机correlation UUID，Native原full与新matched key交集为0；相同哈希规则并不保证各原始会话逐一分配到相同物理rank。下一独立Dynamo同哈希臂已经按修复后聚合metadata v3真实启动，保留实际负载分布/共同源与时窗分析，不能把全部差值自动归因Dynamo组件。

Dynamo同哈希配对组第一次真实启动通过原功能/源/模型、2TiB与实际八rank适配器路由门禁；固定warmup末尾13,787 sent/13,595 return/192 in-flight，原客户端root请求ClientOSError导致ProfileAborted，900秒正式没有开始。原32,629,880字节实际raw完整保留，13,583 success记录、12错误，11条真实InvalidInferenceResultError（HTTP200仅metadata/empty/用量，无有效响应内容；实际对应HTTP200 adapter complete、响应611或614字节），最后1条根请求写入时连接关闭、无对应adapter handler记录。原failed receipt8a14d783…、完整物理及共享池记录、实际raw/route及源码证据独立保留。实际容器aiohttp3.14.5 web.run_app默认75秒入站keepalive，而原AgentX1.0.14 `AioHttpDefaults`客户端keepalive默认300秒且原计划未覆盖；该已证timer倒置与pre-handler复用关闭现象一致，缺乏历史TCP packet证据，不能宣称确定因果。后续只独立修正适配器入站keepalive大于300，保持原客户端/负载/请求体/路由/引擎不变，先实际CPU验证。原Native有效75秒适配器正式样本保留，若需要严格同timeout新对照须明示新配置。用户要求优先高价值探索，在修复研究期间启动独立旧vLLM0.33 sparse prompt/dense generated+正常完成最终块修正版真实完整生成功能gate；旧历史412k正式性能保留、不复测未通过完整生成KV的旧pin。

Dynamo适配器连接寿命最小候选实际D004同镜像aiohttp3.14.5、runc无GPU/隔离loopback独立测试，源码只增加web.run_app入站keepalive_timeout=600，实际客户端300秒，78.016/78.030秒空闲后原75秒配置8/8重连、新600秒8/8连接复用，32/32请求原字节/八rank/HTTP200/SSE完整终态全部一致，实际6/6 CPU检查（actual receipt d415b9d3…）。首次CPU测试误传源码目录后无ready，纠正独立测试路径，原失败保留。历史实际根请求TCP关闭因果仍无法由该CPU测试复现。新Dynamo同哈希retry2 plan92adc15…仅此入站超时修改，原正式冻结负载及真实功能身份保留，初轮无正式样本；有效Native原75秒控制作为历史同哈希策略对照保留。

旧vLLM0.33实际独立sparse-generated/final-save修正版完整功能gate实际40条，40/40物理rank/PUT/GET、external/local完整H、cold0及错误/CQE零，包括原旧非周期24条外部H−128全部恢复H。原原严格5/40→新35/40；38/40外部与来源local输出相同，2组原H1536真实跨实例首token差异及另外3组冷整段差异（全部首步38237/3676翻转）仍保留。真实原完整API25/28，Responses thinking普通与SSE语义、Chat ordinary NUL嵌套结构失败，独立双alias亦失败（unversioned404）；实际receipt a9661e6c…、raw165604fc…、API原summary09b41a0b…、manifest e4adbffd…。真实启动时FlashInfer autotune OOM fallback和默认tactic warning属初始化记录，未启动固定AgentX正式。新候选功能未全通过，不能将历史原C1280 412k性能视作修正版已达。后续择独立same-target重复/原raw prefix不同来源/冷同形数值路径与真实API修复，先保留当前最高价值对照顺序。

Dynamo同哈希600秒入站keepalive重试真实warmup14,174/14,174，原阶段0错误但原raw15条无有效内容InvalidInferenceResultError独立保留。真实正式完成13,542成功/689取消/0 formal client error，940秒固定14/14协议通过，T170,427.78、TTFT13.70秒、TPOT106.64ms，SLO失败。实际14,231条原发送与adapter route一致，13,542/13,542 raw成功ID精确join、rank/source真实完整。原runtime regex匹配5条真实frontend WARN“invalid DeepSeek V4.1 parameter header”后恢复buffer，5条均原始请求成功但无实际输出正文/工具/finish证据，因此strict runtime false保留。实际原shared formal pending仅因两preproof snapshot，独立严格post-proof当原实际failed keys0（a0f67181…），原pending保留。独立两臂同哈希策略配对 d87b69b0…、actual exact source/rank ccd4d09b…，T−1.89%、TTFT+6.44%、TPOT+1.40%，共同源坐标重权TTFT+6.34%/TPOT+1.59%，同时同源与同rank子集+5.66%/+1.66%；实际9,818共同distinct，min overlap12,858，session UUID hash交集0。两臂用户原输入输出组成接近但仍存在独立会话负载偏差，native入口75秒、Dynamo600秒，差值不全归因Dynamo。真实physical local92.47%→92.37%/external2.39%→2.27%、global eligible FULL两臂100%、target MFU10.35%→10.34%；Dynamo正式内实际preprocess平均0.1796秒、网络入站0.194ms，其影响小于模型/调度关键路径，但工具解析警告是实际质量风险。用户最新组件替换方向以真实功能和SLO结果决定，不为同策略比较重复已有效native正式；原四TP2当前C1097最佳配置的独立20路径完整生成KV补充门禁已实际启动，无C1097重复正式。

当前四TP2 224/1344、Mooncake eviction high watermark 0.90、Prefill load scale 1.50 的历史 C1097/C1098 自身边界和 T269,331.76 真实有效，新增独立完整生成KV门禁不需要重复原性能样本。原实际20/20功能case完成、严格0/20；8个原H1536的实际外部生成前缀完整，12个非周期末块恰少128 token，20/20来源GPU-local完整而外部与来源本地输出仅1/20同token，80次实际隔离请求rank/PUT/GET、失败与CQE计数全部通过（actual raw7d1ea020…、独立审计0008ca9c…）。较多原来源local实际输出为结构串，外部/冷为其他实际token。原性能保留，完整功能生产资格不通过。已冻结专门四TP2修正版，五份旧0.33 exact source（602d1aa3…）、no-SWA bounded replay、retention1024与密集生成检查点/自然结束最终块保存；其余224/1344、TP2 FlashInfer、2TiB RDMA、三项调度/路由参数、模型保持，真实四实例Compose及父manifest差异核对通过（manifest54df3569…、compose1d899dd8…）。TP2实际源布局/复制stripe及shard CPU审计35/35、108 geometry场景独立通过，原历史功能失败保留。新修正版实际门禁独立启动，待真实20项严格和物理验收后才判断性能资格。

四TP2修正版实际20/20功能路径的真实外部/local H完整，非周期原12末生成块H−128均恢复为H，80/80隔离rank、PUT/GET/实际RDMA、失败与CQE计数通过（raw42d1333d…、独立cdc1483f…）。原严格0/20→8/20，外部与来源local输出1/20→9/20，原结构token异常消失，12组剩余差异均从首token在3676/38237翻转。新配置完整资格仍失败，未执行正式性能。独立同形诊断实际两组选例各unarmed/armed18路径、72/72实际物理路径通过，56对43 exact；同rank冷重复4组及同rank同salt本地H1664重复1组真实首token翻转，实际数值不稳定不依赖所有外部物理传输（raw64d3e919…，独立678847d3…）。实际byte observer的540 replica、64PUT、12GET记录合计4984 segment全部被错误guard拒绝，覆盖0（actualfd9eb4af…），25份原hash文件与PCI proof留存；不能由此推断byte相同。旧CUDA13.0.96实际88B结构输入reserved全0，输出合法reserved[0…7]均非零，独立单卡tiny allocation中实际type2/device0/匹配指针、真实256B D2H均通过。由此更正观测器的reserved输入/输出语义，原失败留存，若后续仍需字节对比则另做诊断，不覆盖原真实输出结果。
 
Conditional 1P3D当前实际P24576 C932旧边界达标，P32768两个正式失败后选择D端独立异步KV加载上限24。真实旧镜像五模块PR65319 backport CPU baseline103/patch111/observer111生命周期检查通过；独立新manifest33de3865…及composeb4c1b136…逐字段核对实际父7ba7cff7…，仅D端新增max_num_inflight_kv_loads=24与五模块挂载，原P/D及2TiB不变。实际零GPU五模块import通过，纯CLI无平台时失败并在空闲单GPU仅参数解析8/8通过，实际模型和完整容量门禁需额外验证。先独立短容量三D及原真实P→D/generated→P/readback/bypass、真实cap/early-load/lease/allocator和HCA/zero failure，之后按同固定C932原协议进入正式。若短门禁未触发cap则单列未观察，不以假设替代真实调度证据。

D24 首轮短容量诊断实际696条仅D定向hold均HTTP400，原前端Remote prefill误用D ID，另120条P+D双定向burst全部成功，故该轮保留无效诊断记录。独立双定向重试实际816/816成功、三D各272条、原完整P→D/生成回读与物理计数通过，实际保守完整时间区间中的cap分支各13/14/11次，短门禁未暴露满slot时提前加载。正式C932实际暖机10,318条、固定900秒+40秒报告19,152成功/275宽限取消/0正式错误；14项冻结协议、路由、Decode生成回读、资源、Graph、MFU通过。T267,293.32、TTFT9.383s、TPOT30.872ms，相比原C932 T262,803.42增1.708%，实际D等待开始23.96/19.35/21.12降为1.28/1.52/1.08秒，cap事件643/614/585及满slot提前加载2290/2309/2103，P峰KV62.15%降至23.70%。实际机制有效，吞吐尚未提升10%。原预热raw6条InvalidInferenceResultError单列。

同实际D24部署C1026固定正式18,669成功/391宽限取消/0正式错误，14项协议、路由、生成回读通过，T260,752.77、TTFT13.699s、TPOT31.676ms，平均TTFT超标。P等待44.36增至120.24、峰KV23.70%增至47.96%，D等待开始仍为0.56/0.08/0.76秒。真实路由分层C932至C1026本地直达TTFT 11.61至11.50秒，非本地6.99至16.10秒，非本地路径解释主要时延增量。实际C932通过、C1026超标，C946独立正式已入队，待相邻点闭合，仍无达到10%边界提升的实证。原C1026预热raw8条InvalidInferenceResultError保留。

对五个原实际正式点重新读取冻结原scheduler/model shapes及真实1214 config，逐字段复现旧MFU后按40层target（排除末尾3个DSpark条目）修正，同原29个30秒共同区间、全部八卡及独立角色/实例。FP8 reference observed mean：四TP2 C1097 9.55578%→9.32539%，1P3D C932 9.28430%→9.05784%，两TP4 C576 5.33174%→5.20448%，D24 C932 9.27985%→9.05242%，D24 C1026 9.15841%→8.93391%。全角色FP8/FP4分布及原SHA冻结。修正后固定工作量计算参考四TP2 C1097全机2.888M TPGS、最紧实例2.856M；D24 C932全机2.953M、P角色2.201M。该参考不含通信/访存/队列/非矩阵/DSpark，不作为实际可达上限。

用户明确将DEP8 C1280固定900秒约510,000 TPGS作为追赶目标，优先解决禁用近似SWA后真实生成KV正确性、Decode调度与速度。D24 C946按新指令在正式开始约135秒后主动终止，原38,322,403字节部分profile、原log、配置及退出证据保全，未形成有效性能样本；D24 932达标/1026超标的真实开边界独立保留。

同v036正确功能引擎的Native内部load-aware DP候选带中性HTTP适配器，实际8×64无rank固定门禁、112GiB/2TiB及物理专家分片通过。原warmup最终2,471记录，其中2条HTTP200 931字节仅元数据，另1根请求实际HTTP502，由独立X-Request-ID SHA关联适配器ClientOSError，约4.03ms、350,698请求字节已传、无状态/响应字节。原正式900秒未开始。真实上游失败机制待独立直接路径证伪；无重复有效性能点。新Direct native候选保持同实际模型/引擎/资源/trace/seed，原AgentX wire仅目的端口8000至6100，与物理metrics共用6100；实际无适配器，无Dynamo。前置8个并行无rank请求均64输出，各物理rank实际成功counter恰+1、全部8rank覆盖，固定2TiB与112GiB几何通过。单物理端点采集版本6项CPU正负测试通过，直接路径独立900秒正式待验收。

原生直接路径首轮实际预热10,375条原始记录（20 metadata-only错误及1根ClientOSError→ClientConnectionResetError），无900秒正式。真实Rust启动args-json确认HTTP空闲超时5秒，实际客户端连接复用300秒；精确实际vLLM环境与Python bridge CPU解析5→600，仅HTTP timeout变化。实际目标镜像无GPU同真实native Rust binary a846e565、8并发、350,080B请求、实际空闲6.252/6.256s，旧5秒8/8重连、新600秒8/8复用，实际HTTP404预期语义一致，原根连接重置的精确TCP原因未直接测到。实际第二轮运行Rust进程参数600、八rank直接自动请求成功各+1、同112GiB/2TiB几何全部通过。

原生直连600第二轮固定预热14,174/14,174 phase错误0，原raw12条metadata-only错误单列。真实900秒+40秒17,848成功/549宽限取消/0正式阶段错误；原聚合通过、独立冻结14项协议通过、运行时/allocator/物理八rank/全局eligible FULL/共享正式窗口通过。固定T236,515.04、TTFT19.155秒、TPOT64.429ms，SLO超标。实际相对Dynamo RR固定218,554.19增加8.218%，TTFT减少14.58%、TPOT减少6.99%，两臂同真实内部DP负载感知但前端/请求历史与会话独立差异保留。实际warmup成功连接复用11281/14162=79.66%，正式17755/17848=99.48%，旧无效直接轮实际6818/10354=65.85%。原生正式本地缓存28.476%、外部66.494%、合计94.970%；实际八rank均衡，近全窗物理16,563完成，rank2006–2114，实际各rank平均running101.50/192、waiting36.47；物理18,397记录queue14.28s、prefill4.84s，target40 MFU13.438%。用户510,000 TPGS目标目前达到46.38%；固定当前请求构成/AL/步频的条件计算需要40.94请求/s和有效Decode序列约129/步（当前约60），实际可达待实测。

新原生缓存事件路由Rust v2 CPU197/197、实际目标镜像ldd和dry-run supported通过。准确实际源码发现Python-supervised HTTP路径原仅gRPC分配private KV event addresses，故v3额外最小opt-in bridge，真实目标CPU6/6。新独立完整功能门禁依次验证原API/模型/图文、完整短/生成跨rank KV、实际输出/同形、真实各rank缓存owner与reset后重发布，不将合成CPU或旧v2当正式结果。原PD C946主动取消后原runner stale active阻止独立门禁；保全旧state、原queue不变、实际原raw SHA完全相同，只将唯一用户已取消job记cancelled并清空active，无正式case创建；同冻结新候选恢复实际启动。

原生缓存事件路由v3已完成独立实机完整功能门禁。实际终态receipt70bb20fa…、生成KV raw83a49ad2…、原始Docker日志2c2ec1f6…、独立route audit9721bc5e…，本地原日志重算字节完全一致并额外核验822a1f36…。全部原API、Day0图像、模型质量、共享KV、24项非周期检查点、usage、全rank Graph及实际route owner/reset均PASS。八个不同salt的实际生成前缀在各源rank写172 keys，共1376 keys；每条后续无pin请求由实际物理counter证明命中原owner，GPU本地各1536 tokens、外部0、GET0、失败0，实际usage吻合、8个greedy输出与独立冷请求一致。reset后的8个独立pinned发布控制实际均通过，每rank clear正好+1，gaps/invalid/stale均0，随后同prefix无pin请求实际本地0、external1536、GET44、原始token一致。物理112GiB及fresh 2TiB仍固定。后续新独立C1280正式plan e03bd047…绑定前一有效direct600 anchor及本次完整门禁，actual assets dcffb9d2…，同真实AgentX wire/900+40/保持HTTP600，正式关闭逐请求路由日志，仅记录每rank累计事件；预计的缓存提示与实际物理命中必须独立审计。当前正式性能尚待实测，不能由功能门禁推断达标。用户当前明确DEP8约510k为追赶目标，PD C946已主动终止，无有效结果，继续不恢复该PD任务。

原生事件路由正式首次未进入预热：真实两个8rank事件批次与一个mode行已存在，但controller在去除ANSI前搜索group_keys=导致0条有效rank摘要。原实际终态19fc6870…、原错误JSON7328202e…、实际两完整source SHA c887f1fb/035c4438保全。修正仅把ANSI归一化移到匹配前，实际完整原日志两臂旧0/新16条、八rank覆盖，同样严格拒绝缺rank、重复mode、额外逐请求路由和错字段，CPU收据284014d6…。新实际a2独立计划baccdc65…、controller028be63c…和固定原wire，启动实际16条八rank摘要通过。

第二次原生事件感知C1280固定正式900+40实际终态通过原聚合、独立14/14固定协议、完整运行时、零正式请求错误、物理8rank/共享2TiB/全局eligible FULL；原allocator严格时间缝隙判定单列；13057成功，原14174条预热及20条metadata-only raw独立保全。固定T160165.80、TTFT11.642s、TPOT117.011ms，SLO均值超标；相对Direct600 T236515.04低32.28%、TTFT改善39.22%、TPOT恶化81.61%。真实物理GPU-local87.6157%、external6.9805%、合计94.5962%；不同独立会话/完成构成。原实际MODEL 8.941→4.649步/GPU-s，每步1841→2634行，真实FULL95.84→68.62%、peer NONE1.65→19.58%，目标40层参考MFU13.438→9.982%。平均每rank running101.50→136.39、waiting36.47→16.69，物理queue14.28→8.484s、prefill4.844→3.123s，未缓存输入/完成请求量5095.6→5185.8。真实改善缓存局部性与请求进入延迟，同时混合执行成本上升，目标输出节拍下降；该路由不晋级。

原正式独立完整event审核使用真实带Docker纳秒原日志SHA06dcc2…，v1/ac85505c和v2/e16246e7均通过。每rank90实际桶、共同890s，零gaps/invalid/clear/stale，6,009,028 stored/5,748,083 removal，13684/13684实际有hint的admission，估计selected/best=98.75%、1570 missed-best、最大936361个当前key低于1.1M；估计hint与真实物理本地命中独立统计。四个stale仅postformal 06:13:22，与正式发送隔离。真实完整样本验收阐明路由正确性不能替代性能SLO。现启动ret8192+精确checkpoint decoder trim独立实际门禁，完整物理SWA group/短缓存保真与四组长生成功能、同形原始输出验证，再决定正式；旧近似回放性能锚点仍保留历史独立证据。

原allocator严格audit因DP0实际Docker wall seam overlap5.887719ms超过5ms，原false保留。独立原始日志及实际scheduler源码重算d06e3743…，全部相交bin 2,808,584 attempts/0 failed，原始日志无任何立即KSEO_KV_ALLOCATE_FAILED marker，实际counter按monotonic emit后clear；不改变原时间阈值或声称严格原审计通过。

ret8192精确checkpoint trim首轮真实启动在mixed FlashInfer warmup16行报几何guard，a1 receipt ea8f87bc…、完整worker5a9ee47f…/Docker fcd0060b…保全，无API/正式。源码明确MLAAttentionSpec的dcp_sharded=True是能力标志，实际DCP world1有效span仍为block_size。新独立a2仅使用effective block span/DCP1检查并记录真实group字段，不改其他依赖证明。实机八rank10group完全一致、本地独立b25ca297…，8个SWA effective32/cacheable/replay0/window128/extra0、full128 cacheable及circular8 scratch非cacheable。全部原API/Day0/原始质量/共享生成KV/非周期检查点/usage/长上下文/Graph通过，receipt24c5a71b…，长raw5bc6740f…、实际Docker62ffba87…原audit b32a5f6e字节一致。4个真实H8192/16384周期、生成16384/16640，5路径各严格greedy合格，真实20调度marker精确，source/cold各裁剪5651行，关闭裁剪冷对照0。跨实例local/external logits全部一致，trim-cold vs no-trim 3/4 logits完全一致，H8192所有8 greedy及top5 token IDs相同但selected max |Δlogprob|.03865248、common top5 max.28588557；保留真实数值差，原严格greedy/物理门禁仍通过。真实3个请求功能窗实际RDMA读写/数据计数正、两个HCA四类CQE均为0、真实2TiB provider，独立2856128e…。新正式同direct600直连锚点、联合ret8192+精确裁剪，不引入近似SWA。

实际ret8192 C1280正式900+40完成，固定14/14协议、19033成功、0正式请求错误，原预热14174条其中19 metadata-only raw单列。固定T252806.55、TTFT17.597s、TPOT57.652ms、output1878.10/GPU，SLO超标。相对真实direct600 T+6.888%, TTFT−8.13%, TPOT−10.52%, output+7.62%，未达10%/510k和固定SLO。实际 MODEL tail/all=73.16%，20/20每步层行代理−17.66%，步频8.9409→10.2346/GPU-s (+14.47%)，all rows/s+8.86%，tail−20.36%，target40实形逻辑参考MFU13.438→12.701%，减少计算工作及吞吐改善同时存在。实际 local32.588%/external62.296%/combined94.884%、AL3.26098，actual FULL95.972%且eligible100%，实际proposal/s+7.20%。独立83fd03eb；固定共同source13207/min count17523，实际N/O构成相同、共同ISL/OSL重权TTFT−8.12%, TPOT−10.48%, E2E−8.74% (b78adce0)，受成功cohort限制。精确裁剪的真实收益成立，但不晋级未通过SLO和10%目标。当前最优真实正确DEP8 C1280观察样本保持独立；后续更大Decode优化继续。

已准备旧高速O6实机独立保真候选，真实旧镜像dca61…、vLLM module0.33.0rc1.dev806+ga2bcb5657.d20261105 / distribution同+.cu134。真实22源码+实际前端和7路由/tokenizer源独立提取，CPU四源码noSWA/sparse1024 dense committed生成+final-save实机stock/default/enabled均通过，真实CLI纯parse noSWA/ret1024/DSpark5标准通过。旧文本Rust入口首个独立短raw gate采用同真实112GiB/2TiB及16+24原始token、source/target-local/cold、最多2同目标对照，不具备完整API/正式资格。旧历史~521k fixed为近似回放文本且无共享路径，真实保真性能不能从旧锚点直接推断。新版更小schedule cap16384候选同时已CPU-only独立冻结，保留原65536 batch/Graph/DSpark/真实共享/直连600，待实际短功能及固定正式决定。

旧 O6 实际 noSWA/sparse1024/dense committed generated 与 final-save 原始门禁40项全部完成，39/40严格输出通过。真实外部、源本地、目标本地全部H一致，两个HCA请求窗四类CQE均0。唯一 H1536 original-1-rank4 的三条warm读取和重复读取为[223,4157,67,25,439,21,72,30830]，冷重算及其重复为[3676]×8。实际完整原raw f128b210b…、终态46d35872…；旧引擎未获完整生产资格。独立候选对生成来源和prefill来源做同引擎cap1536、真实两轮18路径对照，终态d5e821a8…、raw1ccec931…、audit a6ed244d…；14/18原物理门禁通过，两个HCA实际请求窗四类CQE仍0。生成来源的6条实际跨实例/本地读取逐8 token及首步top5 logprobs精确一致，却与两条同目标冷重算不同，实际调度日志均验证terminal prompt query19行、后步6行。Prefill producer输入恰H1536且输出1，四条路径仅外部H1408或1408外部+128本地，未达到全H；该probe构造需H+1输入才能证明边界。保持原strict失败；后续以独立同目标H+1和实际GPU源PUT/GET/逻辑层有效字节证据定位生成态与prefill数值差异，不能由物理传输通过推断所有生成路径正确。旧实际Python renderer独立无GPU目标镜像真实1214 token ID 10/10及1,282 ordinary新增token拼写全部通过，完整API/视觉/缓存使用及正式仍待实际。旧 O6 真实CUDA13040实际已加载 libcudart a77eeb71…，C++ header实际 sizeof88/align8/leading offsets0,4,8,16，reserved区32起56B；单空闲GPU仅512B tiny allocation证实base+64/+128/+256四指针真实属性和D2H精确，opaque tail非零37/39/37/37，不能要求SDK返回后保留区全0。实际小例6010363f…、实际源码/ABI a01ff6ab…、实际13 个 attention/FP8/DSpark源摘要 b60723aa…保留。

同 v036 16K scheduled token cap 独立完整功能首轮，max-num-batched-tokens=65536 与Graph/DSpark/112GiB×8/真实2TiB不变。实际启动及API28通过后，Day0 admission 因候选 clone 的目录0700、容器UID65534不可访问而退出3，实机原 receipt32daa7f9…，原ASGI日志bf3056f5…保留，无有效正式。实际原镜像 noGPU/UID65534 独立复现ModuleNotFoundError，只有专属目录改0755，原三个文件 SHA 完全不变，实际 import/factory 6 routes通过。固定同一模型/runtime及原编译父点，独立attempt2重启完整功能；未完成的有效性/性能待真实结果。后续部署复制候选专用非root服务资产时，核对实际bind mount身份和目录/文件可访问性，不将载入失败归因给调度参数。

16K调度上限第二轮真实完整功能通过，receipt70b9877a…，原API与Day0、模型质量、原共享16+divergent/concurrent、非周期24（strict cold16/24与原同形证据保留）、usage及全rank观察均满足原门禁。独立真实物理RDMA正读写，原请求窗两HCA四CQE均0。随后同Direct600父点C1280正式900+40，原聚合及独立固定14/14全部通过，12,566成功、767宽限取消、0正式阶段错误，原14,174预热中23 metadata-only原始错误单列；正式grace实际取消credit超时日志保留。固定T154,187.50、TTFT21.002s、TPOT110.604ms、Output1043.06/GPU，SLO均超标。相对真实Direct600 T−34.81%、RPS−29.59%、平均每成功请求token−7.41%。全MODEL步8.941→6.004/GPU-s，平均每步行+6.58%，local prefill步占比2.515%→12.322%，真实全部rank FULL95.84→73.12%，全局eligible FULL31312/31312，原whole exact计时覆盖false、既定5ms seams容差true。实际allocator/runtime/shared正式窗通过。物理proposal−33.96%、队列+34.27%到19.17s、prefill时间−58.65%，AL3.213，目标40层实际估算FP8 MFU13.438→9.642%。共同真实source 9679种/min-frequency12344，平均请求实际token无量级差，47共同ISL/OSL联合桶重权TTFT+10.61%、TPOT+72.04%、E2E+56.43%。限制总调度行数会增加跨DP混合迭代的频率，原巨大混合步的局部耗时收益不足覆盖重复执行的开销。本实际候选不晋级，保留一次有效样本。当前真实保真DEP8中ret8192精确裁剪C1280 252806.55领先，已冻结直属C768边界探测，同真实功能门禁、模型、缓存、HTTP600和AgentX，不改变调度参数与固定窗口。

旧Mega H+1来源短诊断实际18/18物理、14个reader终端同形，两个replicate观察开/关时同角色7对greedy与首步top5 logprobs都相同。generated来源跨实例、源本地、目标本地六次[223,4157,67,25,439,21,72,30830]，prefill来源六次及cold两次[3676]×8，strict仍未通过。真实RDMA请求窗两HCA四CQE增量0。原receipt cc5a1247…、raw d6dce754…、原12个实际GPU字节/布局文件tar ae16842c…。真实源PUT前后172/76唯一逻辑坐标都status0且SHA一致。独立源GPU相同PCI比较两来源实际GET请求的44共同逻辑坐标，8有效span逐字节同SHA、36实际有效层span差异、0 padding-only/ambiguous/missing，最早边界1024（generated开始1041），layer0 SWA保持、后续SWA/压缩和indexer语义字节差异。源计算形成的实际缓存内容已经不同。独立源对照eada61ec…。真实旧receiver线程在非owner设备上下文查询 `cudaPointerGetAttributes` 的 `devicePointer` 与输入地址不符，88 GET探针均主动拒绝，原字节传输audit false保留，不能认作实际RDMA传输篡改或证明全部GET字节相等。后续严格切换已确认owner设备并重新查询type/device/pointer/hostnull/PCI，读取当前地址后恢复调用线程原设备，需独立证据及空闲GPU验证，不能取消pointer guard。

真实旧FlashInfer MLA sparse 后端的独立SM103一可见GPU纯CPU解析18/18通过（实际旧source identity、plain FP8允许且packed拒绝、same noSWA/ret1024/batch65536/scheduled1536/DSpark5），cdefaba9…。随后实际新候选完整启动/autotune，八卡预算112GiB均合格，实际每rank注册120258983936B/645277 blocks，与Mega预算相同但不同物理布局。目标/草稿专家分割48/384及16/128全部完整，八rank/NUMA实际证明通过。旧Mega预期的8个SWA组与旧FlashInfer实际4个参与共享SWA组不同，实际8 rank统一 prefix chunks [32,32,32,32,128]，engine 全组含scratch8 [32,32,32,32,128,8]，原几何guard主动停止，未执行raw或正式。真实receipt7a93ccb4…、原worker cac46d35…、Docker dd487fe0…独立保存。真实安装 planner 三源码31027960…复核新的plain FP8 page size/layout/分组，独立保真验证后才能开展短质量gate。当前先执行已资格的ret8192 C768自身边界，并继续CPU定位旧分组语义，不能将几何guard失败等同真实输出质量失败。

ret8192精确裁剪配置真实自身C768固定900+40秒完成15,925成功、146宽限取消、0正式阶段错误，14/14固定工作负载协议。独立原始记录T226,016.92、TTFT11.570329s超标、TPOT25.705191ms达标。原始功耗适配器因collector遗漏显式并发参数而将expected_window固定C1280，实际采集窗口始终为C768。原始失败回执ba82dc41…、原始trace/profile/功耗manifest及全部采样不动。实际2025次scrape中7次ConnectionError都在DCGM初始7秒，随后2018次HTTP200每次8卡，正式窗口覆盖完整。独立离线只修订功耗包装元数据中的预期并发并重新调用冻结SRT覆盖校验及原适配器、raw evaluator、同配置点比较、独立功耗评估，四项exit0，恢复回执14ff795f…、原样本保持SHA相同、功耗612.841 W/卡和总4.60857 MJ。后续自己的并发遍历controller明确将实际plan.concurrency传至原collector `--concurrency`，不重复有效900秒请求。原始失败与恢复审计分别保留。

C768实际物理共享池/正式RDMA、allocator及固定runtime通过。相对同配置C1280 T为89.403%、输出95.837%、物理排队7.5005s、prefill3.9606s、真实模型步频18.128/rank-s（C1280 10.235），真实每步808.8行、保留tail比例73.55%、整体FULL98.061%、target40逻辑FP8参考MFU10.505%。实际全rank完整窗口独立调度审计5611b6eb…，130,045步中prefill_defer_steps128,188（98.572%）、有等待129,984（99.953%）、waiting cadence deferred127,065个事件、running prefill deferred303,782个事件、容量受限487步（0.3745%）、真实4,218,308次KV allocator尝试/0失败。现有cadence96在实际步频条件下对应5.30s间隔，cadence48的2.65s是条件估计，真实收益需独立实测。下一自身边界C512，另独立cadence48同C768候选完整功能与实际正式门禁，不能以推算晋级。

旧O6 FlashInfer第二次完整模型启动取得真实八rank prefix groups [32,32,32,32,128]、engine group包含第六scratch8、实际backend全8。新增按层观测在connector实际只收到5个prefix参与group，其四组SWA实际11/11/11/10层、每页16384字节、group总页180224/180224/180224/163840，full8层实际186368，八rank一致。当前guard原错误地要求connector观察含第六scratch，所有rank complete_group_shape false，真实回执83b9ed03…、完整原worker.out 82e4de10…，本轮尚未执行raw质量。独立用实际engine源与日志证明scratch独立不参与共享，并保持实际完整逐层页、逻辑和注册容量检查。当前先执行ret8192 C512真实边界，同时修正旧诊断观察位置，保留前两轮失败及用户510k目标，全程Codex自主优化。

保真ret8192 C512真实正式通过SLO：12,683成功、86宽限取消、0正式阶段错误、14/14固定协议，独立证据91fc1509…、实际原始回执3f9aa774…，原功耗预期并发实际进程512并真实验证通过。固定Total TPGS176392.49、TTFT9.56746s、TPOT18.64875ms、输出1488.86/GPU-s，功耗580.687W/卡、总4.36677MJ。原正式物理共享及运行时/allocator通过，全局eligible FULL100%、整体FULL98.495%，真实MODEL22.492步/rank-s、每步518.18行、物理queue5.998s/prefill3.516s、本地57.44%、目标40逻辑FP8 MFU8.366%。C512 PASS/C768 FAIL建立自身边界；以真实TTFT线性插值约567.29选择C568独立测试，实测后再缩短区间。实际C512 scheduler160,667步，defer158,778=98.824%、有等待159,681=99.386%、容量受限197=.123%、3,409,998次alloc/0错误。三实测点每步518/809/1751行与44.46/55.16/97.71ms，用户510k目标条件预算保持C1280 proposal密度/AL需要18.51步/s，等效约757行/步仅是描述性拟合，保持Decode376.55行条件Prefill行需下降72.4%，不得作为已达性能或可达上限。

旧O6 FlashInfer第三轮实际完整engine/connector结构门禁全部8rank×10通过（6完整组与5共享组分别观测），真实18/18物理路径和14个reader终端同形，30/30实际调度marker，真实请求窗两HCA四CQE0。Raw2c3d2fcf…、receipt d492c3f0…、独立对比9de49424…。同一原始合成fixture两次replicate，FlashInfer generated六读均3676×8、prefill六读及cold两读均38237×8，角色内logits逐项相同，角色间greedy仍失败。原Mega同fixture生成223结构输出与prefill/cold3676差异，变更实际后端改变数值分歧而未消除来源差异。真实old/new Engram源显示stateless history gather/fill逻辑相同且最早源有效差异从层1开始（层0 SWA相同，Engram位于层1/14）；真实old/new MHC split计算wrapper及mega_mhc等价。新的独立只读history+actual Graph观察记录真实位置/3-lookback/原生hash独立重执行以及FULL等实际形状条件，保持原Mega noSWA/2TiB/112GiB及强制fixture。只根据实际观察再选择更窄的MHC控制；不将后端变更或物理传输正确当作模型输出验收通过。

同保真ret8192 C568固定正式真实13,144成功、104宽限取消、0正式阶段错误，独立14/14协议、原功耗、共享/运行时及allocator通过。固定 T189289.47、TTFT10.242573s超标、TPOT20.791886ms通过；相对C512 T+7.31%，RPS+3.635%、每成功token+3.548%，输出几乎不变；真实MODEL21.653步/GPU-s、560.05行/步、物理queue6.485s/prefill3.693s、GPU本地55.41%、整体FULL98.36%/global eligible100%、target40逻辑参考MFU8.743%。原正式raw保留，不重复。自身真实区间C512达标/C568超标，下一独立C548来自两点TTFT线性插值547.879，仅作为真实验证选点。旧Mega独立history+Graph诊断实际目标CPU九项通过，绑定源清单与实际旧版本，开始同原合成fixture、真实模型/2TiB物理短诊断。后续在该实际证据和cad48有效门禁上继续优化，不因历史旧近似回放高吞吐而取消等价输出验收。

旧Mega history v3真实诊断收据101294c9…、raw f10122cb…、历史独立审计79e8a068…、真实97条观察无error，18/18物理，armed/unarmed的greedy与首步logprob相同，原strict质量仍失败。1536个producer最新实际token/lookback历史全canonical、原生stateless hash独立复算无位置差异，六个warm与两old cold同形reader 19行suffix实际hash同源。生成producer实际一轮PIECEWISE1536及86轮FULL padded6，首层mhc_stream真实存在，按旧实际源码条件86轮符合MHC overlap；prefill两轮PIECEWISE1536/6，符合次数0。单独真实源选择分歧与FULL side-stream路径有关联，后续仅显式禁用MHC overlap保留原SWA/attention/Graph/模型/缓存与同一fixture，先实际目标无GPU导入和synthetic CPU谓词检查通过，再由实际八rank stock_supported/selected及真实短输出和物理路径验收验证。仍没有保真性能晋级结论。

旧Mega MHC单变量实际第二轮短诊断（receipt 8a72811a…、raw 22786406…、独立原history archive重算7bad724c…）真实18/18物理、14/14 reader形状，仍有86次FULL padded6与一次PIECEWISE1536，实际首层stream=False及overlap0。所有14读输出由先前不同来源的223结构串/3676×8变为统一3676×8。生成首步选中logprob −2.1114516，prefill/cold −2.1500552，差0.0386036；第五候选token也不同，保留严格完整首步logprob不相等。首次启动观察器因实际Worker_DP/EP而误用EngineCore日志正则，未发raw，原失败及8真实rank证明保留。

单独常规调度40项完整复测仅31/40严格greedy通过（原stock旧39/40）。全部40项实际完整生成写入、跨rank和双local暖读通过，三条暖读原始token完全一致，实际RDMA读写正且两HCA四类CQE增量0，剩余9项仅完整独立cold输出差异：original-1-rank7及8/8 H1664。旧varied rank4已修复；H1664暖读38237×8、cold3676×8。实际raw e16d120d…，receipt a7b4352d…。因此继续按具体历史、实际调度形状和输出分别诊断，旧Python完整API及正式性能仍待后续真实正确性。保留历史旧近似吞吐和所有失败，不依据单一个案将新修正晋级。

针对当前已资格v036 ret8192精确裁剪自身实测C512/C568/C768均出现超过98% prefill defer step、容量受限占比不超过0.375%，独立调度候选将prefill interval96改为48，保持原模型、Graph、实际2TiB/112GiB、相同精确裁剪源。实机完整功能门禁先行，仍须满足API/vision/usage、严格共享cache、长冷暖同形及实际Graph观察；待通过才可同实际C768固定AgentX 900+40正式验证，原C768 TTFT11.570秒/TPOT25.705ms有效失败及功耗修复证据保留。

旧no-overlap两组同形来源复测真实完成：H1664全部八rank 72/72物理、56/56 reader同形、120/120原子调度marker，H1536 rank7 9/9物理、7/7 reader同形、15/15 marker。全部9项在同实际reader tail仍稳定 generated-origin三暖读38237×8，prefill-origin三暖读及cold3676×8，首步logprob不等。H1664 receipt afd5160c…/raw c51e87bf…/audit d9188921…；H1536 receipt de6b5af2…/raw d2e97687…/audit06c7ed9c…。物理读写正常、两HCA四CQE增量0，原31/40严格失败不可晋级。新独立串行overlap使用实际stock eligibility和split算术，原TF32 GEMM及stats在caller stream执行、保留真实side-stream依赖；实际目标旧镜像8/8无GPU源/条件门禁通过（29ac3836…），实际模型诊断继续。

实际旧与v036 vendored DeepGEMM版本2.8.1/2.9.4，GPU独立同输入合成MHC数值对照真实两臂4种方法×4形状6/16/19/1664完整eager，9项同输入hash及44个输出hash全部跨镜像精确相同（old a10639eb…、v036 d186e9ae…、独立audit a9d77a93…）。rounded16及固定4的prenorm首次6行跨形状精确；实际unrounded80→5产生FP32差异，Mega MHC大形状若干FP32系数微差，但残差和BF16层输入精确，两个镜像差异结论相同。旧独立Mega API显式CUDA capture在M6/16/19触发内部stream capture断言，原尝试记录保留；只在eager两臂称全执行。该合成证据不能替代实际模型输出，不支持仅整体替换DeepGEMM来解决当前来源差异。

ret8192间隔48完整实机功能门禁实际7/7及observer通过（receipt12df73d0…），原共享与非周期生成KV实际raw同此前资格、长上下文同形4/4通过。C768正式实际13:24:01.135Z→13:39:01.156Z，940.001670秒固定出口，16078成功/179宽限取消/0正式请求错误，14/14协议，T224854.76196、TTFT8.153596秒、TPOT27.973485ms、输出1749.8873，实际SLO PASS。相对同C768间隔96 T−0.514%、TTFT−29.53%、TPOT+8.82%、输出−2.78%，真实物理queue7.5005→4.870s、prefill3.9606→3.188s，MODEL步频18.128→14.573、每步808.83→1000.76行，整体FULL98.061→96.964%、全局eligible FULL100%，target40参考MFU10.505→10.410%。实际完整调度103930步、defer101502=97.664%、容量246=.237%、mean waiting4.180 vs5.492、4,162,867次allocator/0失效。实际平均593.969W/GPU、原功耗11/11及独立请求19/19通过。原离线比较器错误地硬要求父C1280，实际是同C768不同cadence；原失败回执和raw完整保留，独立离线修复430aea7e、recovered bcf4847a及24项物理/Graph/allocator/运行/功耗等独立证据通过，无GPU重测。新配置C*≥768，原间隔96自身C568超标，继续真正自身边界而不拼接历史点；C896计划只改并发及运行身份已冻结，结果仍待实际采样。用户明确的DEP8 510k目标仍未达到，优先推进旧exact来源修复、实际C896。

cad48 C768与cad96 C768实际共同source坐标13,141种、min-count15,472条，覆盖两组96.23%/97.16%，共同输入输出token均值比1.000000684；共同ISL/OSL51桶重权TTFT11.558→8.161s（−29.39%），TPOT25.660→28.025ms（+9.22%），E2E+0.438%。真实结果确认短cadence的排队时延收益，支持继续C896自身边界。真实H1536 rank4串行MHC对照 receipt e7b9dfba…、raw6e543795…、history7b403f2c…，8 rank stock overlap与serial标记真实、18/18物理、真实FULL小形状和canonical history保留，生成暖读仍223结构串，Prefill/cold均3676×8，完整首步logprob角色内与原stock逐项相同，严格失败；单纯串行side-stream不构成该错误的充分修复。H1664串行候选保留，当前优先实际cad48 C896（实际新启动，待固定900+40与独立资格），并准备仅统一非融合MHC算术路径的独立功能诊断。

同一保真ret8192 cadence48配置自身C896实际正式通过SLO。真实预热9,920/9,920完成、0错误；实际正式14:20:13.929Z→14:35:13.954Z，固定940.002599秒、17,771成功/312宽限取消/0正式错误，14/14协议全部通过，独立固定报告6e521fbe…；原比较器与同配置父C768身份正确、原offline evaluator的independent/public/power均exit0（原公开统计929.92982秒，另有实际固定940.002599秒口径）。独立固定T239,567.82924、TTFT9.156959s、TPOT34.085819ms、Output1829.8920、P90 interactivity7.72051，八卡总吞吐1,916,542.63。实际24/24采集、全八rank运行/allocator/共享RDMA及Graph全部通过，原功耗11项量一致，独立完整证据保留。相对C768固定并发+16.67%、T+6.543%、Output+4.572%、完成率+10.53%、每成功请求总tokens−3.607%；真实MODEL步频14.573→12.979/rank-s，全行/步1000.76→1261.88，物理queue4.870→5.609s，local43.76%、external51.21%、AL3.283、目标40逻辑FP8参考11.69%。实际92,629个完整scheduler步，defer90,244=97.425%、capacity-bound434=.469%、waiting99.752%、每步waiting4.979，4,433,157 alloc尝试/0失败。实际共同source 9,662种/min-frequency11,791，token均值比0.999999576；共同49 ISL/OSL桶重权TTFT8.153→9.200s（+12.83%）、TPOT27.954→34.058ms（+21.84%）。当前真实C*下界896，未获自身相邻超标点；C1024候选已冻结，固定既有真实C768 anchor、同cadence48模型、相同900+40/2TiB/112GiB/DSpark5，只变并发及独立部署身份，等待实际验证。C896原请求不重复。

旧MHC串行实际严重来源分歧保留后，独立统一非融合MHC路径候选实机目标CPU导入/分派21/21通过（48df34ec…），同旧Mega TP1/EP8、noSWA/sparse生成保存、2TiB物理池、相同fixture，真实H1664 72路径门禁已单独启动。固定仍要求实际跨rank/local/cold及等形生成输出证据；后续依据真实结果选择更窄第0/1层activation诊断，或后续完整raw40资格，不因历史510k目标而降低正式输出资格。实际ret8192 C1280的global nonuniform占比4.03%，既有旧诊断126个mixed step仅1个pure，无法直接归因当前实际混合壁钟；更大long-prefill threshold8192→16384在真实分布与现有精确裁剪边界下条件层行代理量+8.22%，暂不做无证据阈值扫描。已备同ret8192真实短Nsight纯/混合同shape诊断方案，与原正式样本隔离，后续按实际需要执行。

旧统一非融合MHC独立实际H1664八源rank诊断完成（receipt68860111…、raw a8a7652b…、audit6ea2c2e8…、独立实际重算49ad8b2a…）。实际72/72物理、120/120 scheduler markers、56/56 reader同形、8/8真实uniform分派标记，所有56 reader均greedy 3676×8，原no-overlap八组generated 38237×8与prefill/cold 3676×8分歧已消失。generation-origin first selected −2.0333676 vs prefill/cold −1.8226514，数值差−.2107162及top5集合仍不同；同每一来源跨rank/源local/target local全logprobs逐项相同。真实H1536 rank4独立18/18物理、14/14 reader同形、97条history（86 FULL6 source stream=False/overlap0、1 PIECEWISE1536），14个读回均3676×8，源generated的3676/38237并列−2.0279877、prefill/cold选中−1.7138637，差−.314124，源margin0。实际receipt bae5628f…、raw18e8a9d8…、same-shape4e74fbe9…、history bfc99f77…、独立归档2954d9a3…。两组严格数值验收仍失败，保留原有真实token、logprob、物理数据以及先前失败结果。新的原正常调度40项完整greedy回归只用于甄别该分派的真实广泛行为，精确数值残余继续独立诊断；尚无旧形态完整API/正式优胜资格。

旧stock真实H1536第0/1层只读activation诊断先经实际目标22/22零GPU导入/位置索引/非持久buffer/空步安全门禁，再实际模型18/18物理、14/14 reader采样形状、97 history，原stock实际14个token及首步top5逐项完全不变，8条activation记录各role99个stage/position覆盖、原7项独立诊断证据全部通过。actual receipt3715847a…、raw83edc08e…、activation audit189f0000…、实际两tensor源归档ed42db14…、history f9549786…、独立实测重算8fe3bf3b…。位置1040原实际prefill共同全部精确；生成起点1041起，0层entry/attn_input精确，0层attn_output首差仅2/5120 BF16、最大绝对差0.0009765625，1042/1535首差0.ffn_pre的FP32系数约1.49e−7，其他实际生成位置大多0层attn_output微差。第1层attn_output在若干采样位置扩大至4357/5120及以上有差、最大0.0176–0.0303；部分位置该层attn_input当行仍精确。实际第0/1层compress_ratios=[0,0]，SWA-only，prefill与cold所有观测stage/位置完全相同，已原样复现stock生成严重输出分歧。因此先区分形状相关SWA Q/输出投影与真实窗口内容及MHC微差传播，优先寻找更窄修复，保留高性能原kernel和固定SLO/生成正确性。原完整正式回放不重复。

统一非融合MHC实际原正常调度40项全量回归完成30/40严格，通过全部24项非周期生成历史；原16项的original-0 rank0..7以及original-1 rank1/6共10项失败，唯一失败check均为strict_full_cold_tokens_exact。真实所有40项source-cold生成写入、完整跨rank及双local暖读、暖读token一致和独立cold无命中均通过，实际RDMA读写正且两HCA每四CQE增量0。例original-0真实暖读38237×8、独立cold3676×8。实际receipt fbcb2039…、raw81478890…、完整原日志及物理独立采集保留。全层统一非融合较原旧39/40及no-overlap31/40出现新字面cold差异，不能替换正式候选。仍需根据实际第0/1层attention与MHC差异定位更窄等价实现，用户510k目标保持。当前已资格ret8192 cadence48以C896真实达标为下界，实际C1024固定同配置900+40（真实原C768父样本）已独立启动，所有8卡可信清理后再启动，未重复原有效样本。


ret8192 cadence48 C1024固定正式15:38:40.061Z→15:53:40.089Z，宽限至15:54:20.063Z，实际18,290成功/397宽限取消/0正式错误，独立固定14/14、24/24采集及运行、allocator、物理共享、Graph和功耗均通过。实际T247,397.01、TTFT10.263758s、TPOT40.223269ms、输出1822.3463/GPU，SLO仅TTFT失败（fixed49539718…、collectiond196d75d…）。相对达标C896，实际并发+14.286%、T+3.268%、成功率（每秒完成数）+2.921%、每成功请求tokens+0.338%、输出−0.412%；实际queue5.609→6.563s、prefill3.472→3.600s、步频12.979→11.855/rank-s、全行/步1261.9→1409.8、AL3.283→3.251、目标40层逻辑FP8 MFU11.690→11.914%。共同48个真实ISL/OSL格标准化TTFT9.159→10.251s、TPOT34.074→40.100ms。实际完整84,558 scheduler步，defer82,215（97.229%）、容量受限572（0.676%）、4,453,724 alloc/0失败。自身C896达标与C1024超标已建立，下一C992严格同配置实际测试已启动，另基于0.954s队列增加和TPOT余量冻结独立cadence24同C1024（实际完整新功能门禁先行）。两者仍需实际结果，边界未闭合。

旧stock第一、二SWA-only层内部观测独立18/18物理路径、14/14实际reader同形，原stock greedy/first top5与198个原decoder-stage逐项精确复现，全部38个prefill gather匹配CPU packed-dequant参考。第0层9个固定位置实际QKV/query/完整128×528逻辑packed SWA行/FP8 attention输出、scale及dequant输出逐字节相同，但最终attn_output已有差异，首次可见差异落在wo_a/wo_b输出投影路径。第1层p1043 query开始差异，p1048历史窗口1047行36字节差、FP8输出886字节差、dequant795值差（max0.125），p1100/1408/1535实际packed窗口分别9/26/32行差。原Prefill/cold全观测保持精确。实际receipt605a3928…、rawbf3cc686…、audit0f00c067…、完整原始归档8b0b99a7…及独立复算保留。后续准确观测wo_a实际FP8/BF16 z、F8_128x4 scale和wo_b kernel/输出。实际旧DG store_sf、query量化和MXFP8 swizzle三源码共同证明128×4尺度布局行内索引为row%32*4+(row%128)//32；最初观测候选索引错误，未部署。修订版旧镜像零GPU实测39/39，包括全部65,536 scale字节与真实swizzle精确比对、5个源码及5个尺度布局源码哈希全部通过（CPU0b6c9779…）。新实际GPU诊断必须先复现旧全部attention及decoder数据，再判断输出投影的具体位置。原输出质量仍待修复，历史510k不作现有保真成绩。

2026-12-28 00:08本地NFS达到容量上限，D004独立实验原始文件保持原位，新实际证据及报告暂存本机应急空间并记录SHA。禁止通过清除原实验或任务外文件来挪出空间；持续核对实际远端窗口与最终业务恢复。用户最新明确本任务由Codex完成，后续不委托Claude-code或外部模型。


ret8192 cadence48 C992实际固定完整正式通过：真实10973/10973预热0报告错误，原raw预热18 metadata-only明确单列；实际16:31:05.149Z→16:46:05.183Z→16:46:45.151Z，实际940.002232秒固定出口，18107成功/357宽限取消/0正式错误，固定14/14、24/24实际采集及runtime/allocator/Graph/shared/电量全部通过。T245905.41943、TTFT9.975096292s、TPOT38.165255776ms、output1823.88490/GPU，平均616.56098W/GPU。固定6c944027…、采集4530d406…、实际source usage18107/18107覆盖。相对C896并发+10.714%、T+2.645%，物理queue5.609→6.281s、prefill3.472→3.589s、local43.76→40.27%、external51.21→54.81%，MODEL步频12.979→12.250/s、行/步1261.9→1343.2，目标40逻辑FP8 MFU11.69→11.78%，AL3.283→3.273。共同ISL/OSL49格TTFT9.158→9.957s、TPOT34.079→38.099ms，11541个共同source/min frequency14371，实际tokens构成相同。实际87386 contained scheduler steps、85017 defer（97.289%）、527 capacity-bound（0.603%）、4410573 allocator/0失败。实际SLO最佳下界C992、高侧C1024失败，距TTFT阈25ms，需真实相邻验证，C995计划已冻结并实际CPU staging。基于C992实际成功构成重新校准理论，条件C1280/510k需39.95 req/s、等效周期32.04s、E2E17.955s，当前TTFT下条件有效间隔10.55ms；非可达承诺。调度间隔24独立七项实机完整功能门禁已在全部八卡实际空闲后启动，仅变cadence48→24，后续同C1024正式仍需actual全资格。

旧O6 output projection v2实际18/18物理、14/14 reader同形、原198 decoder及全部原SWA角色/位置bytes逐项精确复现，六项观测证据全部通过。第0层9个固定位置实际wo_a FP8 z/scale/effective BF16均完全相同，实际三个角色两层均使用FlashInferCutedslMxfp8LinearKernel，0层投影最先发生的BF16差在wo_b输出，1041处2/5120值、max .0009765625，1043/1044/1048/1100/1408各1值；第1层早期同类输出微差，1048后已观察先在wo_a FP8传播及对应wo_b差异。末端wo_b返回逐字节对应此前decoder边界，原生成来源输出仍不等且strict false。实际receipt1b43307c…、raw8991f125…、audit49f60d7d…、原activations归档1b38cc9b…、15件归档校验91dc78a3…。实际旧镜像隔离单B300合成K8192/N5120 MXFP8投影15项测试通过，CuTeDSL及CUTLASS对同前6行的M6/16/19/128/1536结果逐字节精确，Torch scaled_mm M19/128/1536相对M6有63个BF16差，所有实测原形状保持实际scale layout。合成数据的CuTeDSL也精确，不能据此假设真实数据普遍安全；下一候选仅第0层wo_b改CUTLASS、同实际FP8 z/scale和权重，保留layer1/后续层stock，通过实际旧模型固定H1536及原生成KV门禁才判断修复。实际合成receipt ae787e76…，无模型权重和正式吞吐结论。严禁把子算子或诊断通过解释为旧510k保真性能达标。

NFS耗尽期间本机原scheduled restore/verification服务实际ExecStart通过任务专属drop-in指向持久home evidence入口，保留原冻结restore/verify脚本SHA、原冻结11个交接证据逐SHA、相同实际09:28:07和09:29定时，两个timer active且service未提前启动；实际atomic/append/import验证全部通过。远端09:28 node恢复、09:43 gateway恢复及10:00生产验收截止保持。避免恢复时记录写入失败阻塞业务回切；保留原NFS和远端原始数据，按实际最终验收更新结果。


ret8192 cadence24完整实际功能门禁完成，实际API28/28、Day0 600/601、模型质量、共享16项及扩展、非周期24/24物理/ext-local（原严格literal cold16/24和独立同形参考均保留）、cache usage、长上下文真实4/4同形及全rank Graph/allocator观察通过；actual receipt dea17821…，实际16件独立采集SHA及长上下文原始timestamped日志复算79a6dc0c…精确。保持原ret8192 noSWA精确裁剪、112GiB/卡、物理2TiB、HTTP600、真实DSpark5。新间隔24只改原48调度频率，已严格绑定实际C1024 anchor（原TTFT10.263758s fail）冻结新同并发实际900+40计划7e82a9ec…及实际monitor身份CPU检查，实际所有八卡撤场后01:19启动。正式待独立实测。不可从功能通过或排队条件估计直接晋级。

旧O6单层CUTLASS实机诊断实际CPU45/45，通过真实旧源六mount、scale真实65536字节、仅第0层启用的实际转发原z/scale/weight条件；actual receipt95f6cd3c…、bound1bb7d578…。实际H1536 rank4短诊断18/18物理、14/14 reader同形、9/9观测证明，原三个角色第0层Q/SWA/wo_a真实输入字节与原stock全精确，第0层确实调用CUTLASS、layer1保持CuTeDSL，生成/Prefill来源第0层九个wo_b输出全部逐字节相同。消除了真实此前第一个投影差异；reader的greedy及完整first top5仍不等，实际角色token与stock相同，不能晋级。第1层p1041 wo_a FP8差1508字节/effective BF16差1483值，输出4487值，有上游传播。独立实际逐层归档比较 b60f25ce…进一步找到生成开始后的全部8个观测位置首个剩余差均位于0.ffn_pre（3–4 FP32系数，绝对差8.94e−8至2.09e−7）；第0层entry/attn_input/attn_pre/attn_output/ffn_input/ffn_output均逐项相同，p1041第1层previous_post有4 BF16值差，经Engram及attention放大。Prefill/cold全阶段精确。实际receipt1233e250…、raw908d8f7b…、audit8041cf20…、真实激活归档c24e362e…及15件验收cfb17b21…。更窄的下一组合仅在第0层保留实际CUTLASS修正，控制FFN pre系数的实际MHC算术，原全层非融合失败30/40保留，不盲目替换全部层或逾越实际保真门禁。当前新cadence24实际正式继续，旧510k目标仍需真实正确性修复和实际完整测量。


ret8192 interval24 C1024实际完整固定17:44:52.057Z→17:59:52.093Z→18:00:32.060Z，18021成功/409宽限取消/0正式错误（预热11339/11339、0报告，16 metadata-only原始记录）；实际fixed3c44a548…、receipt8150d9ff…、collection547bb9db…，14/14固定与全部24/24采集/allocator/runtime/Graph/shared/power通过。实际TTFT7.409000秒、TPOT44.947850ms、Total TPGS240850.57、output1754.78/卡，实际平均597.92W/GPU，target40逻辑FP8参考11.632%。同C1024相对间隔48 T−2.646%、TTFT−27.814%、TPOT+11.746%、output−3.707%；物理queue6.563→4.391s、prefill3.600→2.932s、local40.39→41.31%、步频11.855→9.477/s、rows1409.8→1724.9/步、AL3.25106→3.25099不变，真实共同ISL/OSL48格TTFT10.238→7.408s、TPOT40.180→44.952ms。67,820实际contained scheduler步、64,728 defer95.441%、249容量.367%、waiting98.567%、mean3.770、4,319,197 allocator/0失败。相对当前cad48 C992实际C+3.226%、T−2.055%，互不支配，两个真实配置边界各自尚待相邻验证。新的interval24 C1152独立计划实际C1024锚点绑定 f7a8c24b…、own-controller75670146…已冻结；C1024真实TPOT余量5.052ms，应先按实际瓶颈取有界profile和后续C1152，若达标再上探。理论实际C1024 source相同成功构成，C1280/510k需40.595 req/s、cycle31.531s、服务E2E预算17.186s，现TTFT7.409下有效输出间隔条件13.371ms；未观测residual14.345s及逻辑FP8参考2.071M不可当作真实可达上限。

保真实际旧/新差距已进一步做共同source/共同ISL/OSL条件重权：旧O6近似C1280与新exact ret C1280 14,095共同source/min-frequency18,749、新98.51%覆盖，tokens均值比0.99999930，48共同格TTFT4.051→17.598s/TPOT22.993→57.646ms/E2E17.483→49.906s；同并发仍明显间隔差。旧approx 720s实际MODEL诊断步频24.248、all/tail1389/346每步，新exact ret C1280步频10.235、1751/1281每步，20/20层行proxy每步+74.70%、单位层行率−26.26%共同解释步频比0.4221。当前实际SHAPE decode行/步相近甚至更高，真实query/GPU-s约一半，指向步频和重算工作，旧诊断与新正式条件不同且近似未获完整资格。共同请求构成强证据，非仅框架因果。报告独立2baabe31…、3aa2d67d…、ce224d2a…。若只条件回收全部每步层行proxy差，固定资源/构成/T per step的条件情景C1280约441,664 TPGS，至510k仍需约15.47%效率改善；非真实预测。

旧组合layer0 CUTLASS+固定FFN pre系数实际目标旧镜像首次noGPU import由于read-only root的TileLang cache目录失败，保留原错误，独立attempt2仅HOME/XDG/TILELANG tmpfs，56/56通过 f5ef13a5…、bound0db8da93…；实际GPU首次18目标路径中15个物理成功后，真实r1 Prefill source-local调用HTTP500，DP0/DP2 dummy batch observer `kseo_old_o6_engram_history.py:28 read_arm` 在exists/read之间与probe删除 `/logs/history/arm.json` 竞态导致FileNotFoundError及engine退出。真实原receipt3d4e37f0…、raw87626e8b…、14件实际归档8a09a52c…、worker原gzip14e5c74f…；无完整observer/输出资格，不能评价组合真实修复。仅修正诊断arm读取竞态后独立重试，保留原计算代码、原fixture和所有完整条件。

使用真实cad24 C1024有效正式锚点及原完整功能/2TiB保留的独立纯Decode/mixed Profiling v3已实际启动。针对真实95%以上prefill defer导致原128 step最多约数个混合组的可达性问题，独立修改采集策略为128 pure与3×288 mixed，保持同held cohort、真正8rank pressure、严格≥64 pure/≥24混合组及per-rank实际same decode行/≤5%上下文匹配；真实profile raw不作为正式900+40。实际零GPU目标v036同已安装命名digest检查probe入口、真实ProfilerConfig全部字段与新peer/原CPU审计入口通过；原Docker image ID-only lookup错误记录保留，改用实际image digest及--pull never。真正实际profile及离线peer对齐尚待验收。NFS满载情况下原始trace完整保留实际D004，独立audit/scalar与原SHA在持久home，避免巨量重复传输。

独立真实interval24纯Decode/mixed Profile v3于12月28日02:25完成，四窗各8张原始trace（128纯/3×288混合，总32件895,663,552B，实际D004原始文件、完整SHA保留）。512个实际held请求本地hit精确，synthetic实际每proposal输出6（全五draft接受），纯窗computed0；三个混合窗实际新compute23,330,816/12,582,912/4,194,304，全部请求排空、实际2TiB且双HCA CQE异常为0。真实离线10/10通过，audit bd7f4ce0…，实际128独立pure、773混合压力pure、71 mixed，同窗每rank相同Decode请求/query rows且context差≤5%的71配对。CPU max-rank execute中位20.628→1089.182ms、平均35.043→959.112ms；实际GPU max-rank linked union中位18.967→1110.183ms、平均25.263→1045.376ms；相邻step wall中位43.932→1096.259ms，pure-only另有127组连续step中位21.409ms/均44.691ms。独立833eb41c…重算四CPU和peer原SHA及全部组，mixed的66/71为最大rank 32769–65536 rows、中位65536，GPU union中位1113.29ms，而实际Gloo host max中位1.22ms；max rows与GPU union Pearson0.9818，Gloo−.0117。该受控合成工作负载证实巨大混合GPU执行代价，形状偏向64K且AL6，实际AgentX正式AL3.251与shape不同，不外推正式TPGS或将GPU union当全局关键路径。下一独立按实际相关kernel类型/名字的离线审计已启动CPU-only。继续按真实C1024已达标锚点探索C1152；更小prefill cap候选需同ret8192/cad24全资格并实际同C比较。

旧第0层组合诊断独立实际retry2只修observer读arm竞态，实际目标CPU15/15，通过18/18物理、14/14真实同形及全部greedy，所有reader均3676×8。所有第0层13个观测stage×9位置、1.previous_post/Engram/attn_input完全一致，实际固定16 split FFN系数验证成功，原先第0层wo_b CUTLASS正确性仍保持。生成/prefill或cold第一logprob仍不同（−1.6810545/−2.0370812），layer1 QKV p1041/1044/1535、readyQ与后续packed/wo_b仍有数值偏差；完整归档独立重放与原实际audit4bf6d1eb…逐字节一致，实际receipt3bad0bae…、raw d80b1a96…、源归档c336dd1c…。该组合随后独立原正常调度raw40全流程真机完成，24/40严格通过；原16个H1536和8个H1408均通过，H1664/H2176各8个全部仅literal cold greedy不同，40个实际外部/源local/目标local完整H和暖读token及物理RDMA均通过。两HCA四CQE均0，实际raw731e9cc0…、receipt4498e373…、原归档9b03c500…。保留此前39/40及其它各独立失败；该组合扩展失败，不能作为全API或者正式性能候选。继续使用实际等形边界/窄layer1真值观测定位原因，不改变原资格判据。

实际profile完整kernel类别及名字归属已通过原32个trace SHA、rank/device/PID、唯一runtime launch与actual execute span/linked count和union复算（a4d35c06…、独立ae3c1bbf…）。实际独立128纯Decode全8rank GPU linked union24.081s，选定每步maxGPU rank3.448s，MegaMoE融合dispatch/compute/combine独占65.631%/70.042%；同窗71 pure全8 rank12.269s/maxGPU1.794s，MegaMoE61.969%/67.826%；同窗71 mixed全8 rank592.337s/maxGPU74.222s，MegaMoE60.857%/60.821%，其它矩阵15.485%/15.398%、融合Attention12.414%/12.446%、MHC6.292%/6.313%、DeepSelect TopK .702%/.710%。首位实际exact symbol `sm100_fp8_fp4_mega_moe_inference_impl` 累计全rank union纯15.717s、混合357.258s；128×8×40及71×8×40目标layer调用、384 experts/topk6，原目标execute span并不纳入draft全部计算及CPU/frontend全服务耗时。实际形状OLS混合maxGPU rank相对其同rank pure每新增row关联GPU union16.09us、MegaMoE独占9.64us，r.982/.971；条件相等row split cap32768可减少单次burst（假设396ms）但累计GPU union+11.4%，体现需要比较真实TTFT/TPOT/吞吐，非实际新参数性能。仅改变该synthetic profile的MegaMoE活跃部分，kernel 2× 的条件Amdahl整体仅1.54/1.51/1.44×；从当前C1024的240851至510k需2.118×，单一kernel条件改善分别4.06/4.51/7.56×。该分母及假设不是端到端实际性能。真实profile核实MegaMoE为主要优化方向，不能由TopK一项小收益替代调度和精确缓存工作量优化。

同ret8192 cadence24 C1152实际原固定900+40秒完全采样，预热12748/12748、原阶段0报告error；实际正式18781成功、400宽限取消、0正式error，原fixed e0f2cea7…、receipt0de04bd3…、collection6be4c856…，独立14/14协议和24/24全部运行/物理/Graph/allocator/power验收通过。实际TTFT8.558634s、TPOT50.656659ms、T248888.11、output1811.2563、P90 interactivity6.97255、平均605.94W/GPU、target40实际observed replay FP8逻辑MFU12.056%；TPOT独立超标。与同配置C1024真实T+3.337%、完成率+4.217%、平均tokens/成功−.845%，queue4.391→5.313s，prefill2.932→3.130s，本地41.31→37.30%、external53.71→57.68%、AL3.251→3.236、步频9.477→8.536/s、每步all/tail 1724.9/1252.9→1992.7/1442.1、decode query378.9→431.6；整体FULL94.22→93.74且全局eligible FULL门禁通过。实际共同ISL/OSL 47格重权TTFT7.397→8.581s/TPOT44.921→50.687ms（新95.20% coverage），独立113120c1…/b59f618e…。C24自身真实通过下界1024和超标上界1152，C1136仅依局部TPOT线性插值用于后续选点（actual anchor bound4e0dd73b…），未测，不得登记已达标；C48 C992仍是更高固定通过吞吐。基于独立真实混合profile，interval24+ret8192新增scheduled cap32768完整门禁实际启动，只改scheduled cap、batched65536及shift/Graph原资格保留。原不同配置cap16K回归失败不覆盖，新同C1024固定对照必须重新全门禁。

旧组合H1664/H2176正常literal cold失败的进一步rank0→1同形诊断实际目标一个B300纯CLI/旧scheduler装载各9/9通过（cap1664/2176，batch65536，noSWA、ret1024、DSpark5）。H1664首次实际控制器在启动共享池后、worker启动前因继承的普通raw40 guard错误拒绝其必需的scheduled cap+只读调度观察器，实际receipt4164c95c…/pool a7c2baef…；没有模型样本，保留原错误并修正这一个诊断控制器条件，最新原24/40失败不改变。另基于真实MegaMoE热点，在实际已安装v0.36镜像独立只读取12+7个MoE backend源码并复算原SHA，用单个空闲实际B300做32个目标/DSpark descriptor选择，真实FP4/UE8M0权重规格、EP8、target384/6、draft128/3、SM103。实际显式flashinfer_cutlass在两种已检查A2A选MXFP4/MXFP8 activation（receipt386738d5…），无模型/权重/实际kernel；需要实际完整cache、replay、EP及API资格。启动选择观察器的实际等价门禁在独立候选完成前必须核对其与stock 32项相等，仅用于证明真实注册选择。

同一原始四窗实际trace的target span外部GPU归属亦完成并独立复算（a408c913…、183bc03e…）。实际每rank逐target step均有3个draft MegaMoE exact symbol (128 experts/topk3)，无384 expert target MegaMoE误归属。实际127个连续pure的maxGPU rank target中位17.905ms、outside2.275ms、draft MegaMoE .607ms；71个same-window匹配pure为18.967/2.310/.659ms，mixed1110.183/8.519/1.658ms，实际相邻target overlap中位0。以各rank target+outside linked kernel union sum为分母，draft MegaMoE组分别7.62%/4.59%/.109%。真实AgentX C1024/C1152 width5 AL3.251/3.236，条件观察position1–3 width3 AL2.780/2.771需要步骤壁钟减少至少14.5%才能维持输出。这些真实分解不足以支持优先修改DSpark5标准协议，保留固定width。

ret8192/cad24将scheduled cap独立降低为32768（max-num-batched-tokens仍65536）真实全功能门禁实际完成7/7及真实八rank observer，实际receipt fe5372ff…、16件独立collection2c3875e9…、独立fabe5111…。原共享16/16全部精确，补充非周期24/24实际物理及external/local logits、literal cold16/24（8 H1664保留此前实际等形真值控制），4 long各全部5路径greedy，source/cold实际5651裁剪行，external/local/no-trim对照0裁剪，H8192冷关闭裁剪的第一例logprob残差保留。双HCA四CQE各区间异常零，长上下文scheduler原独立audit52826d95…逐字节复跑。首次绑定未执行计划df4724bc…仅比较器scope文案旧继承，v2改正文案及controller所引用的比较器文件名（实际同一模型、cap、固定trace、所有身份、实际完整新gate与C1024 anchor均原样），bound5b0855af…已在前一诊断实际清理与全八卡0MiB后正式启动同C1024受控900+40，结果待完整正式。

旧第0层组合H1664、H2176实际单独equal-tail诊断均已完成，9/9物理与原始15/15 shape marker逐个实际匹配、7/7 reader同尾。H1664 attempt2真实生成warm38237×8首 −2.2163422（3676−2.2788422），prefill warm与cold 3676×8首−1.7882625；H2176实际生成warm38237×8首−1.8119500（3676−2.2494500），prefill warm/cold3676×8首−2.0675087。三条暖路径在每个来源组内logprob和tokens完全一致，prefill/cold值完全一致；两组strict greedy及first logprobs均失败，原正常40例24/40失败保留。实际H1664 raw a76b7023…/audit9b6a3dc5…/receipt73f3494e…及H2176 raw8b346388…/auditdb689a7a…/receiptb9649fcf…，原实际worker日志审计时间段独立逐字节复跑相同，显示复现了真实来源差异。进一步实际旧BI源码9件复核812d1c2d…：SM103通用batch invariant flag不替换实际自定义MXFP8 QKV/wo_b、MegaMoE、MHC，已关闭的swapAB例外不能解释首层偏差，没有证据支持全局flag解决已定位的first divergence。下一独立第1层真实量化输入/尺度与实际线性输出观察根据H1664的实际失败fixture。

FlashInfer Cutlass alternative启动selector观察器独立实际一空闲SM103检查32项stock-vs-observer descriptor完全相等，前次实际镜像内挂载错误Python3.12路径导致原SHA guard拒绝并保留，实际修正为本镜像3.14安装路径后通过5fcec6d4…；原stock实际386738d5…、完整alternate候选gate绑定6172fb54…。仅改变`--moe-backend flashinfer_cutlass`及startup-only observer，保真实际noSWA、ret8192、cad24；实际EP8 dispatch A2A、target+draft每rank真实selector证据与actual cache/replay geometry、API/vision/共享RDMA全部完整资格仍需独立真实GPU运行。其条件C1024正式计划提前准备，不能用CPU descriptor推断性能或豁免actual gate。

cap32768同C1024正式实际完整固定900+40，原warmup11339/11339阶段0报告error、正式17135成功/386宽限cancel/0正式error，14/14协议与24/24物理及runtime验收通过。实际TTFT6.983643s、TPOT54.087105ms、T227503.714/GPU、output1621.199/GPU、target40实际FP8逻辑MFU11.20433%、平均功耗581.041W/GPU，TPOT超标。fixed ad4c80a3…、receipt c442d2ef…、collection b317ff20…、独立比较 b8d192d6…。较同C1024 uncapped T−5.542%、TTFT−5.74%、TPOT+20.33%，实际queue4.391→4.794s，prefill2.932→2.137s，步频9.477→8.449/s，all/tail rows每步1725/1253→1841/1383，FULL94.219→89.656%，所有真实global eligible Decode FULL仍通过。实际同源最低重频16866，实际token均值比0.999998953，47格ISL/OSL覆盖新99.98%的真实重权TPOT44.953→54.084ms，TTFT7.387→6.984s。独立实际Docker scheduler 60373步，capacity-bound 1308=2.1665%（原uncapped249=.367%），allocator4,009,524次零失败。单遇混合step降低幅度不能代替完整步频和混合出现率，cap候选据真实SLO失败淘汰。

旧层1 H1664真实MXFP8消费者观测第一轮在worker前控制器退出，原失败证明f9257f36…保留。历史H1664 equal-tail真实逐请求9/9、同形15/15，但历史聚合RDMA校验false（read180/write8292/rcv10846150，xmit0，第二HCA全0，四类CQE均0），此前实际证据分列。修正只针对该历史前置引用及新的attempt身份，旧结果保留、实际新18路径/实际新RDMA严格门禁维持，候选控制器71ea77f0…与实际计划0d5a6860…已独立绑定。FlashInfer CUTLASS显式backend独立实际八卡全gate在05:02启动，当前真实加载，所有新实机资格完成以前不报告正式结果。独立cad32同C1152候选准备 complete full gate，结合原cad24 C1152真实TTFT余量和TPOT超标以及cad48/24同并发的实际调度权衡；后续只依据新真实测量验收。

原显式FlashInfer CUTLASS在实际八rank模型装载及autotune时出现CUDA OOM（05:13:54），FusedMoeRunner::getWorkspaceInfo实际分配60.61GiB，实际总267.69GiB/剩58.24GiB/PyTorch189.13GiB及private6.51GiB。8 target+8 draft实际selector marker（allgather_reducescatter）完整，8rank OOM，未建立worker readiness或正式900秒（实际receipt02508af…、完整Docker时间戳日志、原pool f88771ef…）。独立原实际安装6+3源码hash核查：DP8 post-AG M524288、target top6、IP size5120的旧两主BF16 workspace总约60GiB。不能直接关闭autotune掩盖正式最大形状风险；实际FlashInfer one-sided共享manager要求同topk、num_experts，当前target384/6加DSpark128/3不直接兼容。保持真实原AG/RS并单独解决局部工作区。真实同镜像单空闲GPU workspace API查询10/10，target 524288 rows 65081690624B（60.61205GiB），262144 rows 32542181888B（30.30727GiB），draft524288 32524701696B，实际查询前后显存一致。实际无模型的CUTLASS合成M384/385/513、target/draft两角色真实全/对齐split BF16与实际F8_128x4独立swizzle逐字节相同，22/22，receipt c8cbc686…/bd4f4ab6…。新独立262144行局部CUTLASS split逻辑仅处理AG完成的token-independent局部专家，原reduce-scatter保持；实际目标无GPU布局/入参/负例9/9（2048289f…），新gate bound fcba74de…，实际最大524288行双段完成、全部实际功能和正式性能仍待真实测量。

旧第1层量化输入观察a2实际18/18逐请求物理完成但strict greedy/logprob均false，实际controller无最终activation-audit因为原全history中一条相同rank/request step106在客户端响应后2,945,691ns，只有位置1665超出已验证H1664；原全history审计f66e46ee…真实失败和原聚合HCA xmit0均保留。完整真实archive独立原history复跑精确，另按实际保存H和suffix限定范围证明e7771f8a…，所有需验证位置0…1663同源/冷逐值canonical及实际native hash相同，均在真实请求区间内。独立真实activation重建8c0d5a94…显示首次不同已经出现在所有9位置的第0层first-attention MHC pre系数（含共同p1040，max9.83e−7），第0层entry/attn_input/attn output/实际SWA、wo_a/wo_b均精确，后续FFN输入1–11个BF16差和layer1差异是后续传播。原旧严格整体仍未通过。下一候选仅追加first-attn broadcast预归一化固定16 split与原stock epilogue，保留现有第0层CUTLASS及FFN固定16，实际旧镜像zeroGPU 15/15（54abae0c…），实际候选绑定375eded6…；真实H1664短诊断继续，原正常raw40失败保持。

cad32功能gate最初05:26:34在原locked.assets为旧7200秒boot+3600秒AgentX预留15000秒的前置条件退出，无实际worker/attempt1样本（实际journal40d0c230…）。为独立1800秒限定功能gate保留相同真实资产、镜像、配置、CPU/GPU及authorized ownership检查，原共享源模块与窗口代码SHA完全不改，实际新包装源码只改assets预留为4200秒（保持原wait_ready真实4200秒检查），实际systemd hard limit30min，明确真实09:25负载停止及原生产恢复时间。真实preflight cda08482…原source/窗口hash、原失败journal、14028.8秒实际剩余与09:25截止验证通过。05:30新gate完成七项功能及observer真实八rank，receipt71a7bce1…、16文件，原长scheduler audit99c4226b…独立逐字节复算一致、实际共享16/16严格、非周期24/24物理/ext-local精确及原literal cold16/24与8 H1664实际同形对照，长4×5路径Greedy真值、原同形数值残余保留、3实际RDMA双HCA四CQE零；独立868fa482…。独立C1152固定正式计划ca0ca65c…仅 cadence24→32，原真实C1152 TPOT-only失败作为同并发锚点，实际新功能资格不代替实际900秒固定SLO验收。

ret8192 cadence32 C1152 actual固定900+40正式通过SLO与全部运行验收，原12748预热阶段0错误、0取消（19导出warmup error标志原样保留），实际19070成功、445宽限取消、0正式错误；原固定TTFT9.163510s、TPOT48.664124ms、T255322.2061/GPU、output1843.0566/GPU、P90 interactivity6.63804、target40实际FP8逻辑MFU12.4310%、实际平均616.685W/GPU。fixed63ca7ba6…、receipt252abbf6…、collection15b64e94…均通过实际14/14 workload及24/24运行门禁。成为当前保真DEP8同时最高已达标并发/吞吐，尚未得到自身相邻超标边界。与原相同C1152 interval24实测T+2.5851%、完成数+1.5387%、tokens/success+1.0306%，TTFT8.559→9.164s/TPOT50.657→48.664ms，真实queue5.313→5.570s、prefill3.130→3.486、MODEL cadence8.536→8.920/s、all rows/step1993→1960、逻辑层行率+3.23%、FULL93.739→94.690%、AL3.236→3.252。原同源共同18333请求（新96.14%覆盖），actual token比1.000000867；49格ISL/OSL重权TTFT8.560→9.146s、TPOT50.650→48.639ms。实际scheduler63393 steps/defer60901 (96.069%)/cap504(.795%)/allocator4537071/0 failure。独立1eaa88a5…/3ddca975…/62b0cd47…。C1184以新固定通过点实际锚点绑定ce634234…，仅改变C，实测1.336ms TPOT余量支持小幅上探；尚无性能结论。当前目标510k的50.06%已实现，理论条件同mix C1280约283691/卡，进一步达到510k需要40.523 req/s，等价cycle31.587s及在当前TTFT条件下10.953ms effective输出间隔，非硬件现实预测。

旧首层first-attn固定16实际a1通过PIECEWISE26/26，FULL19/21时8rank CUDA_ERROR_STREAM_CAPTURE_ISOLATION 905，实际栈model.py:673 `torch.cuda.current_stream().wait_stream(mhc_stream)`，因为同步first-attn与固定FFN已没有原异步stream输出。保留实际失败receipt c0c87b90…及原worker日志六文件SHA，未发新请求。新retry2仅对明确first-attn+FFN受控layer0 entry guard置mhc_stream=None，后续原层及算术不改；实际旧镜像zeroGPU20/20（5a16edb7…），实际bound be93dcec…，待真实Graph/18路径验证。FI chunk独立gate已06:39实际八卡0MiB后启动，固定物理112GiB/2TiB/65536完整资格，新workspace chunk 262144实际纯descriptor和本机小shape只用于准备，未宣称模型正确性或正式吞吐。

FlashInfer CUTLASS 的实际 workspace API 单空闲SM103查询 c8cbc686… 证明 target 524288行需要60.61205GiB、262144行30.30727GiB，实际单卡模拟 row-chunk probe bd4f4ab6… target/draft M384/385/513 的swizzle与BF16输出22/22逐字节一致。独立候选在原AG/RS分发完成后两段局部专家运算、一次原reduce-scatter，保持112GiB KV/2TiB共享池、batch65536和noSWA。实际分块a1消除原OOM、八rank Graph ready，唯logger.info_once默认scope=local仅输出rank0，初次严格全8证明未满足（receipt00ffce56…，实际logger c5f671a0…）。逻辑retry2只改scope=process，实际12/12 CPU、八rank真实524288→2×262144完成、16个selector及API28/28通过；原控制器临时变量prefix覆盖容器名前缀引发TypeError，实际16ba2b60…保留。逻辑retry3仅更名该局部变量并保持原算术与实际源，真实startup、API、图文准入、一般质量全部通过，随后共享KV严格失败（实际f053d00d…、12个独立实采文件、独立4aee6b38…）。16/16物理命中、172 PUT/44 GET/0 failed load实际逐用例成立且各HCA四类CQE为0；普通8/8、varied5/8，3个varied实际热/冷首token就不同（3676/38237）。源1的9条实际重复诊断均物理通过，生成来源warm/source-local/external repeat稳定38237×8，而cold/source-cold/repeat/prefill-origin稳定3676×8；源3/7另有冷重复差异，且源5/6实际warm与cold均38237而父MegaMoE均3676。当前未得到小行数运算差异的具体源因；不得将OOM消除、传输命中或合成小核数值等价视为整模型质量资格，不进入正式回放。保留真实对照与进一步定位所需的源/目标冷重复、真实同尾调度和按层观察证据。

ret8192 cadence32 自身C1184实际固定900+40完整采样，13099预热原阶段0错误/0取消（导出10 warmup error标志原样保留），19423成功、458宽限取消、0正式错误，独立14/14协议与24/24运行证据通过。实际TTFT9.3291325s、TPOT50.1291277ms，TPOT略超门槛，T260251.99356/GPU、输出1879.3322/GPU、P90 interactivity6.47429；fixed f12af905…、receipt8c2a550a…、collection7d17142a…，当前cad32 C1152真实达标255322.21，C1184真实高侧不达标，仍需自身相邻点。独立同C配置比较cd8dbe1a…：T+1.9308%，真实MODEL step8.920→8.832/s、all rows/step1960→2010、AL3.252→3.244。实际同源共17866、共同token比0.99999946，48个共同形状格标准化TTFT9.160→9.321s、TPOT48.655→50.005ms，窄失败方向保持。原Docker时间戳marker独立2160a9a1…确认63,030步、60,517 prefill defer、528 capacity-bound、4,586,840 allocator calls/0失败。

用户允许近似SWA方向后，保留此前noSWA和完整生成KV严格证据，新增实际DeepInfer固定官方提交cdd32f0ce5827ccdb817745d961d27c5353ec61e的off/mask/compact比较。实际目标SM103，旧镜像CUDA13.4.92、GCC13.3、Python3.12.3；固定上游官方Torch2.13+cu132使用隔离环境，不能用镜像已有Torch替代。实际DeepSelect/FlashMLA vendor各明确支持sm_100a和sm_103a，实际四vendor及嵌套Gitlinks必须逐SHA验证。原生v036的encoder-side bounded replay与decoder compact由不同条件控制，prefix-only仅禁用decoder replay sub-batch并保留完整decoder行，不能等同DeepInfer的全行可见键mask。保持模型窗口128与候选decoder有效尾区间独立、跨缓存/冷重复的实际logprob和greedy独立记录，无新的正式性能资格前不得推广。

用户12月28日更新探索顺序后，保留原生近似SWA两组独立实际短诊断，原生off与encoder bounded replay + decoder全行（prefix-only）均为真实相同固定历史/派生H128、1024、1536、1664、2176输入及8条来源路径，八rank启动几何、物理门禁和外/本地greedy一致均通过。off外部完整H8/8，冷greedy6/8、冷首logprobs0/8；prefix-only外部实际完整H7/8（H128无可保存prefix）、冷greedy3/8、冷首logprobs1/8。prefix-only不能视作DeepInfer decoder mask，原生冷基线已有形状敏感残余，不赋予生产资格。用户推迟路由/Mooncake共享池优化，保留第三臂未执行。DeepInfer官方隔离环境基础依赖真实安装完成，NCCL2.32.3下载期间按用户优先级保存52,690,944字节原包前缀和venv后停下独立CPU构建；在本机独立下载官方完整305,100,071字节wheel并核对PyPI SHA14597230…，后续空闲阶段恢复原构建。

当前优先以实际历史O6a原生host-loopback/1214/文本/无共享KV/近似SWA冻结部署遍历自身SLO边界，独立MFU和Profiling重点核实slots与Graph。原valid C1280固定900+40、TTFT4.11s、TPOT22.57ms、T520983.62保留。首次C1792按原镜像、配置、AgentX1.0.14/393轨迹/Seed42，实际worker/router/power/client命令身份逐项核对，仅CONC、尝试身份及结果指纹变化。实际预热19842阶段0错误，19导出warmup error标志保留；33750正式成功、311宽限取消、0正式错误，14/14协议及13/13独立采集，固定TTFT8.87s、TPOT40.22ms、T467346.43、输出3537.04/GPU达标。T同比C1280下降10.30%，原固定8f94a405…、实际receipt2a2d54f7…。同源actual物理10s采样全900s有效89个，后600s有效60个，八rank各max running192，平均总running1476.73/1536=96.14%，平均waiting406.07；56/60任一rank满且仍有等待。旧实际编译配置将decode捕获请求数按max_num_seqs裁到192，末端实际可捕获6×192=1152行，不能直接把显式1536列表视作真实padding；仍需独立rank/真实Graph模式与kernel profiling。当前O6a自身边界高侧未闭合，文本/无共享/近似SWA性能范围保留，严谨共享KV/API上线资格另行鉴定。

C1792与C1280同源离线独立复核87839c75…，真实共同源坐标18661与最低重频25497，标准化实际每请求token均约102959.4；共同ISL/OSL最低重频33145下TTFT4.08→8.88s、TPOT22.61→40.20ms，延迟上升方向在相同请求形状中保持。原始TPGS下降10.30%由完成请求率−4.47%和实际每成功请求token均值变化共同贡献；物理完成加权queue2.21→7.94s，prefill1.89→0.92s，local hit95.22%→94.75%、draft acceptance45.92%→45.43%。等待队列增长与slot压力直接相符，Graph及混合step成本仍需真实profile分解。

O6a原配置C2048实际预热22673阶段0取消/错误（20导出warmup error标志原保留），正式34745成功、807宽限取消、0正式错误、14/14及13/13独立采集。固定TTFT13.98s超过10，TPOT40.71ms达标，T480423.14、输出3543.21/GPU，原固定537b0792…，自身SLO区间1792达标至2048超标，继续实际整数二分。物理独立10s全程90采样有效，后600s60个，平均running1527.08/1536=99.42%，waiting724.78，60/60至少一rank满且有等待，1次八rank同时满，全部八rank最大192。C2048与C1792同源最低重频28999的实际长度标准化TTFT增长57.50%、TPOT增长1.27%，物理加权queue7.94→13.16s，prefill0.92→0.91s，local hit94.75%→94.70%，AL3.271→3.254。当前TTFT超标与实际等待队列增加一致，后续完整原配置profile定位step成本。

原旧镜像实际一可见B300 SM103的纯CLI与legacy Graph解析19/19通过654cd8d8…，单独配置max-num-seqs224、默认active slots224、原batch65536/cad96/112GiB/DSpark5/近似SWA保留，实际resolved decode request末端224×6=1344行；原prefill/decoder replay capture列表保持。实际原DSpark class与DFlash继承实现的源码审计42053886…，DSpark width5/default与可选width6的max-num-draft-seqs分别13107/10922，大于224/256。该CPU-only结论仅证明原配置解析，实际模型加载、Graph与容量仍需在原边界及profile完成之后独立相同口径验收；不改变原192 slots正在遍历的配置。

O6a原配置C1920实际预热21261阶段0错误/取消（31个导出warmup error标志保留），正式34672成功、548宽限取消、0正式错误，14/14协议及13/13采集。实际固定TTFT10.79s超过10，TPOT39.97ms达标，T481680.12、输出3562.07/GPU，固定042ea94c…。实际原始自身SLO区间1792达标至1920超标，按整数二分继续C1856。实际物理独立90个全程采样覆盖完整，后600s60个，平均running1509.45/1536=98.27%，平均waiting543.15，58/60采样任一rank满且有等待，全部八rank最大192。保持原192 slots及完整原配置；原始边界闭合后以实际profile验证slot阻塞、Graph真实执行模式及关键kernel。

C1920与C1792独立同源最低重频29122下，标准化TTFT比1.21654、TPOT比0.99404；物理完成加权queue7.940→9.922s，增长1.982s，与实际TTFT增长1.924s一致。原始T+3.07%，实际请求率+2.73%、平均tokens+0.33%，实际同源复核416385b0…及物理slot独立aca0c9c3…。

O6a原配置C1856实际预热20554阶段0错误/取消（19导出warmup error标志保留），正式34339成功、372宽限取消、0正式错误，14/14协议及13/13独立采集。固定TTFT9.29s、TPOT40.83ms、T480048.07、输出3592.46/GPU达标，固定be343692…。原自身SLO区间1856达标至1920超标，下一中点C1888。实际90个全程物理采样覆盖通过，后600s60个，平均running1522.40/1536=99.12%、waiting445.85，60/60采样任一rank满且有等待，各8rank最大192。实际同配置独立profile预检原旧镜像一可见GPU四精确观察源导入及actual Worker.profile API/256 iterations/padding host数学16/16通过f87de8b9…，明确这是纯目标机CPU资格，实际Graph模式、物理步/算子与硬件性能须在原边界闭合后采用7×256真实成熟trace与独立MFU计算。

C1856 vs1792独立实际同源最低重频30624，长度标准化TTFT约+4.79%、TPOT+1.45%；物理加权queue7.940→8.397s，固定TTFT+0.426s。C1920 vs1856同源最低重频30951，长度标准化TTFT+16.09%、TPOT−2.02%；实际加权queue8.397→9.922s (+1.525s)，固定TTFT+1.498s，原始TPGS仅+0.34%。当前临界失败来自实际排队时间随slot压力增长，后续以真实Graph及target step trace量化剩余执行代价。独立源复核5cff25ee…、249cc4f0…。

O6a原配置C1888实际全部预热20909阶段0错误/取消（14导出warmup error标志保留），正式35126成功、382宽限取消、0正式错误，14/14协议及13/13独立采集。固定TTFT9.41s、TPOT39.23ms、T490864.24、输出3683.70/GPU达标，固定f9cd4e71…。原192 slots配置实际自身SLO区间1888达标至1920超标，继续整数二分C1904。真实直接物理采样90有效，后600s60样本平均running1507.87/1536=98.17%，平均waiting475.60，59/60任一rank满且有等待、1次八rank同时满，八rank各最大running192。保留原配置与全部实际证据，原SLO边界闭合后才开展同并发独立MFU和Profiling。

C1888 vs1856实际共同源最低重频32338，标准化TTFT+1.24%、TPOT−3.81%，物理加权queue8.397→8.536s，原始T+2.25%、output+2.54%。C1920 vs1888共同源最低重频32250，标准化TTFT+14.65%、TPOT+1.87%，物理加权queue8.536→9.922s (+1.386s)，固定TTFT+1.381s，原始T−1.87%。独立源复核370d9127…/7d3b9d7c…；实际slot独立61e22250…。

O6a原配置C1904实际21085预热阶段0错误/取消（26导出warmup error标志保留），正式34168成功、540宽限取消、0错误，固定14/14协议及13/13独立采集通过。TTFT10.337s超10s门槛，TPOT40.686ms达标，T472177.69、输出3528.36/GPU，实际固定7040dbf6…。自身SLO区间收窄至1888达标、1904超标，下一C1896。90个全程物理采样有效，后600s60样本平均running1516.50/1536=98.73%、waiting504.67，58/60任一rank满且等待，8rank最大192。

后续质量门禁按真实任务可判定答案的语义一致、实际KV读写及前缀匹配核查。历史逐token、logprob差异和旧物理失败保留，单纯数值差异允许；原重复token合成诊断没有独立语义资格。原O6a文本本地KV与完整共享API范围分别验证。

C1904与C1888实际共同源最低重频32550，同实际ISL/OSL标准化TTFT增加9.89%、TPOT增加3.68%，物理完成加权queue8.536→9.478s，固定TTFT增.928s，实际TPGS下降3.807%。独立deacdbb7…，支持实际高侧失败由准入排队驱动。原初步理论留出预测TTFT10.099s正确预测超标，实际10.337s，预测TPGS486272比实际高2.99%，后续用真实shape和执行时间重新校准。

O6a原配置C1896实际预热20998阶段0错误/取消（29导出warmup error标志保留），正式34139成功、444宽限取消、0错误，固定14/14协议与13/13独立采集。TTFT10.303s超标，TPOT40.328ms，T476100.47、输出3544.87/GPU，固定a1738d77…。原配置SLO范围1888达标至1896超标，继续C1892。89个正式物理样本覆盖通过，后600s60样本平均running1499.57/1536=97.63%、waiting489.92，58/60任一rank满且有等待，八rank最大192。与C1888实际共同源最小重频32771，长度标准化TTFT增9.519%、TPOT增2.691%，物理加权queue8.5358→9.3915s与实际TTFT增长.894s相近。原先独立冻结预测TTFT9.873s在此点错误预测通过，实际结果保留并继续真实整数点，不能仅用内插闭合。

目标机硬件观测准备实际旧CUPTI校准/限定审计器/采样器三SHA完全一致；空闲默认dcgmi未连接host engine（235），实际只读nv-hostengine/dcgmi help证明私有端口、前台、日志/home/pid与显式host选项可用，5555及15556监听均空。只在独立七层诊断PM之后考虑任务自有临时进程，保持原正式配置和所有未测硬件GAP。

当前专项顺序先完成原纯文本TP1自身相邻SLO验证，随后多模态TP1与2TiB共享KV真实语义、API、IO/前缀资格及独立SLO搜索，然后分别在TP4、四TP2及多模态TP1饱和点执行七层Profiling；保留纯文本历史性能边界，重型纯文本诊断暂缓。独立CPU理论多配置搜索可并行但不得显著影响实机正式遍历。

原纯文本O6a C1892正式34614成功、449宽限取消、0正式错误，固定14/14与独立13/13有效。预热20953阶段0错误/取消（13导出warmup error标志保留）。TTFT9.869s、TPOT40.058ms，T479949.07、输出3592.28/GPU双SLO达标，固定85640f4b…。边界1892达标至1896超标，继续C1894。90个直接物理样本有效，后600s60样本平均running1515.92/1536、waiting483.02，59/60任一rank满且等待。

实际目标1214模型视觉/对齐相关权重仅header读取核验266张量/34分片，物理checkpoint总970536960B（vision823685120、aligner146821120、特殊图像token30720）。实际视觉运行时、encoder cache和CUDA Graph额外显存待多模态真实启动。历史TP4/TP2实际同引擎1.7.1无GPU目标CPU预检支持Torch48步、CPU/CUDA activities/record_shapes/with_flops全部指定参数，旧初次挂载默认user读权限失败保留，root同镜像重验通过。真实三组SLO处profile仍待执行。

C1892对C1888实际共同源最小重频33113，长度标准化TTFT增4.878%、TPOT增2.137%，原始T下降2.224%，物理加权queue8.53577→8.99611s，与固定TTFT增0.460s相近；独立c44b1b2f…。C1896对C1892共同32565，标准化TTFT再增4.435%、TPOT增0.543%，物理加权queue8.99611→9.39152s，原始T再降0.802%，独立08aa03ec…。

原纯文本O6a C1894固定有效达标，20976预热阶段0错误/取消（26导出warmup error标志保留），正式34823成功、423宽限取消、0错误。固定14/14协议、13/13独立采集，TTFT9.829896s、TPOT39.808303ms、T484802.64、输出3637.59/GPU，固定108c22ce…。原192 slots配置SLO区间缩至1894达标、1896超标，下一点C1895。90/90有效物理采样，后600s60样本平均running1521.87/1536=99.08%、waiting486.22，59/60任一rank满且有等待、1次8rank同时满，八rank各最大192。与C1892共同源最低重频33000，长度标准化TTFT−0.421%、TPOT−0.673%，实际完成加权排队8.99611→8.95845s、原始吞吐+1.011%，独立d06c6ef6…。冻结纯局部预测认为C1894超标而实际达标，保留预测误差，继续相邻实测。

原纯文本O6a相邻SLO边界实际闭合于 C1894 PASS / C1895 FAIL。C1895固定14/14协议、13/13独立采集，20987预热阶段0错误/取消（21导出warmup error标志），正式34119成功、515宽限取消、0正式错误，平均TTFT10.631683s超10s，TPOT40.024480ms，固定T471771.03、输出3508.73/GPU，固定7b7ba0e6…。C1894实际达标T484802.64，高并发边界与历史C1280实测最高吞吐520983.62分别保留。C1895实际90个有效物理样本，后600s60个，平均running1488.25/1536=96.89%、waiting519.80，57/60任一rank满且有等待，八rank各最大192。C1895对C1894实际共同源最小重频32797，长度标准化TTFT+8.204%、TPOT+0.519%，物理完成加权queue8.95845→9.72369s，与固定TTFT增加.802s同向，原始T下降2.688%。冻结局部/高档模型均预测失败，实测验证SLO判断，实际误差保留。依用户新顺序，后续开启多模态与2TiB共享池，原纯文本性能证据独立。

旧O6a多模态近似SWA共享候选实际目标旧镜像23/23纯CPU/CLI导入及参数预检通过8243f091…，实际旧外层视觉wrapper源确认decoder_replay_layers由language_model转发。多模态独立七层profile观察器真实目标CPU 17/17通过485637c4…。实际TP4/TP2旧Dynamo镜像支持 detailed_trace_annotation=True，原GPUWorker确切阶段/形状注释已核，两个独立profile-only真实候选均从历史同配方验证所有原参数与GPU映射，仅增诊断采集，实际manifest aeb3484a…/2db9bf8a…。功能门禁随后重新验证真实语义、视觉、API、前缀匹配与物理KV读写，实际多模态自身饱和点后再开展三组独立profile。

原O6a旧镜像开启多模态Python8与2TiB共享池首轮实际独立功能门禁未通过，未启动正式性能。真实池2199023255552B、8×112GiB KV、128单cacheable group、基础质量与usage5/5及observer smoke通过。API26/28，实际Anthropic两个HTTP400校验错误返回OpenAI错误格式；600图count_tokens真实400，实际decoded media累计716262400B超过旧默认715827880B。语义0/12因Python实际源码默认关闭VLLM_COMPUTE_NANS_IN_LOGITS并不注册corrupted_requests计数，首样本前终止，物理语义RDMA无资格。原全时段Graph audit包含建图前每rank8 eligible未FULL，实际ready后完整区间eligible均FULL，原失败保持并按真实时间窗口重验。真实响应、原源、池、observer隔离审计00ffe0c9…。

重新冻结独立attempt2，实际目标旧镜像29/29 CPU/CLI和四项API错误结构正负控制通过42df85d5…，实际绑定64eafb1a…。仅修正Anthropic validation响应路径，媒体解码预算768MiB满足实际600图原样本，语义诊断实际启用NaN计算及物理计数，Graph按真实就绪后完整日志窗口重验；正式生产配置保留API/媒体修正，NaN计算仅诊断。所有真实语义/读写/图像及正式SLO须新实测，原attempt1不改判。

O6a多模态共享独立attempt2实际API28/28、600图边界8/8、基础质量、usage5/5、observer smoke、实际ready后Graph/allocator与物理HCA均通过，2TiB/8×112GiB/128单cacheable group保持。12组84条真实语义/物理路径全部记录，12组canonical事实冷/暖/跨rank答案及reader逐token均正确，首logprob严格相等1/12。联合门禁仍仅1/12通过，真实11条首次跨rank正向读缺生成完成最后128-token块，producer PUT=H/128−1，H256因≤128旧配置策略实际命中0，其余H1024/1536/1664/2176/8192/25088/99328及自然续写实际命中H−128，source-local准确完整H。实际独立语义和raw计数对照保留3c4f52bf…/27d2049f…/be8bb20a…/1cdecced…。自然r2一条早事实改写负例物理零命中但回答沿用自然生成note中的旧事实，保存准确旧raw1593 tokens以独立新salt冷对照，后续验证不凭主观解释放行。

实际目标旧镜像store scheduler源码0ea5fad3…已核，完成回调存在原lookahead最终保存逻辑但无lookahead时提前return，正好符合本轮最后完整块缺口。独立下一轮仅以真实最终cacheable block边界、引用固定/释放、实际旧源码可验证方式修复最终decode保存，维持原近似SWA配方、2TiB/112GiB、slots、DSpark、正确性合同与原历史记录。仍须完整实际语义、物理读写、API及Graph重新验收，未进入多模态正式性能。

独立attempt3实际目标旧镜像38/38 CPU/CLI与真实旧store scheduler最终decode save方法9种H引用固定、八worker完成后释放及负例通过00e95afe…，实际绑定99a757fb…。完整真实旧O6a多模态近似SWA+2TiB共享功能门禁成功，实际receipt2974caf6…，API28/28、600图8/8、基础质量、usage5/5、observer及实际ready后Graph/allocator、物理RDMA、独立语义原始审计全部通过。两次旧natural-r2早负例完全同1593原token、新salt、真实物理零命中均复现旧答案EMBER，证据83c5d777…；按事先冻结条件采用新版自然producer指令，旧失败仍保留。新12组84条路径实际语义与物理联合全通过，包含H128/256/1024/1536/1664/2176/8192/25088/99328及两自然生成。生成源PUT=H/128，首跨rank正向实际完整外部H、GET=H/128、首reader额外PUT0，源本地完整，所有负例前缀及语义通过；H128按原bounded政策拒绝≤128复用。所有canonical reader逐token相同12/12，首logprob严格相等仅1/12，数值差异保留，真实语义/前缀/IO资格按授权合同成立。独立实际复核3023f6f4…。生产只使用实际通过的6个readonly来源、旧finalsave开关、768MiB媒体上限、Anthropic schema控制，诊断NaN计算及观察器在独立正式中关闭。

实际MM C1280第一正式plan v2在模型启动前纯CPU预检因locked.read需要Path、传str失败，原manifest4429213e…单独保留、未使用GPU，修正三处明确Path调用后v3实际预检通过、正式启动。同原AgentX 1.0.14/393轨迹/900+40协议、host loopback原hash router、2TiB共享池和112GiB/192slots/64K/cad96/DSpark5，按实际多模态C1280与后续并发确定新SLO边界；不能沿用原纯文本C1894作为多模态结论。

实际多模态TP1 C1280固定14/14协议与独立采集，14,174预热阶段0错误/取消（18导出warmup error标志），正式29,581成功、104宽限取消、0正式错误。TTFT15.310917s超过10s，TPOT12.656681ms、442192.80 TPGS、输出3589.60/GPU，固定d46e181e…。多模态自身高侧失败C1280，下一点1024。独立88个实际slots采样中running均值412.89、waiting65.07、任一rank满且等待0次；同C纯文本物理完成加权queue2.212→1.925s、prefill1.892→1.797s，local hit95.222%→95.096%、投机接受45.924%→45.937%。同源29,160条最低重频共同样本统计，长度标准化TTFT增加272.22%、TPOT下降44.35%，原始请求率下降16.27%，每请求平均token上升1.37%，TPGS下降15.12%。实际组件CPU分项Python API、EngineCore及GPU worker应进一步通过真实服务阶段计时、runtime及Kernel证据验明引擎外等待，原观测尚不足以明确归因。

原预热前实际Prom raw 348801B且8 rank请求计数全零，Python旧源operation labels在首次observe时物化，running gauges首次scheduler stats更新后可见。初始operation-only compact为空，旧全replay窗口审核pending保留。补充实际同身份完整rank scrape bracket在发送前及发送后包住900s，30个完整实际物理序列单调、全8 GET/PUT真实正增量、失败键0、发送窗内实际HCA读写收发正增量且CQE0；独立aed70052…。该证据直接建立正式发送窗物理资格，保留初始缺失系列、原审核与真实后续计数，不给缺失指标补零。共享2TiB池的原物理独立审核亦通过。后续相邻搜索在同已资格的多模态配方下继续。

实际MM C1024固定14/14协议和18份独立采集，11,339预热阶段0错误/取消（10导出warmup error标志），正式27,826成功、50宽限取消、0正式错误。TTFT9.372140s、TPOT11.435908ms、T420821.65、输出3398.22/GPU，固定703ac928…。实际共享全900s发送窗完整bracket da944c9f…全8读写正增量、0失败键及真实HCA/CQE通过。88个slots采样均有效，平均running358.26、waiting63.05、满且等待0次。多模态自身实测区间1024达标、1280超标，用户明确暂停继续并发点，优先直接C1280分段Profiling定位异常TTFT并修复。

实际正式原始客户端分段复算，原纯文本C1280、MM C1280及MM C1024的request start→server ACK分别0.006483、11.157770、5.475335s，TTFT分别4.107152、15.310917、9.372140s，ACK后差额4.10067、4.15315、3.89681s。HTTP请求发送仅0.284/0.343/0.330ms、连接开销小于0.001ms，credit→start约1.7/2.0/1.9ms。实际旧AgentX源确认ACK是成功响应头后recv_start_perf_ns，实际Python chat handler await渲染完成后才创建StreamingResponse。物理正式render histogram对应MM C1280 count29680/mean11.105919s（P50估计12.2816/P90 22.1618），C1024 count27868/mean5.415979s（P50 4.2407/P90 13.3834）。实际物理C1280前端TTFT15.052896s，与客户端相近；结合上述实测主要异常与renderer阶段对应，须进一步取得模板、普通分词、多模态预处理、executor排队与线程真实执行的分项。

实际旧源配置ModelConfig和EngineArgs均默认renderer_num_workers=1，共享普通render executor负责template/tokenization等，MM预处理独立单worker有运行时安全约束。目标旧镜像实际纯CLI原生产默认1，显式2/4/8接受且八API server不变，唯一自动变化字段为KV engine_id随机UUID，经过实际源和正负核查，原前两次全对象比较失败证据保留。实际分段诊断7个readonly观察源先核6个旧镜像原文件，目标零GPU CPU行为验证10/10通过0792e86d…。以原900+40请求、原已资格MM共享服务、选择1/64每API PID采样执行，记录HTTP及body、模板和分词实际enqueue→start→end/线程CPU、引擎阶段和首输出/SSE及事件循环；同实际hash request id关联客户端，不采集请求内容。独立diagnostic无正式性能信用，实际源与计划0a2989e5…。下一实际修复只在分段结果支持的因素上推进，保持先完成真实功能/语义与物理读写资格，再重新正式C1280。

C1280独立分段Profiling第二轮实际完成原900+40秒负载，30,243成功、112宽限取消、0阶段错误。实际采样694条，发送窗473条，完整有效463条跨全部8 API进程，成熟323条，692/694与实际客户端请求ID精确匹配且无重复，时钟与分段审计af56140b…及互斥队列归因c6ce8c1b…。成熟render 13.64s，普通executor排队13.21s占96.88%，执行0.23s；模板排队6.68s/执行0.00326s，普通tokenizer排队6.54s/执行0.227s。首轮诊断中间件在实际SageMaker bootstrap构建ASGI栈后注册导致八API一致退出，其失败raw与receipt保留；第二轮只调整诊断中间件注册顺序，真实未mock bootstrap CPU15/15。诊断采用独立候选，正式性能资格不计此结果。该实际根因明确为普通渲染执行器等待。

不能仅提高普通renderer_num_workers。实际旧生产共享tokenizer并发CPU混合fixture在8线程出现13605 ID被另并发请求8192截断设置污染。复用同镜像已有HF renderer线程隔离机制，在BaseRenderer完成原多模态processor初始化之后为普通tokenizer建立独立只读池，保持原单线程MM执行器。实际0GPU固定1214 tokenizer及三源44个混合fixture，每个1/2/4/8全部正确，批量wall 5.57/3.77/3.54/3.60s；选择4普通worker，工具实际最快。新的实际完整功能门禁目标CPU40/40、独立真实API28/28、600图边界8/8、48并发原普通prompt同候选参考精确一致、12组84路径canonical语义与真实前缀/物理IO、独立raw和Graph/allocator/HCA均通过，实际receipt148d9379…，collection9dfe83ce…。保留literal reader12/12和首logprob严格1/12，用户批准语义/物理合同。

后续独立Rust兼容前端实际HTTP/ZMQ CPU对照发现原Python literal输入的一项新正确性缺口。明确用户文本中的字面特殊角色拼写在旧DeepSeek线上路径因tokenize=False返回provenance.text、随后普通HF retokenize而折成角色控制token。12/12实际A4 prompt摘要与折叠模式相符，12/12实际Rust HTTP mock摘要与固定1214显式普通token provenance相符，独立证据323cda73…。通用ID序列中角色分隔控制应仅来自模板受信的结构字段，用户字面拼写应按普通文本编码。固定24组显式正确参考e318046d…（12 literal、12普通文本对照），保留原A4实际结果与旧折叠差异，后续三个前端新功能门禁统一验证真实ID、usage与角色控制数1，并另验真实KV读写、前缀以及语义。

按用户最新指示比较Dynamo、Rust、修复Python，在相同旧O6a TP1/DP8/EP8、112GiB/2TiB、DSpark5及固定C1280 AgentX900+40下优先评估。实际历史Dynamo1.7.1 worker包复制1408文件并逐源核验，旧目标首轮CPU兼容实际失败于libavutil_dynamo.so.61缺失；保留失败75437c21…，以历史实际同名ELF库及目标未安装的依赖分离验证。Rust新候选保持旧引擎协议兼容，实际本地194/194 engine-core-client CPU测试及13/13真实HTTP/ZMQ mock请求通过；独立真实模型完整功能、语义、物理及正式负载仍需执行。不能因CPU兼容或历史不同引擎正式结果赋予新候选可用性。

四普通worker隔离Python的实际C1280固定900+40在14:28:30.322Z发送起点、14:43:30.361Z停止发送，34,202发送、34,120成功、82宽限取消、0正式错误；独立固定协议14/14通过，TTFT5.51s、TPOT19.03ms、T502,433.87 TPGS/卡、输出4,031.20/卡，固定89af2eb0…。相对原MM C1280，T提升13.62%，TTFT降低64.04%；相比原纯文本T520,983.62仍有3.56%差距。真实827.68秒及最终891.65秒同身份物理区间全部8rank/88系列单调、成功37.06/s、生成4,148.88/GPU-s、实际local95.19%、external0.53%，存储GET3.05ms和PUT0.36ms、真实失败键及preempt/error/abort均0。补充原初始 operation-only 空系列的独立全发送bracket 286b52c1…通过，全8真实读写和HCA无错误。原A4该正式点SLO及物理证据通过，保留新literal provenance正确性缺口并冻结新候选修复后的正式同C复测，A4不用于新配方相邻饱和结论。

修复Python A6将模板角色控制和普通字面特殊拼写的token provenance分开，实际目标CPU46/46及完整真实11门禁通过795a99f0，24条正确参考和96条并发真实输入逐ID与usage匹配，12组84路径语义/物理读写、API、视觉、Graph和allocator均合格。两次同原正式配置C1280预热在初始1374请求约30秒中止，原始receipt2443e3d2和0083746a。两个实际预热raw各211/108条，成功111/104，HTTP500错误100/4，均未进入有效正式发送。实际router发送错误先于客户端全局取消，原Worker没有提前崩溃，保留原失败和完整原始证据。A4预热相近首波完成速度且TCPAbortOnTimeout增量为0，A6两次增量474/500，监听溢出与丢弃均0。

真实0.1.14 router使用reqwest 0.12.28，实际socket TCP_USER_TIMEOUT为30秒，HTTP request_timeout为14400秒。独立实际同版本CPU本机不读取8MiB请求体的负对照在30.597秒复现相同HTTP500。A6第二次被动socket观察20帧，实际读到两条router socket TCP_USER_TIMEOUT=30000，关联2073个端点，1161个阻塞段至少4秒，571个至少25秒。最高实际发送端约702MB未发送，接收端Recv-Q约144MB，存在同一接收socket在至少28秒内Recv-Q和bytes_received不变而发送未完成的直接证据。八API进程在初始32秒持续约8个CPU核，指向长时间请求体接收受阻。不能将实际无效样本当成SLO超标点，也不能单纯增加超时后宣称优化。新混合路径保留原两阶段普通渲染，对可能冲突的普通字面added-token保持显式provenance编码，实际本机2566词法控制、真实24输入参考、两条长源重建及多轮CPU检查通过。独立真实本机HTTP事件循环控制三臂72条请求全部成功，body-read均值原A4折叠0.546秒、A6强制显式2.590秒、新hybrid 0.577秒，p95分别2.408、6.911、1.166秒。新配方仍须实际GPU门禁和固定负载验证。

旧引擎兼容Rust前端须同时核对请求和输出协议、iteration details、投机/缓存统计、utility方法和实际旧supervisor启动JSON。新旧统计差异不能制造不可观察的验证token零计数。实际旧spec_decode/metrics.py 35e0a709没有num_verified_tokens，旧二进制在实际旧schema模拟HTTP/ZMQ响应因该字段缺少导致dispatcher退出。新候选仅在明确旧wire模式处理旧统计并保留新接口的严格解析，实际195项CPU engine-core-client测试及20项真实本机HTTP/ZMQ通过，真实旧target的5种请求解码包含BF16图像multipart。A5-v3实际完整模型门禁中唯一失败为本地prefix reset，API、视觉、120正确IDs、84共享路径、usage和Graph都通过，原89f92949保留。实际运行旧supervisor JSON未转发已明确设置的VLLM_SERVER_DEV_MODE=1，Rust dev mode默认false。旧实际reset_prefix_cache(bool,bool)与新Rust位置参数一致。新A7只在旧实际supervisor转发该明确配置，保持原二进制和算术，真实目标CPU47/47，实际完整11项模型门禁443aac80全部通过，reset HTTP200 success=true，八rank缓存清零，12组语义和物理及正确24+96全部通过。

Rust A7真实同旧O6a TP1/DP8/EP8、原hash路由、DSpark5、192 slots、65536 batch、cadence96、完整多模态、112GiB GPU KV及2TiB共享池。实际同C1280 900+40正式固定14/14，14,174预热阶段完成，正式35,381成功、87宽限取消、0正式错误。Total TPGS 524,324.70/卡，输出4,178.12/卡，TTFT4.25秒，TPOT20.64ms，P90 interactivity15.79，固定7479970d。原实际完整共享窗口独立8a6b9765通过，全窗口物理证据及真实rank验证成立。90个正式slot样本覆盖有效，平均running629.16、waiting106.91，无rank满且等待。相对原MM T442,192.80提高18.57%，相对四线程A4 T502,433.87提高4.36%，相对原纯文本T520,983.62提高0.64%。当前同C1280达到51万挑战，保留Python hybrid和Dynamo实际同C对照以及获胜配置自身相邻SLO边界作为后续独立验收。

Python A8 在 A6 两次实际首波 HTTP 发送失败后，以字面 added-token 安全检查区分两条模板处理路径，普通安全输入保留原来的两阶段异步渲染，可能冲突的字面拼写及特殊处理参数使用明确 token ID。实际旧目标 CPU 48/48、真实完整门禁 f3f757ad…、24 项正确输入与 96 条并发请求以及 12 组 84 路径语义、前缀和物理 KV 全通过。C1280 同原配置完整预热14,174成功，正式固定900+40秒14/14，34,576成功、0正式错误，Total TPGS 507,897.15/卡、输出4,091.13/卡、TTFT5.49秒、TPOT18.38ms，固定927213f9…。完整实际全发送共享IO独立证据551d5e2c…通过。在相同负载下，比原 A4 T502,433.87提高1.09%，相比已合格Rust A7 T524,324.70低3.13%。

A8 同实际被动TCP采样45帧、1,745个端点配对，真实router socket仍使用30秒TCP_USER_TIMEOUT。与 A6 第二次失败中的1,161个至少4秒和571个至少25秒接收阻塞段相比，A8两项均为0；首2秒对端接收队列及发送未完成同时为正的连接数从1,117降至371，首4秒从1,093降至0，首30秒从662降至0。实际八个API进程CPU占用从约7.97核提高到20.32核，独立证据9c5c7123…。A8实际C1280客户端到响应头ACK平均0.805秒，Rust A7为0.00673秒，原MM单线程为11.158秒。在原配置、实际前端修复与真实固定负载之间构成可复核的因果证据。禁止以增大超时替代接收端消费问题修复。

Dynamo历史1.7.1 worker与已核验的1.8 frontend在旧O6a真实目标完成隔离依赖及6项CLI兼容验证。首次实际完整门禁中，28项API共26项通过，两个Responses thinking-on HTTP200但未返回reasoning item，实际输出usage记录24个reasoning tokens。图片8/8、正确24+96输入、基础quality及八卡112GiB/2TiB几何通过。原始整数token语义发现请求HTTP400，未形成真实语义或正式性能资格，原实际失败receipt efa653d0…及316件原始inventory保留。实际1.7.1注册源码缺少原合格1.8前端读取的Responses runtime data开关，目标独立实际CPU证明添加 `responses_emit_raw_reasoning` 字符串true后仅该字段改变，全部6项通过。原Dynamo原始整数prompt直接使用ID数组，API范围不含 `add_special_tokens` 字段，新诊断wire删除该字段并保留实际ID、usage、rank、语义与物理计数检查，HTTP错误正文完整保存。再次执行完整真实门禁后才能纳入C1280正式对照。

Dynamo第二轮实际全功能门禁通过，receipt6a73555f…、独立原始语义审计5c60ea97…，28项API、8项视觉准入、正确24+96输入，12组84条语义、准确前缀、真实跨rank IO和HCA、usage4/4、服务Graph全部合格。首次正式启动仍因读取几何注册日志的时间竞态退出，早期记录只有7 rank实际注册，终态原始worker日志54f5c5e7…证实rank4随后登记，实际全8 rank均为112GiB、120259054080注册字节及949014块，和真实门禁逐值一致。原无效receipt c7893509…保留，独立attempt2仅在原几何就绪条件上等待完整8 rank预算及注册，原严格判据不变，实际运行源码e5912adc…。

实际Dynamo C1280同原900+40正式，预热14,174成功，正式32,768成功、90宽限取消、0错误，固定14/14，T481,101.63 TPGS/卡、输出3,870.64/卡、TTFT6.08秒、TPOT23.66ms，原始固定52e6396d…。实际完整共享窗口原审计通过，匹配哈希路由及原始请求ID一一对应、差值0，路由收证af0ce37d…。同C1280的三种已合格前端比较选出Rust A7，T524,324.70/卡、TTFT4.25秒、TPOT20.64ms；Python A8 T507,897.15/卡、TTFT5.49秒、TPOT18.38ms；Dynamo T481,101.63/卡、TTFT6.08秒、TPOT23.66ms。三个实测点均具备实际功能、固定协议、物理IO和SLO资格。实际请求到响应头ACK均值Rust 0.00673秒、Python A8 0.80488秒、Dynamo 0.26308秒，保留实际会话及引擎运行差异。Rust同时满足51万挑战与最高实测同C吞吐，采用该相同多模态/2TiB部署继续自身相邻并发搜索，C1888首测依据原纯文本实测曲线的条件点选择，预测不替代真实SLO。

胜出Rust完整多模态共享配置自身C1888实际900+40固定协议14/14，预热20,909/0/0，正式37,113成功、290宽限取消、0错误，T523,612.71/卡、输出3,966.60/卡、TTFT7.95秒、TPOT36.54ms，固定f37d0814…。原整轮共享IO物理验收通过。相对其自身C1280，实际吞吐相近，C增加47.5%；成熟末600秒60组真实10秒槽位采样平均运行1,525.15/1,536（99.29%）且等待406.1，59/60样本至少一rank满192并有等待，八rank均实际达到192。槽位压力事实明确，仍有SLO余量。原纯文本C1888条件迁移在此前预测9.55–9.73秒，实测7.95秒使预测需要修正。下一真实C1984用于寻找高侧边界，保持旧配方原全部参数，其他理论估计不替代实测。当前实际最高已测达标C1888，尚未闭合自身相邻边界。

Rust自身C1984固定协议14/14有效，预热21,968/0/0，正式37,198成功、382宽限取消、0错误，T521,146.06/卡、输出3,943.06/卡、TTFT10.237秒、TPOT36.95ms，TTFT超10秒门槛，固定dc952698…。原完整共享IO验收仍通过。末600秒实际59样本，平均运行1,529.08/1,536（99.55%）、等待540.34、59/59存在至少一rank满槽且仍等待，八rank均达192。C1984相对C1888实际完成加权引擎queue 7.12766→9.40848秒，差2.28082秒与实际全客户端TTFT增量2.28250秒相近；共同ISL/OSL重权TTFT增28.61%，TPOT增1.05%，T降0.47%，吞吐已近平台。当前实际区间1888达标、1984超标，条件两点插值根1974.05用于选择下一C1968，预估TTFT9.856秒及真实波动不确定性保留，实测才决定边界。

C1968原始启动在创建任何候选容器之前被既有原始7200秒启动与3600秒AgentX的15000秒保守资产预留门槛拒绝，真实无attempt且全8空闲；原journal40aa5f30…、原manifest1e947741…保留。实际拥有的授权窗口仍有12,602秒，连续相同高并发候选的真实启动、预热、正式及清理约54分钟。独立时间边界候选仅调整资产门槛至5,400秒并绑定实际75分钟Systemd限额、原硬停止时刻、原资产及生产源码、原失败和旧新manifest；真实preflight80d3aba3…通过，仍保持原4200秒readiness及完整900+40负载和原合同。前一预留失败不计SLO点，也不改变任务窗口，后续需要以真实测量收敛。

独立时间边界候选Rust C1968实际完成原完整900+40，14项固定协议有效，预热21,788/0/0，正式36,212成功、593宽限取消、0错误。T505,111.53 TPGS/卡、输出3,723.90/卡、TTFT10.501秒、TPOT38.36ms，固定d13d77b6…，TTFT超门槛。原整轮跨rank共享KV物理验收通过，实际槽位90组有效；末600秒60样本平均运行1,514.52/1,536、等待551.7，58/60有rank满192且仍等待。C1968相对C1888同源重权TTFT增32.01%，实际引擎队列由7.128秒升至9.706秒。原C1968预测9.856秒比实际低0.645秒，且实际C1968 TTFT高于C1984，体现请求分布和运行波动的非单调性。保留真实最高已测达标C1888和最近超标C1968区间，最高实测达标吞吐仍为C1280的524,324.70 TPGS/卡。当前授权窗口内先完成历史TP4 C576、TP2 C1097和新配方Rust多模态TP1 C1888独立七层Profiling，后者仅绑定实际开放区间下点，不能记为精确相邻饱和点。

历史TP4 C576独立七层诊断首次实际未完整：预热6,383/0/0，首轮实际两个worker开始HTTP200，8个实际物理GPU trace与2个frontend trace文件都已写出，GPU实际48步自动停止、frontend实际停止成功，双worker HTTP stop仍在30秒超时，控制端未收到完成确认而中止。原失败receipt54d6043a…、实际10 trace文件190,484,226B、原始Compose 33,819条选定marker及原物理身份完整收回。真实DCGM 8卡通过，SM active65.70%、occupancy32.52%、Tensor active11.05%、DRAM active19.56%。原全8 CUPTI PM门禁因GPU1实际Start API内采样早于API返回后anchor失败；独立严格共同内部窗口排除GPU1三个边界样本，28.6311s、全部GPU覆盖>99.97%，HBM读1129.27/写533.81 GB/s/卡，原失败及独立内部窗口资格分别保留。首次诊断并非完整900秒，未升级历史正式吞吐资格。

历史TP2 C1097独立诊断仅将实际HTTP stop等待30→90s并绑定上述原失败，实际固定900+40秒及原部署不变。预热12,142/0/0，诊断11,800成功、759宽限取消、0错误，实际五轮捕获（计划七轮）所有worker文件及停止HTTP均通过，最长69.802秒。原CUPTI PM未通过、DCGM通过，诊断固定T148,696.41/卡、TTFT19.362s、TPOT66.071ms，SLO失败，仅作观察器干扰下的诊断数据。实际receipt1d642ddd…保留。选定的Rust多模态TP1 C1888开放区间诊断08:11:54启动，绑定真实C1888 PASS/C1968 FAIL及实际TP2停止耗时；绑定实际剩余至少4200秒的窗口，运行65分钟unit，针对Rust stop HTTP仅延长至90秒，严格确认不变，900+40负载与原生产配置不变。实际bound manifest 7ffd8622…，最终观察器及功能物理数据仍待采集。


### 2026-12-29 实际七层诊断与原生TP1下一步

TP4 C576 实际重测完整900+40秒，预热6,383/0/0，诊断6,049成功、699宽限取消、0错误，计划七轮中六轮真实全8 GPU trace、frontend trace及停止HTTP均通过。完整八卡CUPTI PM、DCGM通过原门禁。实际499个TP域对齐组，129纯解码、370混合，纯步max-rank linked GPU union39.40ms，混合200.16ms；混合通信类别exclusive51.70%，FlashInfer two-shot allreduce和NCCL分别占rank-sum GPU union43.62%与7.37%。成熟无PM/Torch目标40层FP8参考MFU5.6721%，完整PM共同28.36678秒内每卡HBM读1140.59、写512.19 GB/s，同窗逻辑MFU5.67077%。保留原首轮停止失败、独立严格内部PM窗口及完整重测的区别。完整七层独立实际证据76451ff1。

TP2 C1097 实际五轮共851个TP局部组，纯223、混合628，纯max-rank GPU union53.587ms，混合190.579ms，混合通信exclusive32.88%。成熟参考MFU9.80006%，独立原始PM严格共同29.08096秒每卡HBM读1474.977、写526.739 GB/s，同窗逻辑MFU10.5099%。原全8 PM门禁失败保留。实际Trace External ID、独立launch correlation与CPU包含区间复算证明TP4/TP2混合BMM分别118,400/100,480次直接关联`vllm::moe_forward_shared`。TP4/TP2该BMM混合rank-step union 11.52%/20.81%，纯步33.27%/42.55%；纯步Graph launch关联身份不同，其专家算子归因使用与混合步直接关联的相同kernel符号。TP4实际两worker选择FlashInfer TRTLLM MXFP4/MXFP8专家，TP2与其使用相同830607目标镜像。实际源与关联证据b1d5c41c。不同拓扑的rank-sum及TP域结果各自保留统计范围。

原Rust多模态TP1 C1888首次完整诊断25269成功、364宽限取消、0错误，原90秒停止控制失败。真实8卡gzip trace约00:53:17–27Z写完，统计表直到00:55:57–56:37Z才完成，实际wrapper.py ab1c4ce0先执行profiler.stop导出，再同步计算key_averages与device-time统计表。第一次25269/364诊断和原控制失败保留，首轮254个八rank实际内容对齐组全部mixed。只关闭诊断派生表`torch_profiler_dump_cuda_time_total=False`的同C重测完成900+40秒，原gzip/256迭代/90秒停止、推理与业务参数相同。真实三轮全8卡文件和HTTP 200停止（23.803/59.330/54.851秒），24份原始trace共2,248,727,267B，独立核验763实际组762 mixed、1 pure，无有效同形配对。后四轮受实际顺序时间限制，计划7轮覆盖不完整；末次stop跨实际发送窗19.886秒，原严格窗口失败保留并按实际交集复核，clean与mature窗口有效。实际diagnostic T283589.07、TTFT15.659、TPOT58.762，观察器影响下不纳入正式性能。实际manifest a34dd74e，独立trace b82c246d。 独立实际Trace确认763组CPU区间与关联GPU范围全部在发送窗内部。762个mixed全样本最大GPU union均值266.23ms、中位135.73ms，14个超过1秒的组均是七peer GPU融合算子长时间等待、一rank GPU短而CPU跨度长，12次紧随相邻组出现多秒Gloo。单独保留原全部样本、748个亚秒组及736个剔除14长步和12相邻Gloo组的诊断分层；后者GPU union141.82ms、下一步148.77ms、MegaMoE独占69.85%，接近首次首窗148.62ms/156.20ms/69.80%。实际分层证据77605c7d；长时融合暴露可能包含同步等待与Profiler扰动，不能视为专家GEMM纯计算时长。

两次实际MM C1888成熟阶段分别3564/3585及3771/3794个scheduler rank-step满192槽且仍等待，实际平均running均约191.79/192、等待约54–56/rank，真实allocator共686844/726830次零失败。第二次成熟参考MFU19.5001%，Graph 3989 rank-origin步骤FULL0/NONE3585/PIECEWISE404，本地decode eligible1387而全局eligible0，PIECEWISE padding63.29%。完整原8卡CUPTI PM共同28.61453秒，每卡HBM读885.374写422.139 GB/s，同窗逻辑MFU19.24957%，DCGM SM active96.33%、Tensor active22.38%。原HCA发现一个`rx_write_requests`计数负差，原单调审计失败保留。独立实际OFED IFC32位与加载模块两条查询路径的BE32读取和零扩展指令证明硬件值宽度；同设备连续、实际端口接收22,424,906包且无所选重置事件，一次回绕增量11,472,340而再多一圈超出物理包数上界。独立补充诊断215828f6通过实际2TiB、双HCA、真实全8 rank GET/PUT及零失败键；不能绝对排除任意未观测外部单计数器重置，原失败和补充口径均保留。首轮真实MegaMoE融合类别独占占比69.80%，TopK相关1.04%。实际旧合并scheduler的稀疏`prefill_cadence_deferred`只计waiting admission held-step break，该计数为0；running chunk及capacity escape尚待独立观测。

实际源约束支持TP1作为重点：旧模型TP>1+EP+MegaMoE启用sequence parallel，compact decoder replay排除SP；TP1才可采用layer20全部行写KV、后续只处理128-token尾部的既有机制。GPU Engram peer-table亦需TP1且DP group>1。历史外置TP2/TP4与旧原生TP1的引擎、拓扑及同步配置差异同时存在，吞吐差额不得直接归因单一因素。实际工具AISim 20,160组合形状，扩展真实context上限262144。TP4 499组6时间窗与TP2 851组5窗的阶段平均GPU union留出误差5.720%/8.95%，下一步间隔45.169%/36.87%，工具排名必须经实际正式验证。实际TP1 mixed 254组每4步合并一次prefill的静态token cap可行率约87–93%，每8步仅14–30%，16至96步为零。后续明确观测capacity escape，再用受控小cadence候选验证。

保持已验证的原Rust A7配置和同一AgentX负载，继续1888达标/1968超标的实测相邻边界，C1928正式于10:57:15实际启动，结果待收证。原A7 C1280最高有效实测524,324.70 TPGS/卡。随后在真实相邻下点完成关闭派生表及独立cadence观察器的诊断。A9单变量候选仅192→224 slots，已准备完整功能/物理门禁与实际同并发比较；模型的理论条件进展率改善仍需实测，当前尚未部署。


### 2026-12-29 同并发224槽实际验收

后续实验优先级已调整。用户明确取消C1928预热并停止补测原TP1精确相邻并发；实际11:22:31.457结束，最后1,950/21,349预热返回，0错误，未进入正式900秒。原SystemExit143、全8空闲及无清理异常原始证据保留，C1928不计正式。当前1888实测达标、1968实测超标，开放区间明确保留。以既有TP1与TP2的真实瓶颈、有效C1280/C1888对照优先推进单变量收益，显著实际改善后再考虑更多并发。

A9保留原A7版本与全部实际源、Rust前端、原显式Graph列表、65536 token budget、DSpark5、cadence96、112GiB GPU KV与2TiB池，只将max-num-seqs从192调整到224并使用新的缓存命名空间。实际目标旧镜像CPU48/48、最大活跃槽224、实际解析最大decode Graph1344行（原1152行）通过，CPU实际凭证848fc332、绑定5ac169ec。真实完整11项功能门禁全部通过，实际12组84条语义/物理KV路径、120条正确提示token参考、API、图像、reset、每rank usage/Graph/allocator、共享RDMA均通过。实际全8rank 112GiB/949014 blocks及128单元，真实2TiB。实际完整门禁凭证9a04dcf2，独立15/15复核1da88c07；实际同源挂载哈希和CLI比对仅目标槽参数与隔离命名空间不同。A9 C1888正式同C于11:43:14启动，计划f02ce334，后续实际固定结果见下。独立被动HCA连续监控保留原始pool mark发布、实际设备/boot/driver和60s双HCA计数，原单调门禁保持；只有遇到真实源已证明32位的计数负差且实际时间/物理包数范围足以界定一次回绕时，另作严格补充审计。

实际对照基准明确保留：公开纯文本TP1 C1280有效T520,983.62、A7多模态C1280有效T524,324.70；公开纯文本同C1888有效T490,864.24、A7多模态同C1888有效T523,612.71。所有有效点独立固定14/14通过；224槽的同C1888增幅分别对A7单变量与公开参考复算，保持实际TTFT/TPOT门槛。

真实旧部署的MegaMoE padding源码实际文件SHA d004c6e3，目标镜像`VLLM_MOE_SKIP_PADDING`未显式设置，实际A9启动无覆盖，原固定版本envs.py默认1；真实`prepare_megamoe.py`对padding token expert IDs设置-1、weights0。Graph padding行暴露不能直接视为同量专家算术。实测762混合组当前prefill PIECEWISE上限8190仅6.04%组大小兼容，条件扩大至12288虽约48.29%兼容，但全rank外层行暴露约1.594倍；16384及24576分别约1.95与2.65倍。保持原始真实shape、实际模型padding mask、运行时kernel/同C性能证据，优先避免过大Graph与盲目cadence强制。


A9 C1888实际完整900+40正式终态固定14/14，预热20,909/0/0，正式35,818成功、346宽限取消、0错误，原固定f1584a22。Total TPGS495,182.02/卡，输出3,730.22/卡，TTFT6.42184秒，TPOT43.0324ms，SLO通过，原物理共享全发送窗门禁通过。独立被动双HCA 53次连续性采样完整，无回绕补充需要。相对同C原A7，T下降5.43%，TTFT下降19.26%，TPOT增加17.77%；相对公开文本TP1同C原490,864.24仅提高0.88%。实际34894共同来源长度标准化TTFT下降19.15%、TPOT增加17.79%，队列7.128→5.406秒，prefill .817→1.008秒，实际local hit94.88145→94.79201%，draft acceptance45.52893→45.51997%。真实同一C 10秒成熟槽位A7比A9 running1525.15/1536→1698.08/1792，waiting406.1→286.81，A9 55/59样本仍至少一rank满224且等待；A9在约+310/+320秒出现短时running598/641，waiting1407/1400，+330秒恢复1718/397，原A7同波段更轻。实际共同来源与物理资格完整；排队改善并未提升总吞吐，保留A7，停止增加A9并发点。

下一轮仅以原A7同C1888独立900+40诊断，保留四个实际观察挂载并对throttle请求、capacity bound、DP defer/capacity escape/no-decode、running与新接纳prefill、更新set/clear及槽位有余预算等计数明确初始化。当前不启用Torch、CUPTI或DCGM profiling，仅使用普通运行中的低开销计数与独立完整负载。实际旧镜像零GPU target19/19、实际计划6500d163、12:37:51已启动。基于两次真实混合形状窗口，期望下一项候选为全局同步容量逃逸周期2，仅在实际计数证明原容量逃逸主导时推进；原常规cadence96、无运行decode时的前进保证和关闭新开关的既有行为保持，经真实完整语义/物理门禁后再以C1888对照。该源码候选尚未部署，实际吞吐和SLO未知。


### 实际容量逃逸诊断与槽位型周期2候选

原A7 C1888独立低开销cadence计数器诊断实际完整900+40秒，20,909预热全部完成、0取消/0错误，无Torch/CUPTI/DCGM Profiling。实际固定发送05:09:33.090132–05:24:33.090130 UTC，原始实际结果与物理共享验收通过，诊断性能T504307.13、TTFT8.7844秒、TPOT37.4396ms仅供诊断。严格物理全发送窗cad0b3e5，原始实际scope与完整计数6c2a7204，全8rank实际成熟600s内独立包含584.178–586.230秒/卡。全窗95405 rank-step中94413请求限流，31224容量逃逸、63180延后、9无运行decode；成熟32438 rank-step中32102请求限流，30803容量逃逸（95.9535%）、1299延后，31117容量更新set中31058实际满槽等待、31053实际在满槽等待时仍有token/input预算（99.7943%）。实际成熟本地Prefill计算19200 rank-step。此前稀疏waiting-break单计数不足以说明全部策略；此轮实际源码明确每步零字段和分区，真实初期预算耗尽与成熟槽位限制分开验证。

实际决定优先测试槽位型容量逃逸单变量周期2。候选保留原192 slots、Graph显式列表、65536 token budget、DSpark5、cadence96、2TiB共享池、Rust前端和原路由，仅基于上个真实release步记录“活跃槽位已满并等待且token/input预算尚有余量”的容量原因，处于这一状态时每两个同步全局步允许一次逃逸，奇数步在有运行decode时保持prefill延后。真实token/input预算耗尽、无运行decode及原常规cadence释放仍沿用旧策略，默认关闭完全保留原行为。候选实际gate scheduler e89b6452、production scheduler9b9cffb2、core17822ab5，旧实际gate/production对应源分别精确派生，统一语义/物理和真实固定C1888结果待验收。实际原始counter+physical proof绑定新provisional94f834df，源模板15/15本机检查通过。独立实际逐时段计数35d67663表明+0–270秒逃逸0.65%、run44.04/rank，25.67 rank-step/s；+300–330秒逃逸100%、run189.83/rank、2.75 rank-step/s，+350–900秒逃逸95.69%、slot+budget-left99.88%，明确记录实际阶段切换，成熟6,186,528次KV分配零失败。实际旧目标生产源13/13通过0c7084f9，完整CPU51/51通过45fe56a5、bound00e6c8da，实际完整功能门禁于13:34:16启动，性能结果待验收。保留全局容量逃逸变体源备选但未部署。

### 2026-12-29 槽位型逃逸候选正式对照与Top5真实算子Roofline

A10完整八卡功能门禁独立复核19/19通过（2c509be7），同C1888正式固定14/14通过，36,169成功、323宽限取消、0错误，TPGS 510,338.82/卡、TTFT 8.61s、TPOT 36.69ms。相对A7 523,612.71/卡，吞吐下降2.54%，同源35,114成功样本的实际长度标准化TTFT增加8.20%，物理engine queue 7.13→7.71s。A7保持已验证最优正式配置，槽位型周期2保留为无吞吐收益的真实候选。用户要求先完成TP1 DP8 EP8成熟负载Top5真实算子Roofline，再继续优化，当前不补测精确饱和点。

A7 C1888真实900+40独立诊断原始三窗口24 rank Trace，完整成熟rank-sum累计耗时排序为MegaMoE M192 40.778%、M240 39.022%、FlashInfer CuTeDSL MXFP8 GEMM 4.165%、MegaMHC 2.508%、FlashMLA融合Prefill 2.487%，剔除已识别的26个观察扰动组后排序相同。两种MegaMoE同一实际第24层的八卡物理路由及形状分别2,048和1,536行/rank，独立四窗口实测24个全rank匹配组；同形状输入索引与权重由真实路由记录提供，独立kernel重放的激活及模型权重数值为合成。实际GEMM M1152/N5120/K8192由八rank真实Graph operand记录及相同符号、Grid、Block、寄存器、SMEM验证，FlashMLA实际8192 Q、64 heads、512 dim、640稀疏索引和KV53183行由真实独立采样的整数索引与长度提供。实际代表形状与原Trace中的独立观测差别保留。

实际NCU 2026.4.1 GB110上BF16、FP8、MXFP8×MXFP4、TF32、FP16各两已知工作量校准全部通过，硬件计算计数比例1.0。MegaMoE共享内存kernel replay发生实际ContextSaveFailed，使用8个独立进程树、TCP communicator和lockstep应用重放成功，56个真实进程回执/形状/物理接收数及8个原生报告分别绑定每种形状。原生报告mangled符号用GNU c++filt逐卡完全展开与原Kineto符号一致，所有非名字CSV字段、单位和计数保持。NCU原始rank时延存在严重工具同步等待；M192单pass HBM重测各卡读写计数最大差异0.384%/0.920%，而单时间pass及额外启动barrier仍存在时延偏斜。三次Application Range Replay未获得有效范围。保留原生计数、时延与失败；另以同一实际物理路由、相同目标、统计指针关闭、20个八卡同步ordinal实测CUDA Event的max-rank中位566.42us/599.52us，作为实际独立计时与硬件计数组合计算的条件Roofline点。M192/M240实际八卡总算术5.850/5.255 TFLOP、HBM读8,459.17/8,383.20 MB与写1,546.68/1,392.35 MB，NVLink实际TX859.205/805.298 MB；条件每卡算力1,290.95/1,095.66 TFLOP/s，原Tensor active指标受重放扰动。其余三项同一原生NCU报告的真实时间37.50/76.26/573.79us、算术108.72/4.09/692.54 GFLOP、HBM读46.93/163.90/630.32 MB与写10.96/139.72/230.77 MB。最终五项独立源与计数审计1cebb0c8通过，基于实际公开峰值、实测带宽及同目标时间的条件理想加速上限约2.04/2.29/1.55/2.01/1.87倍，不能直接认定为服务吞吐收益。

真实MegaMoE scheduler的有效行对齐16，真实八卡硬件Tensor FLOPs完全匹配实际专家接收数的16行对齐算术量，M192/240真实比逻辑量增加3.72%/4.29%；按完整192/240 tile统一计为实际专家计算开销会高估。实际Layer24每rank接收量明显偏斜，CPU实际源默认EPLB策略的四窗口交叉held-out计算显示零冗余专家放置候选Layer24条件最大rank FLOP约降至0.585倍，Layer19未显示稳定收益。后续优先检查旧引擎实际EPLB支持、真实非identity专家重排、语义/物理完整功能门禁及同C1888固定正式对照，从实测确定优化效果。原请求路由及共享池策略保持。

### 2026-12-29 实际旧引擎专家迁移资格与算子对照

A11仅启用stock EPLB R0，正式固定window_size1000、step_interval3000、use_async=true、num_redundant_experts=0及default policy。旧镜像实际目标40层×384专家、每卡48物理位置，Draft 3层×128专家、每卡16位置且不参与目标EPLB。首次真实功能门禁因旧EP权重预过滤日志检查停止，旧源明确在启用EPLB时跳过该过滤。新增观察检查按实际本地成功加载的权重/scale分片、CUDA形状步幅、非零样本和物理rank/PID核实完整分区；第二次实际16份postload和独立5/5复核通过（cc23748f），目标92,160个必需分片、Draft 2,304个，第二次门禁失败来自新检查错误绑定了镜像底层loader，而实际继承了已认证A7的只读loader789b89e3。两份实际源码启用EPLB的早返回一致，修订实际生效源绑定，原失败保留。

第三次实际稳定v0、全八卡非identity v2与13,303个跨GPU专家层位置移动、迁移前producer/cold及迁移后H1024外部、本地、cold物理语义均通过，原采样程序因后续合法异步首层v3开始而要求最终固定映射失败。第四次稳定v0和64个实际驱动请求HTTP200，全部v0/1/2/3真实原始记录，完整v2实际移动13,454个位置；观测循环拒绝最新奇数版本，未选取已全部提交的真实v2，事后独立实际原始复核bb2423fd/041d26e6。修订门禁从全八卡连续原始日志选择最近完全提交的偶数版本，仍要求真实非identity跨GPU迁移、同一8 rank/PID及严格迁移后的语义/KV物理时序。后续合法首层提交允许继续；旧失败保留，不得由部分门禁晋级。

第五次实际CPU56/56（02f64587）与完整新功能门禁a19ae375通过，原API/图像准入/质量/渲染、12组84条真实语义和物理共享KV、usage、observer和RDMA，以及新增16份权重分区与重排检查全部通过。稳定v0后真实完整v2迁移13,458个跨GPU专家层位置，实际后续v3首层更新保留，三条H1024外部、本地、冷路径的语义/物理正确性和顺序通过。独立原始证据175d429d核对32个完全实际map及5条前后请求的原始HTTP/Prom、全部连续时序及真实物理读写。门禁专用256/256迁移周期与三个观测overlay不带入生产。正式旧stock配置同C1888实际计划2a82a927，保持192 slots/1152 Graph、64K token budget、cadence96、DSpark5、112GiB KV与2TiB共享池、原Rust及请求路由和900+40 AgentX。

同实际Q8192×64×512和640稀疏索引fixture，实际旧FlashMLA融合与拆分BF16核心进行独立GPU数值/时延对照（b18b5730）。Eager融合601.376us、拆分core752.352us（慢25.11%）、完整拆分原型8692.4us；固定Graph融合584.992us、拆分core735.184us（慢25.67%）。维持原融合实现。该结果不作为服务SLO或吞吐结果。

实际旧CuTeDSL/CUTLASS MXFP8相同12种从真实服务观察取得的形状和相同合成值量化布局，实际12/12数值及24份单调用原始trace独立复核ef875078，输出样本相对L2差异均为0。CUTLASS eager事件加速1.026–1.254倍，但两个M1152原Graph锚点固定Graph加速仅0.785/0.929倍，真实GPU kernel加速0.829/0.918倍。成熟M5245/14902、N32768、K1280实际独立GPU kernel加速1.080/1.102倍，固定Graph1.071/1.090倍；N4096、K1280收益较小，M14902/N25600/K6144固定Graph回退至0.963倍。Eager事件收益部分来自GPU间隔中的主机launch。不能全局停用CuTeDSL；后续真实同形状模型/调度下仅考虑源绑定的窄条件切换，并在正式对照前验证实际API和完整语义/物理合同。

A11正式attempt1实际预启动失败15c1e717，尚未启动AgentX。继承的A7旧EP过滤日志判据与stock EPLB跳过该过滤的实际行为不符；原真实日志a38cb5e5具有八个独立DP/EP rank的模型加载48.57–48.58GiB、target-only EPLB、DSpark99参数加载、NixlEplbCommunicator及真实rank proof。依据此前实际16份完整权重分区、真实当前模型加载、stock生效源和实际过程证据修订判据，离线10/10正负复核ec8c0713通过。原失败receipt/manifest保持，使用同候选attempt2新manifest b6f3b3d8，性能配置不变，原正式窗口不赋予失败预启动信用。

同C1888正式attempt2固定14/14通过（8b785242），20,909预热全部完成、零阶段错误/取消，35,567正式成功、425宽限取消、零正式错误。实际3,710,343,339输入和27,964,718输出tokens，固定940.001729s，Total TPGS 497,114.52/卡，Output TPGS 3718.71/卡，TTFT9.316985s，TPOT37.71646ms。同C A7 523,612.71，下降5.06%，TTFT增加17.13%、TPOT增加3.22%。真实固定数据与原导出汇总的929.98323s/502,469.82 TPGS分别记录，固定验收采用完整usage和940.001729s。真实同来源坐标最小频次34,598条，标准化TTFT增加17.18%、TPOT增加3.09%，完成速率效应解释约81.93%的TPGS下降；物理engine队列7.128→8.455s。A7保留为当前实测最优，stock R0 async专家放置在同C未显示吞吐收益。后续以原A7进行真实稀疏Indexer输入元数据诊断，实际旧source的dense MQA分块预算512MiB及真实候选路径限定。严禁把算子调用数减少等同服务吞吐收益，必须先复现实际512计划、独立算子数值/时延/内存后选择可验证候选。
 实际stock async worker源码eff5165a与全量原worker日志独立核验2048bfa6，真实预热1次及正式4次40/40层迁移均完成，正式四次异步迁移墙钟12.18/10.57/11.37/13.74s；这些并行时长没有直接认定为请求阻塞时间。导出剔除的13条为实际预热InvalidInferenceResultError标志，正式错误计数仍为0；正式10条单token输出未产生可用TPOT。

### 2026-12-29 实际Indexer分块预算与TP2配对集合通信

原A7独立C1888 900+40诊断在实际四个成熟窗口采集123组真实整数元数据，早期Indexer L2/8/14全部96/96（四窗×八卡×三层），L20实际27组。真实旧sparse_indexer.py aa9a53f7 与indexer.py b8beef26的预算及宽度下限8192绑定；实际原始512MiB规划96/96完整重建，670,371行，无剔除，实际FP4/DeepSelect路径，融合选择未启用。原始512/1024/2048候选计划444/276/186个dense MQA及156/150/141个gather。分块数减少不能直接等同算术量或服务吞吐收益。

实际旧源单卡隔离32完整步骤及16同gather控制（48/48实际输出及数值通过），原始真实整数索引、分块、压缩K和行界，同一合成Q/K/scale。真实选中ID与排序分数逐行一致。按真实出现次数加权的32例原始512/重建512/1024/2048流水线190.579/190.563/172.878/156.938ms，1024/2048实际加速1.10239/1.21436倍；16同gather控制1.11486/1.26031倍。真实增量显存峰约307/566/1075MiB。独立审计6a446c06/36afd8a3明确预聚集的同值输入没有计入真实物理gather。基于全606步实测GPU同步关键路径，改变位置统一移植的条件提升约1.36%，严格1.25倍形状范围仅匹配245/2052，条件提升0.045%。两者是敏感性、不是正式分数预测。

仅2048MiB stock预算单变量A12，保持192slots、显式1152 decode Graph、64K token budget、cadence96、真实DSpark5、旧Rust、112GiB/GPU及2TiB池和原路由。实际目标CPU51/51（63f3a99a）及全量功能门禁702560be、独立23/23实际复核6aba321b已通过，包括每一真实物理GPU worker PID进程环境2048、实际最小启动剩余49,288MiB、源工作区保守3072MiB，原12组84路径和全部API功能、物理KV、2TiB及112GiB均符合合同。正式同C1888冻结实际计划b1ede1b8，实际正式运行还需复核环境/显存及固定协议。以真实结果判断是否保留此单项，显著吞吐提升前不扩大并发点。

历史4TP2 C1097实际五个捕获的集合通信逐对独立复算7a3a46df/9f5792bb，628混合步53,380对实际通信同时区间都存在；双卡累计63.996 rank秒中51.903秒（81.10%）发生在较晚卡进入前。扣除每对50us仍77.87%，混合开始差中位959.67us、退出差2.21us；纯解码18,955对提前区间约24.2%。提前区间另一卡61.96%没有GPU活动且尚未进入对应host API，37.58%仍在执行其它kernel。Torch采集强扰动存在，因此不把此时长直接归因为NVLink带宽或正常正式吞吐。实际每混合步85个独立CUDA launch关联collective ID，纯步仅2；混合原行1477–16384大于原Graph1344。真实405/628混合步不超过8192行且覆盖84.86%提前区间。这是历史观察，尚无实际部署或提升结论。

12月29日用户进一步明确优化只聚焦TP1（DP8 EP8），历史TP2/TP4/PD数据保留，停止这些部署形态的新增源码、采样、诊断及补测计划。按Gap_Matrix_EGMs.pdf的方法将TP1实际七层及Top5 Kernel Roofline定位、系统调研、证据/适用性评估、措施整合和同C实测收益验证形成闭环。结果偏离预期时先定位实际原因，确认无收益再切换方向，取得收益后针对新配置开展下一轮实际Profiling。

A12同C1888实际固定协议14/14通过（ee10d584），20,909条预热全部完成，36,778正式成功、325宽限取消、0请求错误。真实3,862,436,924输入与29,491,577输出tokens，固定940.001026秒，Total TPGS 517,543.119/卡，Output TPGS 3921.748/卡，TTFT8.135365s、TPOT36.969579ms。相对A7 523,612.715下降1.1592%，相对公开同C加5.4351%。正式物理/源实测18件全部通过，启动最小空闲49,294MiB。实际全部usage覆盖36778/36778，计时口径独立复算5138e6b0；同来源坐标35470条独立复核50991fb2，联合ISL/OSL分桶标准化TTFT 7.954→8.136、TPOT 36.544→36.937。物理队列7.12766→7.31052s，prefill均值0.81698→0.82497s，DSpark accepted 2.27645→2.26412，实际RPS变化−0.902%、每请求长度变化−0.259%。TPGS损失−6069.60中完成速率项−4719.1、长度项−1350.49。实际成熟期full+wait 59/60保持；平均运行1525.15→1520.22、等待406.1→415.62。隔离算子局部加速未转化为实际队列或服务收益，现保留A7原512MiB，无扩展并发。

TP1下一轮EGM源限定研究采用实际606连续步的90.922s同步时钟，其中全卡到齐后MoE部分28.055s，真实混合M192/240模板22.324s。已实际验证新L19混合模板真实8卡物理路由310,032 assignments；此前均匀L24代表形状的受载倾斜不能外推前20层。旧引擎安装实际77个DeepGEMM JIT header与公开ae4fd25d pinned源逐字节一致，3个Python API源和CUTLASS version header也一致；实际旧FlashInfer 0.7.2.post1、Torch 2.16.0.dev20261009+cu134、CuTeDSL4.8.0，目标新W4A8配置未安装。准备在任务专用空闲GPU窗口对原混M真实路由进行8卡等价输出、实际receiver与逐次事件测量，筛选两种保持原64512寄存器动态预算的Warp角色调整；实际收益及后续服务功能门禁待验证。


### 2026-12-30 TP1 跨卡预填计算分担、通信流优先级与 AF 分离

2026-12-29 后续 C1888 单变量固定协议对照均完成实际验收。静态专家布局 A13 为 486,974.83 TPGS/卡，较 A7 523,612.71 下降 7.00%；实际八轴近 1.25 倍的 252 对 CUDA 执行步比较不能支持将正式性能下降全部归因于静态映射，原映射继续保留。在线 MQA 调度 A14 为 508,625.35 TPGS/卡，下降 2.86%；实际 20,505 个合格的 L2/8/14 调度调用均生效。同层精确 Q、K 和长度的 9,099 对测量显示 MQA 缩时 22.51%、含元数据缩时 21.13%，整步匹配收益远小于算子局部收益。保留正式负向结果，使用实载 Shape、队列及各段同步时钟解释收益转移，不把隔离算子加速用于正式排名。

A15 仅分担末个实际 Q8192 预填请求的部分 QR/索引、压缩 K 与 SWA 给预填为空的助手卡，在 15 个消费者层计算后将 BF16 输出回到原请求所有卡；KV、请求归属和原始生成工作不迁移。实际调度边界必须按已安装 attention 的 decode threshold 和连续 suffix 切分，不能仅按 is_prefilling 标志。两次实际功能门禁分别保留，第一次观察窗口没有真实并发延续，第二次通过真实请求同时在途、实际 4 对×15 层的影子数值以及全部 12 组 84 条功能语义。A15 正式 C1888 516,649.69 TPGS/卡，较 A7 下降 1.33%。独立无重型诊断 A15 对 A7 为 516,777.18 对 504,307.13，方向反转；同时 A7 该次诊断较自身正式低 3.69%。对重负载数据依赖、形状和正式队列演化分别核对，不用诊断吞吐替代固定正式成绩。

A15 的 16 份实际 Kineto 中有 10,890 次完整前向/返回分担。原 copy→pack 与 pack→通知之间分别存在 GPU 排队，后者中位 356.69µs；99.9% 后续通知 API 已提交，99.1% 的等待总时长与另一流 FlashMLA kernel 重叠。实际 SM 资源证明正常通知与预填 CTA 不能同驻留，优先级只能改变就绪工作调度，不能保证抢占运行中的 CTA。实际短、中、长三组隔离高优先级单变量均正向，CPU 全门禁和物理八卡启动属性通过后晋级 A16。低共享内存的 pack warp 候选虽在小形状有效，尚无本轮服务资格，独立保留。

A16 唯一生产变化为 A15 通信流优先级 0→−1，八物理卡实际读回 copy −1、main 0，原完整 12/12 语义与 84 条路径全部通过。真实 C1888 固定协议 14/14，38,262 请求成功、222 宽限取消、0 正式错误，940.001711s；Total TPGS 543,340.03/卡，Output TPGS 4,174.21/卡，平均 TTFT 7.12s，TPOT 35.03ms，独立正式复算 416fecb2、固定 db7b180c。公开 TP1 同口径参照 490,864.24/卡，提升 10.69%；较 A7 同 C 增 3.77%，较 A15 增 5.17%。C1888 为当前最优已测通过点，尚未验证该候选的最大相邻 SLO 边界；按真实瓶颈推进。A16 同源诊断实际两轮 8 卡 CUDA Trace，控制器原终态通过，DCGM 通过，整体固定原脚本成功，独立 PM 分项失败。GPU0/4 个别首段样本越出实际 CUPTI started，原 PM 失败回执 749f2e06 保留；独立严格完整区间交集 26.976634s，最低卡覆盖 99.9762%，实测带宽仅用于该共同窗口诊断（109bcabd）。不以运行中控制器状态覆盖原终态，不以边缘采样失败扩大采样有效域。

用户进一步优先 AF 分离理论研究，先量化实际收益空间。对实际 606 个稳定步和 528 个真实路由层组，按原 A7 逐层逐卡执行时钟、准确专家路由和边界字节构建模型。A 保留 Attention、MHC、Engram、KV 和请求归属；F 协调输入每行 MXFP8 hidden/scale、六路 ID/score 共 5,352B，回传最终 BF16 10,240B，原专家内部通信不重复收费。4A4F 双波完全均衡先验的绝对吞吐对当前 A16 可能仍有超过 10% 的空间；固定 A、请求链、实际双波及填排空、源层和消费者层可分资源、带宽与交叠限制显著降低条件收益。逐步真实原始工作守恒、F4 单/双波固定内核、外环双向传输和局部借算的实际资格逐项验证。理论结果以原 A7 轨迹推导绝对吞吐再与 A16 比较，不将 A7 的预测倍率叠加 A16 实测。42 种外环 CPU 排列与输入核验及 EP4 五种模板无溢出离线编译完成，真实 GPU 单/双波和 M2N 实验仍待校准，不赋予正式 C* 或 T* 信用。继续依据单机八卡上的实际证据自主推进。


#### AF 原生、外环实测与 EP8 保归属均衡对照

A16 同源诊断中，354 个稳定 M192/M240 的实际同步步计 49.44s。A15→A16 复用消费者层通知前间隔中位数 362.07→18.18µs，实际源端准备及其它计时仍分开核验。保留原 PM 采样分项失败，独立按完整落入 started/stopped 的八卡共同窗口补证 26.98s、最低覆盖 99.98%、每卡 HBM 读/写 0.91/0.43TB/s；该窗口不能代表 900 秒正式平均。

9 组形状共 18 次原生 F4/F8 真实校准均通过逐专家、共享权重、逻辑输入输出位级检查（b14c8e21）。L19 51,672 行时 F4/F8 单波 kernel 中位 2712.56/1388.62µs，双波 2980.80/1541.84µs；L24 10,546 行分别 836.54/540.51 和 1112.40/703.66µs。三组低行以 L24 实测路由子集生成，保留代理身份。代入 A16 的 354 稳定混合步，消除 60%/100% A 卡不均时，含 F 端准备的设备时钟条件收益为 +9.30%/+14.96%；原 F8 同程度均衡加上现有部分提前到达后，AF 结构的额外收益仅约 +1.30%/+0.97%。前 300s 7,734 个 FULL Graph 短行步，小批累计 F8 单波 93.62s、F4 单波 127.85s、F4 双波 207.12s，开头单独处理。原正式 A16 仍为实测锚，未产生新的 AF 正式点。

同一 L19 group09 的 4A4F 外环三布局试验通过。按 F 协调卡分双波的真实首次因空 Long view stride[-1]=0 失败；保留原失败和全员的通信参与，仅对 0 行 pack 返回已分配空视图，42 布局 CPU 验证后实际 A0/A2 第二波空行正常完成。F 接收顺序直接使用的改动全八卡原逻辑输入输出一致，W2-A overlap 主机中位由 4547.20 降至 4358.95µs。进一步同进程 P2P prepacked 对照中 NCCL/P2P overlap 分别 4337.25/3789.77µs，40/40 轮更快；大行 group04 6150.62→5648.45µs，L24 1540.71→1531.41µs、低行 731.90→720.22µs，后两组的收益不稳定。外环 P2P 含 F 准备、原 owner 恢复，但 A 的 canonical 数据打包尚未计入并单独实测。实际阶段提交与 GPU 执行、同卡各 phase 并集及返回等待必须保留，不能加总各 phase 的不同最慢 rank。

A16 实际 ready 最少 46.60GiB 空闲，原 EP8 保留权重和112GiB KV 后，若 F4 每卡额外 34.46GiB routed 裸权重，仅余 12.14GiB 未扣新增 workspace。实测 +300s 参考四个 F 仍 168 运行请求、603 等待、22.28GiB 活动 KV 块代理；+340s 为 764/146/118.31GiB。固定四对的活动块代理峰值低于原单卡 112GiB，但没有证明完整 prefix cache、迁移、图和调度元数据能等价保留。

EP8 对照仅在 L19 隔离中按有效输入行的均值目标移动已准备的 MXFP8 activation、scale、真实物理 ID 和 score，逻辑 expert、共享权重、KV 和请求 owner 均保留，完成后原行逐值归还。四个错峰实际 anchor 09/04/18/10 的完整主机中位分别缩短 14.21%/9.94%/8.89%/7.16%，group09 等到达缩短 23.06%，源端原 fused preparation 均计入。完整 5 臂收件通过（2512fce1）；本地首次严格空闲拒绝和采集回执名称校验失败均保留，实际终态已通过，仅恢复本地校验，不重跑合格 GPU 测点。孤立形状和错峰不等同实际成熟期全量覆盖，仍需连续 20 层同槽双信号复用和服务真实 guard/负载核对。AF 与 EP8 比较保持最新可审计成绩和等工作量条件，继续优化真正剩余瓶颈。

后续 AF 同场 8 臂/40轮实际通过（de1a78fb）。P2P 预打包 3785.33µs，新增 canonical A 输入 gather-pack 3891.34µs，再融合 F 端五类字段及共享 scale 写入后 3721.40µs，直接从 A 的 SM 写远端 packed 缓冲反而 4031.41µs。同轮本地 pack+融合相对预打包的配对中位净省 78.99µs（32/40），相对 NCCL overlap 省 629.73µs（40/40）；NCCL overlap 另有 297ms 主机长尾及 P2P 原序 8ms级长尾，原样保留。EP8 对称槽连续复用隔离已通过 54 种 CPU 依赖图 24,996 个顺序关系及八卡真实两种输入/两种phase各20调用逐值检查（ad6b3a7f），40轮主机跨度原 stock 50.58ms、P2P 39.56ms。连续调用只在首层注入独立错峰，未执行层间 Attention，故用于证明槽和信号复用及测量连续 F 成本，不能代替真实服务或每层真实到达偏斜。

#### 同一 A 工作分区的 AF 与 EP8 集成对照

隔离基于真实 L19 group09 的 51,672 行及原专家 ID、score，保留逐请求 Q、K、Q²、QK、生成行和原始行序。实际 A 执行 Wqb、稀疏预填和分页解码、WOa/WOb、原 MegaMoE 输入准备后送入 F4；归一化 QR、缓存内容和索引以原始行/请求身份稳定生成。未测 Wqa、真实 KV 插入/gather、MHC、真实 router 及完整服务。原四 A 固定布局完整流水最佳 8028.68µs，理想每个 A/波 6455–6462 行最佳 4995.78µs（部分波 193–194 请求、免费预放假设）；严格每波≤192 个完整请求的自由预放 6287.81µs，固定归属 8120.36µs。四类 4A4F 的同 F 协调卡全行输出 SHA 一致。未分离原 EP8 同源 6512.88µs，4A4F 理想与整请求若仅和原不均衡 EP8 比较分别有明显与小幅条件收益。

公平对照把 4A4F 每个 A/波分区按 wave×4+A 一一映射到八张原生 EP8 GPU，每行保持一致的请求代理、QR、隐藏输出、量化字段及同一原全局 384 专家权重。本对照同一输入布局的 EP8 集成中位理想 2909.33µs（5cfe8f5c）、整请求 3616.56µs（9bd505d3），相对 4A4F 端到端更快。各隔离自身输出逐值检查通过；由于 F 结果分片方式不同，跨 EP8/4A4F 的最终 BF16 不依赖未经验证的跨分片 SHA 比对。AF 的早期收益不能直接归因于分离本身。按相同 A 均衡程度、完整请求及同资源予以对照，再研究跨层冷启动和排空、真实迁移和 KV 保归属费用。局部代理不单独取得正式速度信用。

连续 20 层按上一同波回传启动下一层的首轮 A/F 试验，前/返回独立对称域，CPU 相依关系和缓冲区重用顺序通过。实际首个功能阶段出现 30 秒 wait_signal 超时与 CUDA 719；必须保留原失败、等待方向、原始日志与终态，不将 CPU 无环和数学所有权证明当作 GPU 资源可并发调度证明。8 卡清理后 0 MiB/0% 利用率、未纠正 ECC=0，过滤的 Xid 日志为空（9726b572）。尝试新的保守门控时需从独立已通过的单波或严格顺序正控开始，逐层功能校验和实际完整时钟后再评估放宽，原失败不复用性能信用。


保守修订的 G09 20 层链采用 F 下一全局波前收等待本 F 前一全局波回传结束、A 下一同波等待前一同波回收、F 同槽输出等待旧回传事件。实际 40 轮×8 卡×20 层双波全部逐值通过。AF 串行 119.027ms、门控流水 72.449ms，相同理想分区的 EP8 60.906ms，AF 局部速率低 15.93%。原未门控的真实超时以及其后清理健康证据保持原身份，新修订通过不覆盖旧失败。

扩展 G04/18/10 的同分区实测全部 5 臂×40 轮通过，与 G09 一致使用真实有序路由、同一原行请求几何及合成稳定 QR/KV 数值、同 384 专家和 A 权重。完整路径主机中位如下，单位 µs。G04 的四请求 Q/K 以真实聚合矩和格点约束恢复，最后两个等长请求的 K 仍为非唯一代理。

| 形状 | 原 EP8 | AF 理想预置 | 同分区 EP8 | AF 完整请求 | 完整请求同分区 EP8 |
|---|---:|---:|---:|---:|---:|
| G09 | 6512.88 | 4995.78 | 2909.33 | 6287.81 | 3616.56 |
| G04 | 9287.73 | 8647.75 | 4684.16 | 8726.11 | 5113.87 |
| G18 | 3799.92 | 3691.91 | 1839.84 | 4222.39 | 3177.79 |
| G10 | 3530.34 | 3821.37 | 1880.33 | 4485.88 | 3221.69 |

四组同原生 EP8 分区控制都支持先研究 A 侧负载均衡。严格整请求下 AF 局部速率分别低 42.48%、41.40%、24.74%、28.18%。原工作量不均时免费预置可独立改善慢点。跨层真实依赖只在 G09 理想分区实际完成，未测真实缓存迁移及完整模型服务。对 A16 354 个原始稳定混合步的理论条件复算，保持原 EP8 的 post、免费完全消除 A 不均时全窗约 +19.38%，实测 F8 均衡模型约 +25.39%；免费均分的 4A4F 实际外环门控模型约 +14.45%，固定原 A 布局明显更低。理论先确认保留请求/KV 归属的可移动工作、端口及因果约束，再安排实际小规模物理验证。当前正式锚保持 A16 C1888，未增加正式饱和点。


### 2026-12-30 A17 来源层扩大分担回退与观察证据恢复

A17 保持 A16 的源侧 KV 归属及既有高优先级协作，只增加 L2/8/14 三来源层的 main Attention 分担。首次状态门禁因共享物理页的 guard 别名检查失败，原始记录保留。修订状态影子按实际物理字节区域合并共享 guard，按合法写入区间与未写保护区分层核验。第二次真实门禁的 13 个原始组件均通过，72 个 donor 输出、三来源层状态写入与预定消费者读取均完成独立检查；汇总脚本随后因未定义变量退出。以原失败 receipt、原实际门禁及 CPU 来源证据和两独立原件审计派生资格 d215ec79，原控制器状态仍为失败。固定生产源及其他 13 个挂载保持原实际身份。

唯一 C1888 正式窗口固定 14/14、SLO 均通过，预热 20,909/20,909，正式成功 37,363、宽限取消 333、正式请求错误 0；A17 Total TPGS 527,575.01/卡、输出 3,989.98/卡、TTFT 8.04s、TPOT 35.65ms（91f1ea42）。相对 A16 Total TPGS 543,340.03/卡、输出 4,174.21/卡、TTFT 7.12s、TPOT 35.03ms，Total/输出吞吐分别下降 2.90%/4.41%。保留 A16，安排一次同源原因诊断，避免重复有效正式回放。正式主进程退出时 HCA 被动采样仍 active，首收件按终态约束拒绝；保存原失败，等待 HCA 实际终态后完整补收 55 个实际样本、slot、usage、源对齐和 client/worker 原件，恢复收据 1cf6ff52。

后续 A17 原因诊断观察器错误沿用了 A16 candidate 名称，错位的旧 marker ef1679f9 原样单列，原观察代码保留。本机读取器明确核对 A17 完整 candidate、实际绑定 manifest 7421038a、实际启动 validation、日志来源及已有 marker，再读取实际 A17 原始 marker e4d79dba。实际预热 20,909/20,909、0 取消/0 错误，诊断仍在进行，性能和因果结果待真实终态。原内部 Profiling controller、实际发包和原始采样按原身份运行。

M240 原 G09 实际 51,672 行、8 卡接收量、真实入场偏移的五臂 40 轮全部通过原有效 BF16 逐值；stock 首尾自身 host 中位漂移 11.23µs，五级 L2=8 与末 stock 几乎一致，扩大至 24/40 相对五级控制反而慢 5.98/15.14µs（d8310ba0）。关闭该项，不再扩大独立双槽和预取参数。A16 354 个稳定实测混合步独立核 1,569 次助手 Wqb，提前发送 QR 的无干扰模型仅增全窗约 0.08 个百分点；三来源层投影并行与依赖简化的极有利合计约 +0.49%。当前无 GPU 服务信用。

A16 实际 replay 行数从两个独立 select 形状和返回 scatter 形状、八卡真实 CPU dispatch start→submit 原始区间恢复。完整 2,832/2,832 卡步、354/354 步逐值一致，每晚层保留行 3,607,844。原 1,536/2,048 捕获尺寸 293/61 步。以两原始捕获互为留出，选 1,408/1,664 两新增内层档位时物理 padding 减少 6.72%，条件全窗 +0.22%；再加 1,280 档约 +0.24%。真实旧图 30 档、最大 4,096 保持；需先用原真实全掩码路由验证改变实际 M 模板后的精确输出和性能。本项仍为 CPU 模型与隔离探针准备。


### 2026-12-30 A17 原因闭环、实际图档和保亲和路由预研

A17 原因诊断实际 PM、DCGM 及两次八卡 Kineto 全部完成。诊断终态 27,519 成功、374 宽限取消、0 正式请求错误，重采集 Total TPGS 371,046.99/卡，TTFT 16.48s，TPOT 49.94ms。启动期间本机收件器误判尚无 attempt 的非终态，保留原失败，恢复全部 10 项真实收件。16 份 Trace 共 1,621,835,914B 双镜逐 SHA 核验。独立源层 1,566 对分担和 3,132 个角色逐项完整，供方 QR→通知 P50 2,996.93µs、主 MQA 1,626.04µs、TopK 687.61µs、助手等待 3,455.70µs。近形 1,026 个来源对主 Wqb 配对中位节省 137.31µs，整个来源单卡段 473.03µs。即使提前发送 QR 按 450GB/s 与 25µs 额外启动、零干扰，真实信号时钟重算整窗条件收益也仅 +0.09%。保留 A16 正式 543,340.03，A17 正式下降 2.90%，关闭扩大来源层分担的当前版本。

实际相同 scheduler 观测源和完整包含的 90 秒诊断窗口复算。A16/A17 未满槽仍等待步 56/316，明确 cadence 延后 26/263。DP3 对应 29/184、26/174，平均未用槽 0.63/12.24，allocator 均零失败。实际源码表明明确延后分支仅在可用 active slot、两类预算仍可用且同步 waiting prefill 时触发。500–900 秒重采集窗口与正式空槽行为不同，不能用诊断推断正式后半程单一因果。早先 A10 限制原满槽 capacity escape 同 C 正式 −2.54%，不重复该路径。

真实 L24 两组删全掩码尾部的 Graph 隔离各 40 轮 eager/Graph 交错、八卡有效 BF16 逐值通过。1,536→1,408 同时 M240→192，Graph 最慢 GPU 中位 490.94→501.57µs，仅 1/40 轮快。2,048→1,664 同时 M192→240，504.67→487.90µs，39/40 轮快。后者真实 A16 354 步中仅 48 步支持该改动，未验证独立服务增益，原始证据 48 件、212,767,588B 双镜核验。模板与 padding 同改，单独模板影响须通过对应控制辨别。

原 vllm-router 0.1.14 单物理 URL 的实际 DP8 虚拟目标在两次正式日志中逐卡复算 38,484/37,696 个关联头决策，正式键复用预热约 57%，同键跨 rank 为 0。首次按近 40 秒请求计数择卡、原卡与最少者差至少 8 才切换、整场固定归属的历史序列重放，成熟 14×40 秒最忙请求数和分别下降 7.45%/8.08%，28/28 窗改善，尚无吞吐证明。真实 stock wheel 本机单物理 URL 的 power-of-two 在 DP 扩展前拒绝，cache-aware 的仅关联头同键实际可随并发换卡，显式 body session 控制稳定。

基于同源码版本引入默认关闭的最小首次落位选项，Rust 独立核心 3 项单元和 24,160 条合成序列逐项一致。原 crate index 不可达，553 个依赖按原 Cargo.lock 的 archive SHA 离线核验。第一次 552/553 因一个大 archive 超时，保留原失败，续传后完整恢复。完整 dev 编译及同地址真实本机 HTTP 对照通过，原 wheel 和候选关闭 544 条路由逐项相同，启用 642 条含 552 并发全部按锁内序号与选择前计数重放一致，32 条更高优先 Header 控制不变。三臂另 192 个流式 SSE 请求逐值校验 HTTP 数据与 DONE。原 wheel 编译器与新本机工具链、TLS 动态库确有差异，发布优化构建及目标镜像实装资格另行记录。当前未产生该路由正式性能结果。

新外层候选 release 采用原Cargo依赖锁及release配置，实际编译14分04秒，扩展31,924,152B，SHA f7da1cdd。新本机构建最高GLIBC_2.34，旧wheel最高2.28。真实本机原wheel与新版关闭544条一致，新开启642条含552并发按决策seq逐项通过，三臂流式192条亦逐值。真实本机三轮轮转普通384请求/臂中位墙钟1.33/1.28/1.29s，P95 64.15/62.14/63.96ms，8个8MiB请求墙钟1.88/1.89/1.78s。每条真实HTTP响应、长度和同键固定归属均校验，合成环回仅证明已测传输控制。

实际旧镜像无GPU资格前两次分别因sysfs bonding伪文件被误作接口、overlay映射设备号检查失败，完整原始失败保留。第三次严格GPU idle短时4MiB拒绝，真实无计算进程且回到8×0MiB才开始。最终只读候选模块真实映射dev/inode一致，原wheel精确离线安装于tmpfs，系统RO overlay TLS库由同路径同SHA独立重新mmap确认底层身份。目标CPython3.12.3和glibc2.39，实际sys/proc仅lo、GPU节点零。原wheel/新版关闭/开启真实54次路由与实际DP头全等，13件原始资格通过（ba08a737，独立416d7a8b）。本次尚无新整服结果。


### 2026-12-30 A18 实际 CLI 进程身份核验恢复

A18 目标实际八卡门禁 51 项 CPU、原 12/12 语义、84 条路径及 4 对×15 层真实预填分担通过，14 个生产 worker 挂载与 A16 一致，门禁独立 43 项复核 33f77287。首个唯一 C1888 意图的正式尝试在路由启动后失败，实际 registry 八个健康逻辑目标且路由策略激活。原 CLI 进程身份探针采用 `/proc/1/environ`，异常原始 stderr 被 check_output 捕获而未输出；原失败 d6b567fa、原日志和完整收件 b6900a2e 保留，未启动客户端或 AgentX 正式流量。

独立旧镜像的两臂隔离实际 CLI 资格首次因严格空闲检查拒绝而没有启动测试臂。第二次原臂 PID1 为 Python3.12，标题为 vllm::router，原 probe exit1 且 stderr 明确为 Router startup environment differs。只在原 CLI 的 exec env 增加 `SPT_NOENV=1` 后原 probe 和带 SPT 显式校验的新 probe 均 exit0，实际标题相同，策略 env、overlay module、TLS 映射和八逻辑目标均通过，无 GPU 且仅 lo，最终实际八卡 0/0（原58ec1c0b，收件9d038887）。新正式计划 1e056582 绑定原失败、原计划、原路由日志、目标 CLI 原件，实际启动后保存 probe stdout/stderr，继续同一 C1888 唯一有效正式回放。当前有效最优仍为 A16，暂无该路由正式性能结果。

同卡 AF 虚拟角色的实际源审查发现，原 MegaMoE 主机强制全 SM，固定两 CTA cluster 内及跨卡同步依赖相同 kNumSMs。减少 SM 的 18 个 M128/M192/M240 模板在原工具链离线编译均为 128 寄存器、零 spill；仍需真实受限域的 cluster 共同驻留及 scheduler leader 域分配验证。两个域的所有 SM 计数相等仍可能只有一域实际 leader。静态两 CTA/512 线程真实资源 marker 已离线编译，未启动 GPU。代表点统一减速整数下界 1.13497744 高于同布局 +10% 的精确门槛 1.13492078；放开同比约束后 96A/52F 按代表算术点需维持至少 94.82% 的峰值效率，保留四 SM 时 96A/48F 需 97.52%。该分析是条件资源敏感性，未获得真实整服收益。

A18 retry2 实际启动时进程环境及映射已通过，router registry 8 个目标。正式前 backlog 核验旧日志字面条件失败，原实际 socket Send-Q 的 6100/8000/18000 为 4096/4096/128、TCP 观察器正常，只有 shim 预期记录缺失（原72aab451，完整原失败d91aca22）。没有正式请求、客户端日志或样本。原候选编译锁定的 mio 1.1.1 在 Linux 下传入 `listen(..., -1)`，旧 shim 只在修改较小非负入参时打印，所以真实队列有效、没有旧 128→4096 日志。既有原历史的 sentinel 观察源 ba11a3d6 只为 −1 增加记录。实际旧二进制 a1c9062f 来自相同原源399a873d，与本机历史存档36c6bf5c不等；隔离第一次据后者错误核验被拒绝，保存该失败并纠正实际身份。第二次真实目标三臂 native/实际旧 shim/历史观察版均八目标健康、SPT 两 probe 都通过，API 队列均4096、metrics 均128，旧 shim 无日志，观察版唯一实际原始入参 −1、转交 −1、返回0，观察版实际映射 SHA0693584b，最终八卡严格空闲（原35853d2d、收件3111e4a1）。该资格支持恢复原完整启动要求，不修改实际队列大小及业务算法。


### 2026-12-31 A18 正式结果、物理计数回卷与亲和负载

A18 retry3 唯一有效 C1888 正式窗口终态为 36,476 发放、36,077 成功、399 宽限取消、0 正式错误，预热 20,909 全成功。固定 14/14 与 SLO 通过，原导出 940.003254 秒。Total TPGS 509,955.73/卡、输出 3,807.82/卡、平均 TTFT 8.94s、TPOT 36.79ms。较 A16 Total/输出分别 −6.14%/−8.78%，保留实测 A16 543,340.03/卡。原正式样本及全部 36,077 条 usage、源对齐独立收齐。

实际原 HCA 单调审核因 mlx5_bond_0 rx_write_requests 原始负差失败。原 v3 全观察审核也因标记结束后实际 CQE 变化拒绝。保留两个失败、55 个同端口同 boot 60 秒采样、实际 OFED 字段 0x20 位与模块反汇编源。真实 before_formal、after_formal 标记两卡 15 字段与全部 42 种端点组合严格一致，after_formal 与 before_cleanup 的原 53 字段逐值相等。17→18 采样唯一 uint32 回卷的写请求 8,015,224，加读请求 216，总数受实际收到的 8,330,051 包限制；第二圈不可能。实际52→53采样仅 CQE 两字段增长，位于原测量标记之后。限定原始 mark 的独立两套重构一致，原始样本完整保留，未观测的任意重置仍无法从算术排除。仅以证明的请求增量执行原审计全部其它容量与读写零错门禁，目标实际通过（9faf1046），完整恢复收件867dc8db。有效正式只计一次。

同一 A18 实际到达逐条对原环重算，36,476 个决策与物理 rank 完全一致，跨卡同键 0；13,109 条改派，成熟 14 个 40 秒窗最忙卡计数和 3,233→2,984（−7.70%，13/14 窗改善）。但 A16→A18 对齐实际13窗本地预填离差18.38→26.69%、生成2.39→5.22%、期末等待50.69→64.42%。35,289 同源最小共同权重的 TTFT 增加 1,853.52ms，HTTP等待增加1,853.50ms，credit到start变化−0.13ms，start到ACK仅+1.77ms。当前基于近40秒请求条数首遇落位策略关闭晋级，后续若探索路由，优先真实工作量与缓存亲和的联合条件。

真实2048物理行M192/M240隔离第一次在两臂模板选择断言前置失败。原真实镜像未证实包含任务源的诊断 override，6件原始产物全部保留，无设备性能时钟。离线源码包及真实已装 JIT device 头绑定保留。候选需先加载和验证真实 host 扩展；考虑 A16 的晚段 M192 仅61/354稳定混合步，局部1.10倍条件全窗约0.06%，暂缓额外完整编译。

八卡实际 Green Context marker 验证六组 F/A SM 数量 48/96、52/96、56/88、56/92、60/88、64/84 均实际分区互不重叠、两 CTA cluster、229,508B 动态共享内存、实测约2ms共同驻留。15,264个 CTA记录独立复算，60/88的两域F leader为14–16、A为21–23，最短共同驻留1,993,120ns。物理能力验证与实际算子性能独立记账，原全网格同步算子需要适配后独立验证。

原真实 H64 prefill Q8192/640 fixture，固定合成QKV及原真实indices/lengths/position，完整FP8及packed scale逐位核验。六臂各40轮一批602.64µs、满卡两半615.71µs、96A独立901.23µs/有F驻留marker902.82µs、88A独立980.96µs/有marker980.02µs。两半的同几何缩域耗时接近芯片资源比例的反比。首轮计时后Trace辅助脚本变量名冲突，保留原完整240条计时与三处trace失败，单独补四臂轨迹，实际7个kernel、grid8192或2×4096，原满卡流7、96A流18、88A流24，全部精确。没有重复性能窗口。双域实际算子本身计价后潜力门槛仍紧，需要真实F计算、动态借用和其他A kernel独立成本。

真实dense MQA的两套冻结整数请求与原chunk边界，K12,288和K44,352，Q均8,192，保留真实starts/ends和量化合成Q/K/weights。同GPU仅dense MQA计时，ordered TopK在原满设备计时外验证。6臂各40次及首尾完整有效score逐位通过，实际4臂Trace均通过。K12,288满卡整批246.32µs、拆半257.30µs、96A/88A拆半456.08/457.28µs；K44,352对应971.18/983.31/1652.75/1713.42µs，同域F marker差很小。固定148 CTA持久grid在受限域有两波执行代价。真实大K占相当比例，另选完整请求的真实chunk，保留原分块并仅拆分跨双波边界的一个chunk。

### 2026-12-31 受限 SM、同卡 Attention 双流及现役搬量复算

真实 H64 Q4096（前后两个不同子集）、8192 和 16384（两个真实稀疏请求的独立合成）隔离测量。在满设备整批、满设备两半、96A 和 88A 受限域静置与实际 F marker 控制，各形状 6 臂×40 轮、全部 FP8 输出和 scale 位级一致，设备轨迹均独立复核（a5d97ffe、03eb8687）。96A 两半相对满卡整批约 1.50 倍，88A 约 1.62–1.65 倍。原单形状 trace 收件中后三臂因计时后局部变量重用失败；保留原实际计时、失败原件与独立补轨，不重复有效时钟窗口。

真实 L2 dense MQA 元数据 Q8192/K12288、44352、192768，保留原 chunk，仅拆跨 4096 中点的块，TopK 逐值核验。长端 12→13 次调用共 1,562,378,240 个有效 logits，满卡整批/两半 5939.472/6194.432µs，96A+marker 6449.136µs，88A+marker 6451.120µs（23b4a66e）。696Q 完整块在两种 SM 域都为两轮，约无减速，尾536Q 从一轮变两轮，接近1.95倍。长端 marker 仅覆盖约30.5%有效区间，不能当作真实 F 全程并发。代回当前 A16 实际稳定步的离散整数费用，固定88A/60F、96A/52F相对同归属 EP8 单批约 +3.12–4.08%/+5.33–6.21%，假设50µs动态借域且等待25µs、交还10µs也仅+9.13%/+9.06%。保留原全网格 MegaMHC/MegaMoE 缩域安全限制；硬件分区资格不足以支持完整 AF 服务晋级。

原 A16 真实 69,732 卡层同时有合格的 H64 预填与解码核，均无法同 SM 驻留（512线程、128 reg、223232/224256B shared）。实际 Q2048/4096/8192 + 同结构合成 D1146，7 臂×3形状×40轮、21个轨迹与 FP8/scale 全部逐值正常。普通 D 先双流较串行 P 先配对中位省14.06/15.06/18.53µs，实际重叠21/20/20µs；固定 D52/P96、D60/P88、D24/P124 均负。按实际八卡层间关键路径定价，P/D双符号/网格精确匹配3838卡层全窗+0.0164%，P近25%范围+0.0901%，全形状强外推+0.2493%，另15µs即近零（e5cc2bc8）。不新增服务试验。

A16 原523配对、7845对层和354稳定步，26,820实际投影/注意力相位时钟分两个原 capture 交叉留出。原通信和配对保持，仅改变128对齐搬移行数，精确原时钟复现。固定增减256/512/1024/2048行均负，按生成与预填行均衡−0.0041%，禁协作−4.6445%；事后全量联合最优+0.0561458391%（独立 e1724b0c），逐层自由选择+0.0850%，近邻留出最有利仅+0.00516%。计算边际斜率提高50%时原事后选择变负，实际传输边际独立提高50%重优化仍仅+0.0568%。保留现役半量/8192上限，不安排名义小收益的额外正式。本轮只新增设备隔离及离线模型，已验正式最优仍 A16。

### 2026-12-31 真实整键工作量、早到专家 tile 与解码离散波次

原 A16 前20层7080个实际八卡入场/退出时钟，与独立 A7 L19 两组12个实际 expert 路由矩阵按原 rank 行形状缩放，逐源强制真实 top6 选择整数守恒。保原48专家/卡，完整 M tile 等其最后必要源就绪，partial 等全部源元数据，本地shared单列。两池约680万完整 tile、55%末源到来前就绪；真实最晚owner仍限制完成。75%可提前、每层另10µs时忽略wire条件全窗−0.044%，450GB/s同代理输入就绪差分+0.79/+0.80%，600GB/s+0.44/+0.44%，仅routed+0.14/+0.13%；最有利无税全可提前约+0.99%。异步队列、ring分配、有序combine仍需新实现，当前不投入正式候选（9c9fdc32）。

实际旧AgentX导出的 x_correlation_id 与原router日志精确关联全部 A16/A18 38,262/36,077 个正式成功、每条真实rank、完整usage与start/end，不导出任何请求标识或内容（8377dfa7）。纯保key计数平衡 A18 同成功输入旧环反事实40秒最忙卡请求数−7.83%，实际未缓存token+7.97%、QK后缀代理+3.20%、输出−2.91%。已完成同key请求历史预测未缓存 R²0.721/0.798、QK0.578/0.730，第一次输入与未来整键QK的Spearman仅0.337/0.334；同source+精确输入父亲和切换的方向和规模有限。5% formal成功整键换属的事后多指标坐标搜索可使峰值未缓存约−16.59/−17.60%，QK−15.02/−17.40%，实际cache不变为假设（e3ccd42a）。该上界不表示实时可兑现。26种有界第一键保亲和在线历史重放，HTTP data-sent KB 估输入准确，但无bytes臂通过预定多指标，精确token臂仅一个留出方向通过且尺度窄（950f6886）。保初始原ring、已完成且无活跃的完整key至多一次迁移16组，最有利规则全cold压力实际未缓存降2.81/1.65%、QK降0.69/0.48%，所有预定门槛未过，零代价对照也接近（4e1e68e1）。A16外部实际790批164592键约18.88GB，按128 tokens/key及896B/token累计操作均价0.10374µs/token；原外部访问并非换属后保证，暂关闭二次路由/迁移正式。

A16原 relay MAX_GENERATION=1152 同时约束供方、助手及实际metadata。184之前降槽的旧算法遗漏助手上限，对192原范围不影响；扩槽单独改变cap会使实际196满载下523/523旧协作丢失。原354稳定步×8×39=110,448实际H64 decode，1 CTA/有效生成行，512线程、128reg、224256B dynamic shared，可同驻留1 CTA/SM，148SM ×8=1184行。原实镜像CPU执行Graph分档，197槽自动补1182行FULL decode，198补1188行进入第九波。197需联动 generation bound=1182，容量缓冲仍不增；增加内层1664档防止1540–1664有效行跨2048。代表保原预填与填充价格的197满补条件全窗+1.16%，67%补3槽+0.91%，未计闭环演化。历史A7→224同C实测总TPGS−5.43%，保留负向，不直接赋予新候选性能信用。

单物理GPU4实际原 H64 paged decode，9个形状1146/1152/1164/1176/1182/1188/1200/1248/1344，共同Q及原cache结构合成输入，eager和CUDA Graph共18臂×40、18轨迹、25/25件完整收齐（1148b840）。FP8输出/scale每次poison后逐位一致，共同原1146查询前缀逐位相同。Graph1152/1176/1182/1188中位133.600/133.664/134.432/145.424µs，1182→1188配对+11.120µs、40/40，真实确认临界波次。仅据此准备197槽容量、1182 relay guard及1664内层capture耦合候选，必须完成原功能门禁并附额外全8卡有实际生成、双角色实际超过1152行且15层影子正确的真实验证。此处尚未执行候选功能或正式采样，原A16仍为最优。

### 2026-12-31 A19 197槽实际反向与原cadence边界

A19与A16同固定C1888，最大活动槽192→197、relay生成行上限1152→1182、decoder replay内层补1664。原生产14挂载仅planner变动，保留原DSpark5、复制流−1、原2TiB共享KV和112GiB/卡。真实门禁13项、12组84路径及独立44/44通过。额外真实406个请求、八卡[196,2,2,2,2,2,2,197]长生成负荷，两对实际高生成行1176/1182，供方30层逐值、助手30层有限值通过（5d01a456）。额外功能门禁没有AgentX计分。

A19唯一正式C1888结束，37,712发放、37,425成功、287宽限取消、0正式请求错误。原CREDIT最后回收超时单行保留。940.003177秒、原固定14/14、HCA v3与完整九步原始收件均通过。实际Total TPGS/GPU 527,069.27，输出3,980.39，TTFT7.33s，TPOT36.41ms。相对A16 543,340.03/4,174.21分别−3.00%/−4.64%，保留A16为正式最优；A19固定原件2dce8759、独立cb0111e7、完整收件4952d013。实际公开锚490,864.24，A16已验提高10.69%。

340–900秒每臂56个完全包含的物理快照，平均活动1523.35→1550.96，新配置实际占用超过旧192的31.41槽，仍低于旧192总16.45槽，八卡生成38514.37→36573.63/s（−5.04%），每运行槽25.28→23.58/s（−6.73%）。原Rust55个完整10s间隔独立分解为运行数+1.84、每槽每秒草稿等价组−6.05、接受长度−0.73、余项−0.00个百分点，删除任意连续60或120秒仍负。固定模型的八波资格未能保证成熟期每槽执行率。实际物理与独立worker分别4ccd6e69/3884c3d8。按实际唯一正式身份绑定同源诊断，检查197容量下的真实layer clock和图档，诊断无正式性能信用，禁止重复有效正式。

原A16诊断中前300秒81个相邻96步预填周期，额外释放步骤24/32/48/64/72时按实际HTTP ACK、missing rows及首token钟，与原rank每步65536容量、每请求8192行上限共同约束。不增预填步的早完成上界分别77/92/166/376/596个，对应即时生成组5544/5888/7968/12032/14304。按原真实FULL图档跨阈值交叉留出计价后剩3627/3900/5282/8254/9979组，最高占早期实际FULL组0.39%；0至6实际missing row候选均0个。原prefix cache store不带完整SWA窗口，不能由cache usage认定纯decode资格。原27212实际诊断成功逐rank与路由和usage完全关联，不导出请求身份（37e3dc89、cdf16c31）。只减128尾窗口重放的匿名完整链、免费存储及传输条件，保持长请求早期整块时钟并缩末块，保389/523实际协作才约+0.27%整窗；直接缩首块负向。关闭单独节拍/尾窗口服务试验，保持原功能与实际SLO合同。

### 2026-12-31 A19 同源执行归因及晚图填充隔离

A19 独立同 C1888 性能原因诊断完成，预热20,909/0/0，诊断期28,161成功、390宽限取消、0请求错误。原 PM 分项失败保持，DCGM、HCA v3、两段各八卡实际GPU Trace及10项原终态收件通过，原16份轨迹1,567,390,536字节逐SHA验证（4999c537）。该诊断与唯一正式成绩分开。采集前300–390秒实际rank scheduler步4065→3821、平均scheduler耗时−1.65%，实际行/步−0.96%、outer物理行/步+0.89%。

独立A16/A19全dispatch实际激活和残差选择/恢复形状重建，八卡完整分别511/510步。A19的1664内图在510中暴露183次，主稳定317步中315步全8卡可确认形状，120步为1664。两步全局首GPU延迟约6.88秒导致原1秒匹配拒绝，保留原失败后使用唯一八卡实际行签名及每卡真实start/submit区间重绑定；另外两步无完整gather/scatter故不授形状信用。A16既有354步三数组逐值复现。保留实际M128扩展440/453步，同mode、是否含M128且1.10倍近形303对，整步差−0.02ms，再固定inner档196对−1.92ms；1.25倍同档245对−0.67ms。主稳定近形结果亦横跨零，实际工作构成和极端采集步不能当作候选直接执行退化（12602ee5、adda9a60）。

A19真实H64 98,904/98,904个生成核的GPU grid、CPU query和原调度行逐值匹配，无缺失。A16/19核时长均132.56→133.47µs，下一层最迟入rank对应144.12→145.76µs；控制1%生成QK和平均上下文、同CTA波、同inner/M、≤30行差的本地纯解码/近形预填分别13/15对约+1.53/+1.54µs（70c06fe9）。成熟正式每分钟8卡频率样本仅−0.32%，原940秒独立平均功率−1.33%，每总token能耗+1.72%；采样不是逐步限频证据（37e750c2）。

原L24实际固定有序路由，9,814有效行、58,884专家选择保持，1536→1664仅增128全mask物理行，均固定M240。独立八卡40轮eager/Graph、同输入有效BF16及交替变更输入恢复逐位通过。Graph最大设备时长配对中位增加1.54µs、26/40，host增加2.15µs；eager−1.02µs（26888afe、90c67c1d）。对原稳定120个1664步×20晚层按Graph实测机械计3.69ms/47.60s，仅0.01%条件时长；不能解释197槽成熟每槽生成−6.73%，也不表示真实>1536有效行可回退到1536。保留A16 192槽为最优，不复测A19唯一有效正式。


### 2026-12-31 同GPU AF 固定域实测及真实互补计算干扰

同原实际镜像及固定DeepGEMM源码，只在B300和显式隔离开关下启用52/60 SM缩域。原全148跨CTA进度与共享ring语义逐项核对，实际布局FP8/FP4同源、两个物理分区各独立buffer，8卡一致切换。三次构建负证据保留，分别由挂载路径、原Git helper、同镜像运行库版本对应的官方签名ELFutils头文件明确解决；第四次真实构建成功，802件运行时include验证，隔离扩展d1c1b2fd。

六种真实代表路由（四个L19混合和两个L24晚层），F52/F60各测全148、普通缩grid、Green缩域、Green互补marker，单批/双批各40轮、八卡，共46,080 rank-wave。原有序专家选择、有效行/掩码、权重、receiver与全卡参考BF16均精确，后置96份Trace共192个实际专家核与互补marker完好交叠。双批同轮marker/full倍率52为1.94–2.13、60为1.75–1.89，普通缩grid与独立Green之间差异很小。一次严格idle发现4MiB拒绝，在实际8×0,0恢复后才启动未开始的G10；原失败收据留存。独立原件合计312件，实测归档659a7dd5/dec28fd8，六锚独立5065b4cf。

补两组同GPU真实FlashMLA与F干扰，A原真实稀疏索引、Q8192或两批4096及合成QKV，F原G09路由。两组共7,680 rank-wave，双侧poison以及A FP8/scale、F BF16逐轮精确。52/96和60/88两档双批F并发/单侧1.0172/1.0218，A并发/同域串行1.0607/1.0678；组成时钟1.0246/1.0339、联合跨度相对同样缩域串行0.8009/0.7673。串行每rank每波CPU提交中位多24.00/23.58µs另列，后置实际A kernel交叠最小45.79%/64.51%，均为隔离而非服务成绩（71783991/4658a2b7）。

六锚逐波实际F计价、A实际核边界交接和另一采集留出按层选择，允许A借用时同请求布局EP8仅+4.26%；计入真实A/F干扰窄覆盖+4.07%、宽覆盖+3.73%，相对现役A16+9.01%/+8.66%。免费双向任意抢占的条件同布局+6.82%；更宽F64/72/74仍要求F双批核耗时在全148的1.13/1.05/1.01倍之内才能两采集均+10%，F80全速也无解（a83d265d、cf07fc5b、69ac9bcf）。现役A16保持固定C1888正式最优。该轮证据不足以启动完整空间分离正式服务。

### 2026-12-31 固定rank的协作配对及硬预算

A16完整12,075协调步旧planner逐值重现，稳定354步穷举合格一对一，523→538对、2,955,136→3,020,544行，最忙rank行和仅−0.0025%。保持实际消费者时钟且免费移去变更对的旧等待、助手工作及新donor整段投影的偏乐观条件整窗+0.36%；固定原donor/移动量替代合格helper的1881组事后选配，在同原远端时钟或1.1倍时0收益；统一打九折远端费用也仅+0.11%（8a76bb8a、787b303f、fb4d8275）。保持原实际配对逻辑。

固定每rank 16/24/32/48Ki预填行，按原正式10,515八卡连续序列流体FIFO，分别603/343/210/92原纯step进入混合，未服务边界债务1.39/1.14/0.90/0.41M行单列；成熟2,554步新增3/2/1/1个且债务0。严格354混合步整数Q/K链、192槽、65536总行、旧非eager及延迟生成收费，16/24Ki分别14/2个采集段无法实现全cap，被保留原路径；两旧顺序代理条件+0.17%/+0.13%和+0.07%/+0.04%，32/48Ki在该稳定样本无触发（8df2a0ed）。保留原预算，未新增正式。


### 2026-12-31 真实稀疏 Attention 的缓存局部性及早期批处理节拍

32份真实 Q8192/H64 整数索引共262,144查询、167,077,184有效引用，148连续查询的逻辑重复引用率91.49%，平均物理工作集7.75MiB。31形状训练、另一个实际 NCU 形状留出，最低索引排序的组内独立访问量变化−0.00055%/0%，随机排序增加约180%。实际GPU单卡六臂240轮保持逐行值与有效索引，FP8及scale逐位一致。原597.39µs，随机排序599.20，全局紧凑597.97；逐步解除物理共享的148/8/1分组619.39/675.71/938.61µs。后者分别增加3.65%、13.09%、57.11%（ad81b7b6、479ed9c8、5647d06a）。

同场六臂单pass NCU 的原始应用及采样均成功，原控制器仅在显示简写符号与展开名比较时失败，原失败和18件原件完整保留。使用同 SHA 原生 NCU 导入报告的 mangled 名，六核和历史实际完整签名相同，各原始指标均相等。相对全局紧凑，解除共享的三个分组 HBM 读取分别多0.38/1.68/5.29GB，同实际额外 KV 物理字节一致到约23MB以内。各臂 tensor instruction 数1,964,544。此为缓存物理复用的隔离证据，尚无查询重排的正式收益（60f5f1c7、94a80be3）。

早期96步节拍的81段实际记录用于128/144/160/192/288步条件筛选。保留原请求到达、实际预填工作与新增延迟，分别减少15/17/22/31/37次混合步，但按实际纯步图档和运行组数计价均为负。条件事后选择的17次独立合并仅增加早期有效组数2.27%，使用过去可见信息选择并跨时段留出后仍不足0.43%，保留现有节拍。推算没有作为实际服务晋级依据（11fb6e02、5d90a18a、55cc1789）。


### 2026-12-31 原密集 MQA 的 CTA 整波分块

原 B300 H32/D128 FP4/BF16 无 schedule 模板每 CTA 4 个 query，148 CTA 一轮592行。96组原整数元数据/444次调用的资源计算和A16 19,920次调用评估后，独立原镜像构建六种Q2/3/4/5 SPLIT256模板。短、混合两个形状全部变慢，真实K192768、Q696的两轮降一轮时约缩时30%，Q606/Q732也缩时28%左右，Q538/Q775反慢约34%（5fc817bc、643310ef、388dabd7）。原不规则 K 的 scale 描述符向16字节对齐，独立复核时显式给零尾背衬并检查真实 storage 范围，原首次隔离记录保留。原默认模板保持。

更窄的原Q4方案在单长请求已超预算且总CTA波严格减少时，把原query cap向下取整到592倍数，每请求保留一次K gather和全量真实行。六个真实完整请求使用原安装MQA及DeepSelect，240对设备时钟全胜，全部有效BF16和有序TopK、变化输入及恢复通过。K221440/192768/183151/139000/91839/55680合计时间同轮分别下降42.75%/32.73%/22.84%/9.01%/7.24%/12.74%。实际设备区间包含原DeepSelect和新增调用；K预置及metadata构建的服务开销继续独立计价。A16按真实层时钟及单次额外调用25µs的六锚模型全窗条件约+0.62%，严格邻近约+0.46%（c3646afc、ff92db02、407113a1）。

新候选A20只改变C2源层FP4原Python planner，限制B300 TP1既有单请求超限、全量原预算和原分区。原默认及fused分支保持，6,000合成、96真实、6实机shape原/新整数规划验证通过（30a41de9）。额外实际长上下文门禁要求真实触发新计划、完整请求/输出及物理计数守恒，并保留原完整功能协议。候选正式收益等待固定C1888实际测试。

A20 attempt26 原完整功能13项及12组84路语义/KV通过，rank0实际冷430,080+8请求HTTP200、八卡物理计数和零前缀命中通过，但新增高K生效标记缺失，控制器原始失败保留，未开始正式。实际同镜像只读模型目录的0 GPU配置验证表明磁盘内层`deepseek_v41_text`通过`DeepseekV41Config`展平后，`get_hf_text_config`运行时类型为`deepseek_v41`，其H32/D128/topk512实际正确。修订版仅更改严格类型条件和门禁资格日志，原planner保持，旧/新guard在实际配置下0→592行，13个单因素反例和完整旧测试均通过。新的实际CPU 51项通过、attempt27启动，正式等待真实生效证明（615f16ec、b000d3a7、77ebcbcf）。

### 2026-12-31 EP8激活拉取局部性

528组原始真实专家路由中，L19/L20–39远端重复选择25.51%/25.69%。基于实际expert顺序和三种来源内slot顺序代理，含本地激活、不含权重竞争的理想32MiB LRU占远端选择命中7.58%/24.79%。保持各卡48专家及owner，跨独立L24捕获训练/留出的同卡顺序使16MiB代理命中增加3.41/2.67个百分点，卡间选择和有效行不变。实际activation TMA原使用EVICT_FIRST，准备同头NORMAL/LAST隔离以及同卡专家的weight、scale与物理ID同步成套置换，须保留原有序输出、真实JIT和同工作量时钟。缓存计数和服务收益等待实际硬件证据（d5425be6、a291b017、20498233）。


### 2026-12-31 A20 固定性能验收及 EP8 等待边界

A20 retry2 实际13项原功能、12组84路径、430,080+8 长请求门禁通过。目录中真实7次新分块覆盖全部原Q，最大压缩K215,040，原399→508次调用、986→729波，独立门禁40/40。正式前旧祖先挂载表首次核验误把新增indexer计入A7，目标未创建正式runs；仅修正此祖先比较，实际正式启动的A16原14和A20新15生产挂载仍逐项核验（07346b94、16520d45、0212d711）。

唯一同C1888正式实际20,909预热全成功，900+40秒固定导出940.002697秒，38,370成功、251取消、0请求错误，原10秒取消credits返回超时保留。固定14/14、HCA原通过、终态9项收件全通过。A20总542,944.272930 TPGS/GPU、输出4,140.720301 TPS/GPU、TTFT 7.237894s、TPOT 35.044004ms，相比A16的543,340.030819/4,174.211152/7.116692s/35.033297ms，总−0.07284%、输出−0.8023%，保持A16最优（9d8ba9d4、13f8c9d41）。A20相对公开基准+10.6099%，由固定实际export窗口验算，不采用另一个有效记录裁剪窗口替换。实际worker原APPLIED一次在预热，`info_once`只证明记录到的分支生效，不能推断未输出rank或实际调用量。共同成功来源权重36,776的实际TTFT增131.846ms；成熟窗口变化随端点敏感。一次同源原因诊断已按原15生产挂载、C1888及原两段采集启动，诊断不进入正式排序，不重复有效正式（0596b452、7dfe7306）。

EP8原combine逐chunk等待所选expert owner完成L2写入。保持同warp固定任务、每chunk原FP32累加和输出，528组真实路由的假想先处理已ready片段，在原owner数比例迟到下早段免费扫描仅约0.19–0.26%局部收益，每额外扫描1%即转负；晚等物理档位等费用时oracle零。六原route fixture、11个真实原八卡时钟臂约束假想ready的max-plus模型中，全体最大可行/中点不收费收益为零。再给任意单peer假想迟到，按A16全部早晚post估计整窗最好约+0.420%，收5%附加扫描费约+0.275%，事后挑最有利peer免费约+0.711%。实际内部ready未采样，关闭该实现方向（880f0d43、a2a38374、b0ca0dcb、0cb33003）。


### 2026-12-31 A20 实际同源诊断与密集暂存边界

A20 原有效正式仍较A16低0.07%，A16保持C1888当前最优。原同源诊断预热20,909/0/0，发送27,877，成功27,453、宽限取消424、请求错误0，主进程exit0。两次八卡Torch及全部10项原终态收件通过，并保留独立PM原分项失败和DCGM/HCA成功。仪器采集诊断的固定SLO fail，TTFT16.22s/TPOT50.52ms，独立于唯一有效正式（9fee21a2、d6e34c79、fc318107）。

实际全16轨的3,915个严格变化MQA组全部使用新分块，原16,302→19,158次、52,620→43,992波。相同Q/K和新旧调用/波签名的694组三源层完整路径缩时18.29%，594组更快，未改变169组耗时+0.71%。真实两段互为训练留出的1.05倍同签名计价覆盖1,644组，条件卡级路径缩689.34ms，冻结其它层时钟分别重选最晚入场或维持各rank原FFN持续时间再重选最晚退出，固定整窗条件+0.63%和+0.04%。两模型不动态模拟专家同步反馈，原实际正式持平现象不能由任一条件模型直接归因（6d7b1bbb、d0e130aa、9d3b76f3）。在扩展M128样本时统一双臂卡内有序及层边界条件，原始全样本保留。对当前/后继端点出现长Gloo等待的实际步另外单列，禁止把采集异常归因于单算子（65dfceea）。

同源已准备一次K的两个真实单请求，保持原Q4/DeepSelect，K336384/Q8192设备11,457.34→7,837.15µs，21→14调用/波。K139000/Q6641 3,067.17→2,929.90µs，12→6调用、波保持12。各40/40配对以及全量有效BF16、ordered TopK和变输入恢复通过。实际A20成熟稳定3,816可调源层组，仅12组同时满足1.25倍近形及原新调用/波严格同签名；每组计25µs后条件整窗仅+0.03%和+0.00%。更大单请求外层预算还受实际内层512MiB运行时二次分割限制，单改外层的真实形状重放反而增波。关闭单独正式方向并保留原隔离实证（9ed808dd、d2accee8）。

### 2026-12-31 EP8 实际缓存提示、同卡专家顺序和完整反馈链

真实L24 top1四臂分离进程原stock、NORMAL、LAST、后stock的设备中位636.48/628.35/655.81/678.59µs，实际JIT仅目标activation TMA描述符立即数改变，原combine仍同。前后stock自身漂移+6.62%，NORMAL较首stock中位−1.28%且尾部变长，无晋级。真实同卡专家物理顺序进程内AB/BA、固定owner且权重/scale成套重排、有序输出逐位对照，40轮19轮候选快、配对中位+2.77µs，关闭（de09f415、26a1c14f）。

真实原native EP8的G09/G18/G10/G04各使用原真实路由、合成A输入和原真实A输出→FFN准备，直接与七边暂时平衡F输入/回传比较。每个真实形状均有20层固定QR和合成反馈QR两对、各40/40实测缩时、全部逐位验证。反馈链配对速率+9.09/+7.60/+5.93/+6.78%。真实形状与传递条件1.25倍计数支持A16/A20 108/123步，原同场实价条件整窗+1.03/+1.03%，每活动层再收175µs后+0.57/+0.55%；再限错峰和最重卡位置则约+0.12/+0.09%。原DP同步已有真实row数，候选必须验证原global NONE身份与双向独立通信及实际缓存、共享权重/scale等价；若需额外绕过编译路径要按实际rank-step另计费用。通用额外缓冲估1.87GB，当前支持实际形状条件单步约438/395MB，仍需真实并存显存及完整功能门禁。继续增G23/G17真实原生控制及配对覆盖，尚未派生正式（a8f3c436、2559c9b0、a6ec52af、abc6ed87、e88f628a、2b8575f1）。


### 2026-12-31 A21 EP8 FFN 双向暂时协调

保持 TP1 DP8 EP8、原 Attention relay、专家权重归属、Graph 档、192 slots 和 DSpark 5。对真实原生 A→F 二十层链，融合四个 prepared fields 的独立两锚 G09/G04 及同场直接返回控制各40轮逐位通过；按六组真实服务入场时差实施设备延迟后，G09四组每层配对中位缩638.75/693.89/671.33/740.09µs，G04两组737.39/712.47µs。真实可启用步与原到达错峰、最重卡及已测费用共同限制整窗预期，按每步200µs及每层175µs收费的固定成熟窗模型中位约+0.61%，真实干净窗口频度留出为+0.54%/+0.38%，严格时钟支持更窄。仅作为候选完整服务验证依据（8343a9aa、923ee0af）。

候选只在全局真实 NONE 且八卡真实行全正、逐项等于同步 token 向量时分摊。对称 scratch 的动态跨步隔离实际224 ready、448去/448回、896个逐edge检查与24,154,253,248B，全部通过；原首层 readiness 必须保证上一计划占用结束，CPU去除该信号缺222项依赖。A21 采用 fresh BF16 输出。实际 CPU 51/51、21门禁/18生产挂载全部逐SHA，真实模型 gate28 原13项和12组84路径保持，额外一完整G09八卡步骤20,884行转交、7边首层ready、640共享权重及scale字段和160卡层 stock/peer 输出逐位、finite及prefix SF核验；原relay前后4对表逐字相等（eeb40c13、aa90b66a、e23d362b）。

唯一同C1888实际20,909暖机成功，900.000585秒发包及40.000552秒回收，38,195成功、243取消、0正式请求错误，原10秒取消credits超时保留。固定14/14、HCA、slot与完整原收件通过。A21 542,181.048713 TPGS/GPU、4,119.911240 Output TPS/GPU、TTFT 7.413047s、TPOT 35.420029ms，相对A16总−0.213307%、输出−1.300842%，不晋级。八rank实际INIT/APPLIED均出现；一次首次标记仅证明正式阶段真实激活。共同源21,235来源/最小权36,817，TTFT +313.034ms，HTTP waiting +313.072ms，start→ACK仅+1.000ms。成熟55完整Rust窗口每活跃槽草稿组7.74898→7.68204/s、接受长度+0.024%，说明需继续定位执行周期，不能从局部速度直接推出服务吞吐。实际同源原因诊断已单独绑定，诊断结果不参加正式排序（185a0ff9、aa737ccf、fe7f7885、3d34303f）。

收件终态判断区分主unit、被动观察器和实际GPU idle。首次同源ACK只读聚合严格idle拒绝，保留原失败且没有读样本；随后八GPU真实0,0且无计算进程，再以原脚本成功完成一次实际聚合。没有放宽原资格或重复有效正式。

### 2026-12-31 A21 后诊断与真实周期边界

A21 同源诊断原 PM、DCGM、两次八卡 Kineto 及完整10项终态收件均通过。诊断27,251次发包对应26,722成功、529取消和0错误，仍保留10秒取消回收超时。正式 A21 维持此前唯一成绩，诊断统计独立。尾随观察器在清理后读取共享池容量失败，原失败照录，诊断性能口径使用清理前实际池与原控制器。A21 真实保存346个完整GPU稳定步，混合模板组按卡记录，单卡实际晚段M240与其余M192共存。源同一匹配端点前后，早层入场多1.81ms，早层FFN段少2.43ms，整步差约−0.01ms。额外将实际极端预填与不满足源时钟形状关联的组单列（c61a029f、55b52e7c、311f0c98）。

A16 同一诊断窗口重放固定 96 步节拍中的有限提前释放，以过去已观测的等待和实际余量选步，并向每次动作收费。成熟段逐步最忙卡行数的有利条件只降0.19%。排程仿真记录提前行数和全量债务，整机验收继续使用实际调度及固定 SLO。A16 保持当前正式最优（bcdd1e2e）。

### 2026-12-31 FULL 小档的两个相反物理效应

使用 A16 实际早期的两个八卡有效行向量和历史两个路由池，在固定权重、选择和有序有效行下隔离384→294及480→432。前者保持M64，Graph FFN节0.88/0.83µs；后者M128切M64，FFN反慢20.75/18.18µs，两池各仅1/40轮更快。单卡H64两个档各少一波，Graph节14.37/14.34µs，均40/40轮。八卡原输出、两个路由池、两种图模式及单卡FP8和尺度逐位通过。合计真实命中357/635步，其中33步发生在300秒后。按40层FFN及39层H64的条件时间折算，两个小档合计节0.04/0.11秒，占940秒的0.00%/0.01%；保留原慢尾后第一路由算术均值多用0.24秒。当前继续原图档（8f91dfc1、94edd976、0d6e27ef）。

### 2026-12-31 H64 KV 缓存提示和主机发射暴露

原镜像 H64 1,152 行的原版、NORMAL 和 LAST 构建在4,896条设备指令中仅更改五处缓存策略常量。固定同请求共享或离散两组索引，单GPU原件24份、16条实际追踪和FP8、尺度、LSE逐位通过。自然 Graph 的共享索引下 NORMAL 节0.08µs，LAST慢0.27µs；离散下两者慢0.99/1.04µs。保留原提示。实际成熟首字后在途成功请求代理中输入不足1,024的467/818,328。使用两场真实诊断原轨，110,448次H64的发射返回至 GPU 开始中位提前87.53ms，67次露出上一同流核结束至本核开始之间的主机提交，按每次8µs最多约0.52ms跨卡累计。以独立调用的 eager 事件差设计主机方案时须先核实实际提交暴露（2d9eb13f、acb78995、7d887d0c）。

### 2026-12-31 MegaMHC 原生量化输出融合 staging

同一原镜像、同一数据和固定预置有序路由，比较原MegaMHC BF16加原Triton staging，以及MegaMHC同时产生BF16与MXFP8配合仅路由写出。共享尺度底层分配到物理M块上取整，向融合 MHC 传逻辑行视图且保留原stride和完整storage，向原 staging 传实际物理容量。首轮及改变激活、路由值后的BF16、FP8、两种尺度、专家有序ID和权重逐字相同。原件83份、16轨迹、四形每臂eager及Graph各40轮。1,152/3,171/9,338/17,524行Graph配对分别多用0.77、节1.22/9.30/20.86µs，最大两档40/40更快。用A16两次真实逐卡轨迹核对50,027条早层路径，另将3,781条逻辑行与物理几何不一致的路径单列。限制实际行数4,096以上、1.25倍近形的12,787次调用，固定其他时钟时Graph/Eager整窗条件收益为0.15%/0.09%，每调用加收5µs后约0.08%/0.03%。保留原路径和正式成绩（d538894d、595079b0）。


### 2026-12-31 A16 早段真实 FFN 形状与到达时差

成熟 A16 轨迹没有捕获早段的大预填小模板组合。原同一 A16 工具、权重、C1888 与 20,909 请求暖机保留，新增一次诊断只读观察。发包后约第8和105秒各启动128步 Kineto，两次八卡采集分别启动和停止成功。原16份206,614,881字节逐SHA通过，256个全八卡步和100,301条RankWork观察独立联结，1,157个非完整卡记录单列。原发包36,170、成功35,787、取消383、请求错误0，保留取消credits回收超时。数据只进入诊断经验（0406fc73、f5721f24、593cf1de）。

24个八卡全正、全局NONE、大预填步为两段19/5。第一段12步实际M16、6步M32；逐卡前20层共3,840条真实准备和专家记录，模板与形状推导一致。两段专家核入场的跨卡时差中位13.62/10.25ms，退出时为0.81/0.61ms。第一段没有旧隔离样本能同时保持模板并进入1.25倍近形。实际每层、每rank准备开始减同rank前层专家退出，保留共同窗口和相对差供重放。首段和第二段可复核的最大相对延迟为33.12和37.69ms（f8806211、1113c3e9）。

独立八卡、本地20层FFN分摊的148形对照为历史实际行数与A7有序路由代理，1,181/1,184设备配对改善，逐形中位合计11.91秒，前300秒贡献11.25秒。单独改变M的158形同真实行数对照中，47个M16/M32历史步按局部20层计价，升M64/128/192分别节5.24/5.60/5.62秒；成熟小样本无一致收益。原正式A16保持（4d7d9945、3f6e1f57、973e825a）。

早段全部47个原真实低模板大峰步本就有已激活的注意力协作。当地填充候选可依据原八卡全正的NONE同步状态和真实协作活化，将范围限制在前20层。候选用原BF16和原路由准备有效行、按新M写共享缩放，只初始化新增尾部对称缓冲。负ID禁止送routed专家，额外shared和combine仍真实执行。FP8尾部需浮点零；对整数零的早期SM103编译失败另存。修订后193/M64、452/M128和两种尺度stride全部离线编译成功。原与候选各走一次门禁影子、未改形rank也必须参与同序；正式仍只运行一次原或候选路径。将独立实验与受真实错峰的设备链分别归档，当前无新的正式成绩（2979ae72、97e11762、92b5ae9a）。

### 2026-12-31 A22 早段 FFN 补行的实机复测、部署检查和功能门禁

对真实早段轨迹选取18个M16/M32形状及3个M64形状，八卡使用主模型前20层各自的真实检查点权重。每形12轮，三种相对到达时钟分别配对比较原位和补行。各臂共用同一份合成BF16输入及有序历史路由代理。独立复核178份原始文件、6,720对BF16逐位输出，以及实际设备等待和原路由计数。18个M16/M32形状在三种时钟下均216/216轮主机和设备缩时，逐形配对设备中位数合计分别节3.04、3.05、3.05秒。三个M64形状在真实相对到达时差下仅合计节17.69ms，其中一个回退。候选仅选择原行数不超过192的卡，使用物理452行使M16/M32升至M128。实际权重重放的层间等待用于验证机制，端到端收益由固定C1888正式结果判定（19504051、ca71f80c）。

对原A16、A20、A21三次C1888诊断，只计全局NONE、八卡真实行全正、单卡大预填量达到32,768且原注意力协作已实用的步骤，分别47、52、47步满足补行条件，全部位于发包前90秒。各臂分别有26、21、30步与实测候选在补行卡数一致、计数特征1.25倍内。应分开报告首90秒和成熟段，并在正式原始日志中核对八卡首次实际活化。仅记录每个worker第一条成功执行标记，标记带原有协作序号及八卡逻辑和物理行向量（b435b84c）。

首次目标部署前检查保留原回执，51项有50项通过。已挂载的四个新增Python模块未被登记到继承自A16的导入映射，因此全挂载导入校验拒绝。第二次在独立资产根补齐映射，以实际模块的 `__file__` 校验20个Python导入和Rust二进制。目标51/51通过，原候选GPU路径与挂载字节逐项相等。派生功能门禁时，从同一份挂载清单检查导入映射的键集合，再使用实际目标导入与文件摘要复核。在真实门禁前保留不通过的目标检查，修订独立收件。A22当前进入原13项和额外大预填的影子门禁，正式成绩待测（7685cc0e、15b36731、f98d9b6d）。

八卡实际功能门禁通过原13项与12个额外高预填和背景请求。一次完整协同步将七卡各6行补到452行，真实供方32,774行。前20层共160个卡层输出逐位一致、全有限。140个卡层实际从M16切为M128，供方20个卡层保持M240。原注意力协作前后记录逐项保留。该门禁证明真实选中时的功能等价，正式回放的触发频率和吞吐差另以实际样本核对。

正式计划第一次仅校验调用读取了已拒绝的旧目标部署检查回执，参数装配失败后保留原输出。对正式计划只接受与实际门禁启动及绑定清单相同的成功部署检查版本。使用通过的回执刷新路径后，唯一正式计划通过，仅启动一次同并发正式回放。控制面应记录实际通过的部署检查路径和哈希，避免从固定默认名称猜测最近成功版本。

同C1888唯一正式回放通过14项固定检查。A22为523,039.82 Total TPGS/GPU、3,966.87 Output TPS/GPU、平均TTFT 8.08秒、平均TPOT 36.20毫秒，37,099成功、301宽限取消、正式错误为0。相较A16，总吞吐下降3.74%，输出下降4.97%，保留A16。回收时等待取消credit归还的10秒超时单列，完整保留原CREDIT终态。隔离实验证明小模板补行能缩短被选中算子，整窗结果要求另外核算触发频率、请求构成和下游时间传导。

### 2027-01-01 整块预填转交的原批次投影

在 TP1、DP8、EP8 的同输入影子执行中，两张接收卡由 1,128 行解码变为 9,320 行混合执行。首个逐字节差异出现在 L0 FFN 输出。独立实机对照确认，BF16 专家路由的 K 分段由 4 变为 1。按接收卡原批次大小重算保留行，恢复原专家编号和权重。L2、L8、L14 的索引器打分也按原批次重算保留行。

合入这两处修正后，两张卡各转交 8,192 个预填行。八张卡的 32 个恢复后模型输出张量和 23,788 个公开 KV 页逐字节一致，原保护页和两个原主卡的页表见证均通过。两张接收卡各 35 处采样边界一致，原 13 项功能、12 个共享 KV 用例和 84 条路径通过。归档审计覆盖 3,103 件原件及 1,510 个请求。该用例覆盖无已计算前缀的单向转交。后续已有前缀的同输入对照中，原主卡保留已计算的 8,192 行，转交第二个 8,192 行分块。两轮首块提议被八卡一致拒绝，实际第二块通过，八卡输出和 19,706 个公开 KV 页逐字节一致。双向转交和固定 C1888 各自仍需验证。

同类布局变更先比较完整原模型输出和实际公开 KV。若出现差异，以各原主卡的真实行序定位首个不同算子，并核对改变前后的投影尺寸、分段、权重及专家编号。独立收件比较先统一 JSON 数组的表示，再核对值、实际 GPU 身份和每份原件哈希。此次目标机回执 SHA-256 为 `5b6cf5fd8c1b752cbbff0c81d1ac6260d6d787c93592dcdd05a97244c22066f8`，原始归档为 `f91be9432c5a17bd51ed65e75a936d1fed4ab90057c6ec98d996aed4038f9666`。

### 2027-01-01 A23 整块预填的正式入口和清单预检

冷态双向交换及四个原主卡已有 8,192 行前缀的双向交换均通过实机影子门禁。八卡的 40 个恢复后输出与公开 KV 逐字节一致。已有前缀的控制还覆盖四张接收卡各 35 个观察点，确认双向角色上的原保留行。

首次正式意图从门禁派生产物，正式 Worker 保留了只在诊断目录提供的模块导入，进程在就绪前退出。去掉遗留观察入口后，Worker 就绪，但控制器仍用基线指纹复查三处明确替换的生产挂载，导致发压前退出。两个失败均无正式样本。后续在实际目标镜像检查 42 项生产挂载和五个相关模块导入，继续以同一生产候选清单验证真实容器。第二个修正仅涉及控制器的重复校验，原试验 Worker 文件逐字节相同。

A23v 首轮有效的同 C1888 回放通过固定 14 项及平均延迟 SLO。每卡总吞吐 523,846.18、输出 3,957.78，TTFT 8.03 秒、TPOT 36.15 毫秒。成功 37,025、宽限取消 338、正式错误 0。相较 A16，每卡总吞吐下降 3.59%，输出下降 5.18%，保留 A16。首个八卡转交记录位于发包后 341.36 到 347.12 秒。按计数 1 和每 64 步的原日志，发包窗口至少执行 192 步。以真实 AgentX 纳秒边界核对首次触发、稳态采样及宽限回收，避免把全进程的触发混入正式窗口。

此轮槽位收件最初以旧候选身份校验失败。同一原件在修正精确身份后通过 90 次窗口内验证，保留原本机错误及后续通过记录。收件失败时先确认原正式进程的终态和已读取的原件，继续完成确有缺失的审计。

### 2027-01-01 连续两次 Kineto 采集的空档

四轮真实诊断的第二次轨迹中，每个 rank 各出现一次长设备空档。与同 rank 第一次采集的 CPU 活动条数存在对应关系。原镜像单卡对照记录约 247.81 万个 CPU 活动和 30.98 万个 GPU 核。第二轮自然分代回收时，原路径最大的设备空档约 9.75 秒。首轮保存及可选聚合表结束后断开旧对象的动作映射，旧对象在下一次启动赋值时释放，空档降至约 0.18 秒，同时启动多承担约 9.67 秒。坏例包括仍持有旧对象时提前执行回收。停后读表、重复停止、延迟开始、取消待启动分别检查，自定义回调仍沿原路径。上述对照用于解释诊断边界，正式 AgentX 对比单独按无 Torch Profiler 的原协议计分。

### 2027-01-02 整块预填转交的设备准入时钟

A23M 混合回放诊断修正了首回放窗的页掩码。固定 C1888 每卡总吞吐 534,786.35、输出 4,063.18。A23S 在相同准入后释放未发布资源并执行原 A16 路径，结果为 529,134.79、4,049.11。两个诊断均未达到 A16 的 543,340.03、4,174.21。原始负载组成和实际队列有差异，保留各自结果。

隔离八卡试验采用 A23M 发送期的 65 个已通过形状，复用同一设备校验及八卡一致票，覆盖 220 个实际发送端形状。输入生产排在设备延迟之后时，1 和 4 毫秒截止分别保留 24 / 130 和 26 / 130 次准入。同流和依赖真实 producer event 的旁流结果相同。主机投票可提前约 46–49 毫秒，而原队列完成时间仅提前约 0.26 毫秒。输入已由 producer 提交到位的受控对照中，旁流通过全部 130 次。合成的页、标记及延迟只用于机理检查。错槽、摘要不一致和指定发送端超时共 520 次，均为八卡一致拒绝。

实际准入读取由先前 GPU 工作生成的页表、槽位和 token 视图。变更流时必须绑定真实写入完成事件，票失败后仍保证后续写入不能覆盖在途读。按上游事件可用、不可用分别测量，再并列报告投票完成、全部设备完成和保留准入数。保留 A16，同并发正式成绩仍沿原合同。

### 2027-01-02 原 EP8 专家回写的归并位置

用第 19、24 层各 24 个实际物理专家路由作八卡隔离对照。保留共享及六个路由专家的归属，把部分尾行的 BF16 贡献者送到同行较轻记账端，按原顺序以 FP32 逐项求和，结果直接归还原请求卡。分组写入和归并按行数差分担 3/8 后，第 19 层 24 个形状的配对设备合计从 39.12 降到 27.54 毫秒，192 次全部缩短。相同策略在第 24 层从 8.54 变为 8.77 毫秒。SM103a TMA 的真实对端写回通过八卡逐位核验，同一逐端口夹具的 TMA 返还前段从 42.27 降到 31.37 毫秒，直接 GPU 写回的降幅略大。

以上先核对七槽汇总和八卡完全归位，再校对真实原层权重产生的贡献者。实机至少检查八卡的原专家计数、原请求最终 BF16、所有未参与输出、信号前后的写入可见性，以及连续轮次能否安全复用槽位。把专家本身、输入路由、归并与模型前向分别观测，不能以隔离结果更新服务吞吐。


### 2027-01-02 原生归并的远端共享槽和连续复用

在同机独立运行未改的原生 DeepGEMM 对照。使用第 19 层实际检查点权重及 A7 第 19 层的有序路由，24 组内核时间累计从 50.78 降至 43.20 毫秒。第 24 层路由对照为 14.85 与 14.93 毫秒。首版第 7 个样本出现 BF16 差异。助手必须等待原卡共享专家槽的发布，即使助手没有对应路由专家的贡献。修订后八卡输出和各专家接收数全部通过。

搬移控制与完成标签使用独立的 256 字节对称区，用原生每卡 grid 标签核对归位。两组真实行形交替，上一层的 FFN 输出经逐行 RMS 驱动下一层，连续 20 次前向在段内无逐层主机栅栏，检查 399 次卡角色变化。前四个形状对在无延迟和注入到达差下均缩短，两个均衡负控均变慢。随后在实际安装的 vLLM expert.forward 上补 48 组，22 组实际启用，复验 CUDA Graph 回放与设备归位。

A16 两段各取 32 个真实批次行数，路由使用两套不重叠的 A7 有序代理。在分担 3/8 行数差时，64 组在两套路由下均缩短，每组取较小降幅的均值为 12.88%。按 A16 原时钟、另一段留出、形状邻近和每层 25 微秒估计约 0.31%，仍属隔离条件估值。正式排名继续使用 A16 C1888。


### 2027-01-02 多模态入口与早期 65K 大批次

首轮八卡全模型的 API、图片准入和 12 个共享 KV 语义用例全部通过。1,513 条额外高占用请求全部返回，归并设备标记为零。原模型以 DeepseekV41ForCausalLM 解析到多模态包装类，其语言分支产生 language_model.model.layers 前缀。较小隔离夹具只使用了 model.layers，未覆盖真实构造路径。修订后按精确的主模型早层路径匹配并记录实际层的装配。

补测 A16 原发包初段的 81 个实际高峰形状。3/8 分担仅 19 个在两套有序路由代理下都缩短，逐形取较小收益后的平均变化为 −1.04%。单卡上限收窄到 40,960 行。按 A16 原调度回放，300 秒后保留 2,211 / 2,224 个符合初版条件的形状。实际计时前固定方案行号和收发映射，避免每个迭代都重新展开物理专家槽。保留旧低效试验及新快路径的逐位对照。

### 2027-01-02 A24 固定 C1888 结果与 SWA 规划

A24 完成固定 C1888 39,025 个正式请求。总吞吐 551,516.93 tok/s/卡，输出 4,188.15 tok/s/卡，平均 TTFT 6.93 秒，TPOT 34.40 毫秒，协议 14/14。相对 A16，总吞吐 +1.50%，输出 +0.33%。固定 C1888 当前最优为 A24。

修订门禁的真实多模态模型返回 1,513 条请求，12 个语义用例和 84 条公开缓存路径全部通过。同八卡实际步骤验证三个方向归位 15,360 行。正式关闭逐步归并观测，结果沿用原 AgentX 文件和资源验收。

A16 发包前 340 秒包含全部 7,828 个 FULL 解码步。成熟发包窗口的混合前向需要单独验证。七组 SWA 的原地址窗口复用通过 CPU 解释器和 SM103a 编译。带回退的预填分块规划在 417 个历史形状逐项一致，本机 CPU 计时从 777.56 降到 203.51 毫秒。整机性能以当前独立的实际功能门禁和固定发包窗口为准。


### 2027-01-02 A25 混合 SWA 元数据正式验证

A25 完成固定 C1888 的 36,928 条正式请求。总吞吐 521,313.89 tok/s/卡，输出 4,002.71 tok/s/卡，平均 TTFT 8.388 秒，TPOT 36.050 毫秒，协议 14/14。较 A24 的总吞吐和输出分别变化 -5.48% 与 -4.43%。当前固定 C1888 最优为 A24。

候选合并了混合批次中的七组 SWA 窗口构建，并采用等价的 CPU 分块规划。实际整模型门禁中，六个 rank 的 59,838,040 个元数据值逐一相同，八个 rank 都覆盖三种分块比。最初的收尾脚本漏导入校验函数。保留失败回执后，目标机和本地均从同一批真实 Worker 日志完成校验。正式启动前绑定两份回执和所有原始门禁证据。


### 2027-01-02 分页预填写入与专家归并比例隔离

原 A24 强制 Mega MLA。其分页预填入口不读取每 token 的 SWA 索引和长度，FlashInfer 对应路径会读取。分别以 A25 七组窗口构建和 A24 八组原构建为控制，在 417 个形状、两种八卡布局下核对保留字段及 102,384 个原分块计划。设备配对累计分别省 11.14 / 11.49 毫秒和 150.46 / 149.83 毫秒。后一组在原采样窗口按全额计约 0.25%。两项均结束于隔离对照。

用 A24 的实际归并实现和第 19 层权重，选择满足正式形状门槛的 64 个 A16 成熟批次。两套 A7 路由分别对照 3/8 和其它比例，最终 BF16 与专家计数一致。1/2 在两套路由下同时缩短 40 / 64 形，转交由 660,417 增到 880,646 行。使用另一捕获窗口且加每层 25 微秒的条件估值约为 -0.048%，支持样本仅 71 步。正式配置继续使用 3/8。


### 2027-01-02 A24 成熟段时序与归并控制复用

A24 用原冻结 C1888 负载跑独立诊断，原 Docker 发包标记后约 445.48 秒请求一次八卡采集。每卡 128 个执行记录，其中 127 步由实际 13×8 DP 收发唯一匹配，125 步有后续连续时钟。前 20 层跨度中位 93.06 毫秒。120 步的前 20 层全部看到了与原 int32[34] 语句相关的 136 字节上传，后 20 层未出现这一模式。逐步最慢卡上传的设备时间中位 25.54 微秒，发射 API 中位 319.63 微秒。完整逐 rank 请求几何与旧 A16 两窗无精确配对。

四个 A16 历史行形使用真实前 20 层专家权重，比较 A24 逐层控制和首层上传、末层清除的路径。每臂对应 20,179,558,400 个输出值。多层位级、专家计数和发送方信号均通过。自然到达时逐形配对累计缩短 1.578 毫秒，加入最多 500 微秒卡差时增加 0.029 毫秒。A24 原采集的 2,400 个实际层中位卡差 2.325 毫秒。

追加从原 A24 取八个到达差分位，每形各用两套路由代理。自然到达和按实测相对时差注入的配对累计设备变化为 -3.639 / +0.621 毫秒，相对于各自原控制累计变化 -0.748% / +0.043%。注入窗口保留了台架本身的 FFN 输入准备。首轮夹具读回字符串序号后直接与整数比对，未进入取样。修正类型并验证全部索引与行数后复跑。

采用同一个 A24 行数方案，删去已低于归并后峰值的整腿，或把剩余转交缩至维持该峰值的最少量。原 120 步的逻辑转交可由 464 腿、1,209,035 行压至 260 腿、779,997 行。16 组八卡原权重隔离里，注入实测时差后两臂配对设备变化为 -0.073% / -0.389%。该隔离验证同时保留原 3/8 对照和逐位检查。


### 2027-01-02 保持归并峰值的留出对照

从其余 112 个实际 A24 步骤取 12 个峰值行数分位，每形使用两套固定路由代理。最少转交保持原归并峰值。24 组八卡实际前 20 层权重对照通过位级及信号检验。注入原层内相对到达差后，设备时间变化 -0.266%，18 / 24 组有正向配对中位。

两个台架合计只覆盖 120 个实际启用步骤中的 20 个。按两套路由较保守值计入约 0.025% 的原采样步间时间。这一轮保留 A24 正式配置，归并峰值变体停在隔离验证。


### 2027-01-02 长上下文分页索引打分

四组卡对使用原生 MXFP4 分页打分和 BF16 DeepSelect。按每卡 192 请求、每请求 6 行回传有序 Top‑512。对端直接写入相较 NCCL 在 70/72 轮更快，四档仍分别较本地增加 59.90、55.74、53.66、70.72 微秒。NCCL 及直接写入的有效分数和有序索引均逐位一致。

前三档使用统一长度，第四档用 A24 实际四卡归并出的均值重建历史。每轮打包和设备信号均计入。最终结论适用于分页索引链，整模型和固定吞吐验收继续使用 A24。

补测合并打包和 DeepSelect 直接写对端缓冲区。四档 69/72 轮快于原分段直写，设备配对中位较本地仍增加 23.84–34.86 微秒。与原对照的 32 组逐卡查询和有序结果摘要全等。


### 2027-01-02 六个解码位置的 TopK 重合度

用实际三源 WQ_B、打分、WK、K RMSNorm 和原生 RoPE/MXFP4 产出索引页及查询。每个物理持页端有 192 请求，每个请求六行。合成 QR、hidden states 与历史 latent 的各轮总长度相同。等长和重尾的近相关输入按有序 Top‑512 复算，每请求保留旧列中位为 1,651.5 和 1,389.0，逻辑旧列去重比例分别为 46.03% 和 52.28%。两端、主机和设备的计数一致。

每个源的页和查询互相独立，设备压力对照中的三源重叠不能替代原有层间依赖。当前依据本轮实测更新可见范围，正式并发和吞吐仍沿用 A24。


### 2027-01-02 本卡 FlashMLA 消费与压紧成本

D004 使用原有序列号和同一组本地页，对照原生、纯内核、预压紧和计入本步收集的四臂。八卡前 20 层、两种页布局和 24 轮配对均通过输出及位级校验。散页原生近相关为 2.451 毫秒，分离档的配对中位增加 5.74 微秒。逐层异页压力对照按每层复制。提前给出逐请求去重映射后，计拷贝较原生增加 0.588–0.907 毫秒。

Nsight 单卡第 2 层原页不清缓存的读字节约 233.05 和 303.07 MB。A24 原轨的 127 个八卡步骤内有 20,320 个同类解码 CUDA 调用，前 20 层每步最慢卡累计中位 2.720 毫秒。缓存局部性、活跃 warp 及整条回放计时分开解读。当前正式结果沿用 A24。


### 2027-01-02 三源共享后的收集校正

A24 的 C2 消费者按第 2–7、8–13、14–19 层三组共享各自的源缓存。逐层异页的十八次搬运单列为压力对照；本轮使用三个共享 C2 源，在每源首层前只收集一次，然后让六层使用同一压紧页。所有臂与共享原页的有序输出逐位一致。散页两档的三次收集相对原生的配对中位变化为 +60.82 与 +109.04 微秒。近相关的三次收集与同页十八次重复相比变化 -543.28 微秒。收集提前绑定去重映射，在线计算映射及完整服务时钟仍需独立计量。


### 2027-01-02 同源全局索引映射复用

使用三个共享 C2 源，每个源执行一次原生全局索引映射，前 20 层的映射从 18 次减为 3 次。八卡 CUDA 图交替改变源 TopK、分块表和有效掩码，128 组输出逐位相同，32 轮最慢卡的设备配对中位省 30.26 微秒。独立 Eager 提交流程配对中位省 350.28 微秒。

负控令一个消费者的 SWA 有效掩码与源不同，盲目复用逐次引入差异。该消费者走原映射后恢复逐位相同，映射数变为 4。复用只在当前前向的映射输入相同且稳定时成立，保留原 A24 服务基线。

### 2027-01-02 A24 原轨的后段与 DSpark 同种子

原八轨 127 个共同步中有 125 个连续到下一步，合计 16.761 秒。前 20 层到齐前与到齐后平均 64.51 和 32.99 毫秒，后 20 层 14.09 和 8.32 毫秒。P95 及以上七步的前 20 层两段平均 119.70 和 56.52 毫秒。最大跨步到达差 104.40 毫秒，到齐后 Gloo 只用 0.36 毫秒。随后的单卡 64,169 行超过 A24 归并上限，前 20 层耗时 465.36 毫秒。CPU 调度与连接器前置因果还需原现场证据。

第 20 源层和第 21 消费层的 C1 分页直读在 32 个边界比较中均有位差。125 步的 C1 原压缩 gather 共 637 次，第 20 层占 633 次。图融合保持原 Gumbel、缓存和实际验证，48 个独立卡场景草稿与缓存逐位同，40 个同时执行原拒绝验证。真实词表与归一化权重的 192 请求图重放，原方法到同种子融合的配对中位减 387.15 微秒，192 卡轮全部更快；先行首个 bias 为 403.43 微秒。五位置拆投影慢 114.87 微秒。两种融合的原轨条件步率约 0.29% 和 0.30%，由已观察段限幅。正式固定 C1888 本轮继续使用 A24。

### 2027-01-02 超大混合步的 C2 暂存分块复查

原 A24 第 81 步 DP3 上 20 项预填计 63,137 行，172 项解码计 1,032 行。随后的六步继续占满 192 槽。按真实 C2 压缩索引分组和五个整数矩构造 450 个合规历史见证，保序的请求切点均为 16+4 项、36,553 与 26,584 行；原始 K 向量没有唯一解。

在同一步、同一请求归属和输出排列中，以八个受控见证跑原生第 2–19 层 FlashMLA，对照一大块、两块同时保留、两块每消费者重取。所有方案的 FP8 和尺度逐位一致，主功能比较 614,455,345,152 字节。12 轮的最慢卡中位 94.183、94.653、97.750 毫秒。后两者按同轮配对多 0.502 和 3.491 毫秒。两块同时保留只在 BF16 暂存容量上有利。原正式 A24 不增加跨步延后或新的 C2 分块。

### 2027-01-02 A24 后段五个索引源的独立分流

原 A24 第 20 层实际行数 1,038–64,169，第 24、28、32、36 层本地注意力查询行数 1,038–3,592。原阈值 1,024。复查五源的实际 MXFP8 WQA/WKV 与索引权重、C1 第 20 层单 WKV，输入用受控激活。首次夹具沿用 C2 的带门参数而退出；按原 C1 检查点和已装投影改正。八卡 32 个小样和 200 个行形的原与强制辅助流输出逐位相同。五层每层的形状配对中位慢 38.85–59.11 微秒，所有 200 个形状的中位均慢。125 步跨形状复算仍显示后半注意力与索引值得关注，但该投影分流只覆盖归一化以前的小部分窗口，正式维持 A24。


### 2027-01-02 A/F 分离的 EP4 前馈与两波释放

原 B300 镜像的 L19 真实权重，F 卡 0、2、5、7 分别有 96 个原连续专家，与各自 EP8 半段逐位。12 个原行形的基线、四卡按行分波、保每卡 M 的尾部均衡及允许原生 M 变化的均衡用 21.54、31.23、30.66、28.46 毫秒。两种均衡计时前额外移动 18,168 和 124,937 行。只转移有序归并的 25% 和 37.5% 两档在 2/12 和 1/12 个形状缩短，合计均变慢。原分块及专家输入语义保持，全部输出与 EP8 逐位。

用原 L19 路由器、同九组 A24 行形及受控激活补验一次合批，局部设备 12 组计时从 35.46 降至 31.95 毫秒，原 EP8 为 25.99 毫秒。按 A24 原时钟和每波实际专家核比例复算九步，合批等待压过设备节省。无 A/F 传输条件下，原按形两波约 −5.04%，合批约 −27.34%，合批后保 M 均衡约 −27.12%。保留正式 A24。隔离包 142 件，SHA 0996db54c2f4d35501b3e2599cbf910c95c77b26a78164304d4fa4032465c923。


### 2027-01-02 A/F 两波次序、物理传输和真实到达门禁

F=0、2、5、7 的 12 形 16 种分波次序各八轮，83.46 GB 输出逐位。九个同形 A24 原层钟下事后逐层选序无传输条件约 +1.16%，每物理对每方向 900 GB/s 理想收费约 −1.21%，450 GB/s 约 −3.93%。六个形状的四对 CUDA 推拉主件验证 362.31 GB，代回每波物理对拷贝后事后收益仅 +0.45% 至 +0.73%，计时窗口由隔离拷贝及实测 FFN 比值组成。

以原 A24 四步的第 2、8、14、19 层入场时差共同驱动真实 L19 EP8 或 EP4。EP4 实际发送有序路由包、设备信号并做 BF16 回归。终态逐位检查 174.75 GB。EP4 正常回传及直接 TMA 写回两臂均为 0/16 缩短，配对合计分别多 27.35 和 25.91 毫秒。原第一次变量同名导致分波试验退出，另一原第一次未给共享尺度时误传分块参数，在实际输入门禁退出。两项均保留原收据及最小改动。顺序及物理回放证据清单分别为 7a38db0229d2f47ff9e58f35ab4254ae7e7957fa06fd778dd581ce70b1028e46 和 9b1ddf12d99c0b9019a84f2cdfa970864692e92e91792c69b339916ffa2a2007。


### 2027-01-02 EP4 起跑顺序和 C2 打分暂存边界

F0257 的 16 个实际入场形状，EP8、原 EP4 对端直写、待全部 A 输入发完和待全部 F 完成本地 staging 分别用 97.58、123.62、124.02、124.34 毫秒。逐位核 233.00 GB。额外门槛均为 0/16 组快于原 EP4。D004 收件 47 件，清单 b1f25540eb28c2031bfa1897b4699b5de1594b8cd0cb6b97a4d63985b5f3c9e1。

118 个 A24 同形步的第一 C2 源 2,044 个子调用，1,081 个可按当前有效窗口缩宽，矩形元素合计减少 1.33%。八卡原 MXFP4 打分和 BF16 DeepSelect 的 16 组逐位验证，两套价值分布各 16/16，相同有序 Top‑512。两套逐形配对中位累计耗时变化 −3.62 和 +0.30 微秒，只有 4/16 在两套都更快。D004 收件 42 件，清单 2f29bc95d53133e72a46f3b1b2bba2a06b5d623bf5ac58eda7e604aa60896ed9。

### 2027-01-02 C2 两流对照的原生入口折减

338 个 A24 早层有序 Q/K 形状单测 MXFP4 MQA 与 BF16 DeepSelect 时，两套合成值均逐组提速且保持有序 Top‑512。真实 `sparse_attn_indexer` 入口保留 126,720 字节页步长、原 gather 和流回接，338 形八轮覆盖 35,290,644,480 个输出比较字节，均逐位同。188 形提速，配对中位总计缩短 6.74 毫秒。两臂的最大额外设备活动分配同为 547,371,520 字节。按 125 个成熟步精确联结 1,251 个组，单测内核比例的条件估计约 +0.70%，原生入口比例约 +0.10%。候选筛分调用在该窗只出现于第 20 和第 24 层。保留 A24。D004 收件 138 件，清单 8a42b5665c32e905f6d5b38e34b1f3631b3e0927740fb07db23e31addcb59ed6。

### 2027-01-02 混合注意力调序与 WQB 原生窄切换

同一个 A24 `forward_mqa` 比较混合预填、解码同流次序和两种辅助流。首 8 个原形和留出 32 个八卡批次使用真实 sink/RoPE 与受控缓存布局，原解码单卡请求数、行数和总历史长度保持。近邻与分散两档中，同流先发解码在留出组各累计缩短 2.002 和 1.934 毫秒，32/32 组更快。第 2–7 层 9,216 个逐层对照共 1,663,530,283,008 字节相同。仅按确切原步时钟联结的条件步率约 +0.013%。清单 662af6883b0f3db40ff0eeac9ca3aae11ea8f0897b2fe3042f6ae330d283e3a6。

真实 WQB 的 124 个原生后端形状在即时及图中逐位相同，固定图的小形多为回退。窄条件 `K=1280, N=32768`、即时且 4,096–24,576 行再次通过 96 个形状。80 个实际切换的形状均快，64 个未参加首测的形状累计省 3.749 毫秒。16 个越界和所有 CUDA Graph 均实际走原后端。沿 125 步的时钟，仅计前 19 层精确 M 的 2,608 个可联结 WQB，条件步率约 +0.263%。首次夹具以原库同名文件遮蔽安装包已归档，后续只修正夹具挂载源名称。保留 A24。清单 36c03e91b9d3e6645d300a95c82a22941b750242e961eead33e8fcc046e930b3。

### 2027-01-02 A26 三投影联算与真实八卡覆盖

WQA/WKV 和 WOB 各 124 个实际行形的双后端即时与固定图全部逐位相同。WOB 固定图在 8192–16383 行 28/28 快，在小于 4096 行 65/65 回退。用真实 WQA/WKV、RMSNorm、WQB、WOA、WOB 权重和原量化路径联算。先检验 80 个实际及阈值对照，保留原图捕获后端。再按 A24 125 步实轨涵盖 324 个可联结的 rank 与行数组合，4,536 项 565,716,447,232 字节相同。联合臂 323 形缩时，配对累计 37.493 毫秒。6576 个可联结卡层按主路径重算条件步率 +2.262%，仅 WQB +0.719%。A26 开始前确认 53 项目标 CPU 检查、21 个门禁挂载与 95 个实际资产。D004 隔离原件 112 项，清单 35e2459b782b4e95d054cb04a29b62f30c162f3614c02275320805c6f47a77ce。

A26 23 个真实门禁投影、13,316,670,464 字节逐位相同。正式仅启用已验证的投影后端切换。38,524 个成功、297 个宽限取消、0 个正式错误。原 14 项协议、八卡物理计数、90 次槽位覆盖与 HCA 连续性均通过。同源 37,435 个权重在 A26 的 TTFT 平均增加 212.113 毫秒、ACK 后至结束增加 237.222 毫秒。两次正式发送内各见一条 Triton _pack 编译告警。候选输出下降 0.950%、总吞吐下降 1.258%，保留 A24。原复算 4c04eb3e53c69b0b1b6eae868e18bb99080650cc37fca6aff3f2418a16453f2a，同源 ACK da50832ec3a1a011fa5cf69faaf271c68c8b4c25f4e025483bc51c9451eab46f。

### 2027-01-02 A26 原生后端与 WQB 调优复核

八卡原轨 SHA 清单 84932bda1895bf8505cb27e96d78feb890126feb0b07ebeda9cc8d796e7f297c。128 个全机组各具完整 40 层 FFN 时钟。CUTLASS 有 17,788 次 CPU 标记并一对一映射到实际设备内核。对照 A24 同 rank、层与 M/K/N，WQB 982 项配对中位增加 106.61 微秒，WOB 934 项增加 41.00 微秒，WQA/WKV 288 项缩短 8.66 微秒。WQB 对照中 728 项没有观察到同卡其他流的核重叠，配对中位仍增加 133.87 微秒。

未显式调优的 20 个同形原生 WQB 对照使用相同的生产 CUTLASS 内核。对应的 A24 CuTeDSL 内核在这 20 个形状均使用与首批隔离对照不同的实际符号。9,200–9,500 行的 13 个形状由热复用配对中位省 28.34 微秒，变为 384 MiB 内存流量后增加 5.94 微秒。单卡 Nsight Compute 的 12 条设备记录都是单次计数 pass，各策略下的时钟与内存字节分别保留。

显式调优 CuTeDSL 后，15 个形状全部匹配 A24 原轨的实际 CuTeDSL 符号，旧 CUTLASS 内核在近 9,338 行对照的热复用与内存压力配对中位各慢约 50.26 和 64.03 微秒。再调优 CUTLASS 后，保留 CuTeDSL 对应内核，12 个近形分别省 40.94 和 14.43 微秒，输出逐位相同。该轮真实设备隔离复算 481a03693b102a0f9d511a10dc1a393e7af53cf1b246b23638f33badbeb31c91。正式仍保留 A24。

### 2027-01-02 稀疏索引头部与紧排预填

同一实际工作区，SparseMQA 只按本次最大聚集分块申请临时区，有序 TopK 共 4,464,640 字节逐位一致，尾部保留区有效由 1/8 增至 8/8。八卡受控证据清单 d69bf1684aca644733db66a8df07a88ffaddea450a9dd0182e97a65a64b57555。

BF16 紧排的 57 形五个候选臂逐位匹配参考。A16 的 14 个分块变化形较同容量矩形累计省 4.10 毫秒，A24 的 36 形较原系数 4 累计增加 0.48 毫秒。紧排与系数 2 矩形均使用同一工作区容量，较系数 4 少 2.125 GiB。原八卡重放清单 e7d02f6e3f0af8c6fab0132bb2d763caf0da204eac92490e0d1a4c72b2f6b356。当前保留 A24。

### 2027-01-03 A27 前向内复用及真实请求见证

针对即时路径重复选择已经确认的 CuTe DSL runner，先分别核对真实权重、尺度布局、切换设备流及新前向状态。仅在调优策略稳定的同一次前向使用缓存。提交间隔的节省需与原设备事件及真实固定窗口分开核对。

多进程影子日志用单次写入落盘，以 Docker UTC、真实容器 PID、物理卡及挂载源绑定复核。进程名前缀只在存在时交叉检查。控制器的时间戳入口先执行实际新语句，确认纳秒时钟和导入后再送入运行时。各次实际失败与独立复算一起保留。 A27 完整门禁清单 0f0ea9f48febde51826054a3b8a0691091247e98ff6f4ec2f39c29d229350384。

正式 37,550 条成功，407 条宽限取消，0 条请求错误。按原请求源配对有效权重 36,602。原正式与独立证据清单 585dcc3f3db002985e099e828f0717fcb9b1a7d4d596cfdc92d40b9a53f2306e。

### 2027-01-03 固定性能比较的 FlashInfer 调优记录

种子校验通过和保存项数相同后，继续核对启动日志实际选用的命名空间及其逐卡最终内容。A24、A26、A27 各留存 16 个文件，含两个命名空间。每次正式运行八张卡的生效选择一致。A24 与 A27 共有 58 个 CuTe DSL 选择不同；按运行时原尺寸映射，独立原轨匹配到 WQA/WKV 15,309 次、WQB 780 次和 WOB 0 次。离线匹配结果按形状覆盖记录。实际运算归因需额外用相同激活、权重及真实保存的 tactic 做设备计时和逐位对照。

默认分支独立控制应各使用真实空和热缓存，分别核对原选择结果、兼容回退和同输入复用。实际请求见证另计默认 tactic 数。A28 隔离证据清单 46c862f863d7ad7d728c2d0f97e6e55d7f20078e01696a0d3d2d9d3814479dc6，完整门禁清单 0a84a7a995a00db3938a8b57268c402023949a16e0b8e474b475ebb364c71edb，正式保存配置对照清单 69033e67f82e8a0611a6157d08d49d45435307b30d930dac7b21f37fde64feb0。

诊断采样的配置另行归档。A24 单窗诊断与其正式结果的保存配置有 62 组不同，A26 两次运行有 79 组不同。A26 诊断的 12,145 次 CUTLASS WQB 投影未在该次保存配置中找到相应条目。条目缺失可定位启动覆盖缺口，实际默认内核仍需源路径或运行时选择见证。

A26 的八卡启动记录各只有一次 65,536 行的 FlashInfer 调优。该形状超过 WQB 从 4,096 到 24,576 行的 CUTLASS 切换范围。WQA/WKV 与 WOB 在启动中进入 CUTLASS，各产生 24 个相应条目。诊断中 12,145 次 CUTLASS WQB 投影全部使用同名设备内核。同 rank 和同 M 的 1,170 个实际调用复现了隔离对照中尚未调优 CUTLASS 的符号。后端切换需同时验收运行期实际形状和相应启动调优覆盖。两组证据清单 2d093d9d349a7eeeac42cc28a461aad0653ff8b93b0b8fcdd1fcab7b3b0cb40b 和 ce7853b71588ca0e6396718ef8a37fb49a1826c4f086ea0f0a3a91fbb7e46a9f。

A28 原 900 秒和 40 秒宽限内 37,199 个成功、311 个宽限取消、0 个正式请求错误。原取消额度回收超时单列。正式与物理复核清单 1e822df9ec9359300bbb01f839b94f2df2b9e81fb05ad4e1bd86d1fce414d338。A28 正式的实际调优文件清单 095413f51827660f2152d2c06240dd56f4f88c48ccc2c8c5ef2740b7e47d6934，同次门禁 23 项实际 tactic 与保存结果一致的清单 cd5f58ab29d1de78bb6662ff668e8b3ebc2b343e87919eb0ad92b8936c0d56e6。固定 C1888 保留 A24。
