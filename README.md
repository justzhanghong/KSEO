<p align="center">
  <img src="assets/bseo-logo.png" alt="BSEO LOGO" width="560" />
</p>

# BSEO：有限资源最佳部署优化工具

Budgeted Serving Efficiency Optimizer，在给定硬件、模型和负载下研究、实测并比较部署方式，选择适合场景的配置并重新完成上线验证。

> 2026-11-29当前交付：Best技术Workflow、原生故障后的独立恢复及缺失阶段补充复现已验证；原命令的交付写入失败退出码2及清理结果原样保留，补充模型与清理适配步骤均通过；外层首次审核退出码1保留，修正只读审核退出码0。最终报告全页／导航／数值已终验。冷曲线最高实测达标C36、4网格边界36～40；C21与C52业务验收均不通过。 [实测范围及限制](docs/current-business-validation.md)／[部署经验](docs/validated-deployment-lessons.md)／[选定8卡配置](docs/selected-a800-practice.md)。

## 报告模板：复制后填数据

[MD／HTML／PDF模板与填写核查步骤](templates/README.md)已随本分支提供。先复制`templates/best/report-template.*`，以MD为唯一编辑源，每完成一个case更新数据、核对分母/单位/缓存/窗口/GPU/版本及原始证据，再同步生成HTML/PDF。第0章结论、当前实测和历史来源分别填写；未测留空，模板不提供验收通过信用。

## 服务交付验收（后续Workflow通用规则）

本工具按[完整交付要求](docs/business-acceptance.md)逐项执行，覆盖02资料的配置、总体性能、分桶、并发阶梯、3小时回放、完整协议/上下文/图片边界、平台能力回归、附件和上线后观测。第0章面向AI Coding平台组，分别给出性能、能力和总体结论。后续Workflow也沿用这套原则，未知项保持证据不足。

本次Qwen原生最大256K（262144，含模板、输入和输出），不支持1M；标准测试输入**100000**、输出**768**、并发**261**稳态至少15分钟；3小时回放并发**351**。回放数据从外部MongoDB最近15个工作日选请求最多的8个小时冻结；收集或合成数据及其manifest/生成器随分支更新，准确标注数据类型，用Qwen tokenizer重新核对。1200样本与3小时回放分别验收，已有速度不重跑。300图能力按实际配置和测试结果声明。

新交付合同在assets中冻结[业务合同](examples/service-acceptance.json)，将business_contract_asset设为该资产名称，并提供business_acceptance adapter。新Day0同时提供launch_conclusion_tests adapter，在API之后先采集上线结论依赖测试。控制器在性能/稳定性之后执行完整业务审计，独立复算业务证据，记录生产结论；旧技术合同不自动变成生产验收通过。接口及逐步执行方法见完整说明。

```bash
# 仅检查合同，不启动GPU或声称实测；实际任务必须另外提供adapter和独立证据bundle
PYTHONPATH=src python3 -m kseo.serving_business --contract examples/service-acceptance.json --out "$TASK_ROOT/reports/business-contract-check.json"
```

Best优化阶段只新增实际完整输入≤100000 token的case；1200样本、3小时及更长输入留到最佳配置选定并稳定后。 完整顺序和阶段合同见[测试调度规则](docs/business-acceptance.md#测试调度顺序)。Best最终[TPGS–Interactivity曲线](docs/tpgs-final-curve.md)每并发一轮固定20分钟、逐点全层冷缓存；最大步长依据模型与资源预先冻结，例如64时先按C64、128、192粗扫，找到达标／超限区间后依次细化32／16／8／4；最小步长4，每个并发只测一轮，复用已完成的有效点。P90 TTFT≤10s、P90 TPOT≤50ms单独判定；横轴为完整耗时/实际输出token的P90之倒数。

## 安装与运行

本分支包含完整工具，可独立安装和使用，无需检出主分支或同时安装Day0分支。要求Linux、Python 3.10及以上和Git；推理运行时、GPU与平台权限由部署环境提供。基线通过标准文件包输入。

```bash
git clone --branch best_deploy --single-branch <repository_url> bseo
cd bseo
python3 -m pip install .

# TASK_ROOT为本次任务日志与结果的固定绝对路径；合同含已验收基线与候选配置
kseo best "$TASK_ROOT/contracts/best.json" --run-dir "$TASK_ROOT/runs/best"
kseo serving-status "$TASK_ROOT/runs/best"
kseo serving-audit "$TASK_ROOT/runs/best" --out "$TASK_ROOT/reports/best-audit.json"
kseo serving-report "$TASK_ROOT/runs/best"
```

安装后的`kseo best`即本工具入口，也可用`python3 -m kseo best`。外部`serving_v1`合同固定资源、基线包、候选、比较负载、选择规则及独立validator，细节见[运行合同](docs/serving-workflows.md)。

### 单机延迟优化

使用[单机延迟合同](docs/single-node-latency.md)接入 InferenceX 的 Kimi K3.1 Pro B300 (vLLM) 等单机基线。`kseo best` 在缺少有效同口径基线时先实测补齐，然后依次执行耗时分析、来源可追溯的调研、候选改动和独立正确性检查。通过后，按同一请求负载成对重算 P90 端到端耗时。

#### Kimi-K3.1-Pro 单机优化 Prompt

```text
使用 https://github.com/justzhanghong/KSEO 的 best_deploy 分支（如果本地版本更新或传输更快，也可上传本地工作树），完成 Kimi-K3.1-Pro 的八卡 B300 单机推理时延优化。用 kseo best 的 single_node_latency_v1 合同执行，目标是在保证正确性的前提下降低同一负载的 P90 端到端耗时。

- 夜间可用机器为 node3、node4，各八卡 B300。释放窗口为北京时间 22:00 至次日 07:00。确认节点请求已排空，推理和 Mooncake 资源均已释放后再开始。每次基线与候选对照固定在同一台机器上，另一台可用于独立复现。07:00 前完成清理并交还，未结束的实验保留断点和原始证据。
- 机器清单与授权见 /nfs/AE/zhanghong/workflow/deploy_agent/server_info.md。B300 交付材料见 /nfs/AE/zhanghong/workflow/deploy_agent/服务器交付.zip，从 Windows 机器使用授权 SSH 私钥登录。先核对所选单机的 GPU UUID、NVLink、显存、主机内存、磁盘及服务占用，确认有独占试验端点和缓存空间。
- 本机任务根目录为 /nfs/AE/zhanghong/workflow/deploy_agent/best_kimi_k31_b300_v1，B300 任务根目录为 /data/b300/zhanghong/deploy_agent/best_kimi_k31_b300_v1。配置、日志、临时文件、缓存、原始证据和报告写入对应任务根目录。每台 B300 的模型目录为 /data/b300/models/。
- 主模型源为 https://modelscope.cn/models/moonshotai/Kimi-K3.1-Pro。先校验并复用所选 B300 已有的主模型和草稿权重。缺失时只补所选 recipe 对应的 revision，下载期间并行核查单机资源。公开参考使用的草稿见 https://huggingface.co/Inferact/Kimi-K3.1-Pro-DSpark-preview，按实际运行固定的 revision 核验。
- 公开配置参考为 https://inferencex.semianalysis.com/infx/inference/kimi-k31-pro 的 Kimi K3.1 Pro 2.8T · vLLM (Inferact DSpark) 中的 B300 (vLLM) 单机曲线。按 https://github.com/SemiAnalysisAI/InferenceX/actions/runs/42847854838/attempts/2 核对各并发档 recipe，并记录面向本次业务负载的配置差异。冻结主模型和草稿 revision、镜像 digest、启动配置、负载及计时窗口。公开 golden acceptance 回放和真实 DSpark 接受／拒绝各保留本机基线和运行身份。
- 首轮用真实 DSpark 测六个业务基线点。单机并发取 C52 和 C70，分别对应 Day0 五机总并发 261 和 351 的整数近似。每档均为实际完整输入 100000 token（含模板）、实际输出 768 token，并覆盖 0%、80%、95% 三种缓存命中率。每个点使用独立合同和运行目录，冻结请求、并发、缓存准备与样本口径。按服务端 usage 核验实际长度和命中率，0% 档要求零缓存读，80% 和 95% 档预先冻结块粒度容差，预热单独记账。先复用经核验的同机同口径基线，缺项按冻结配置实测补齐。
- 基线完成后先做耗时分析，保存逐请求原始记录和 profile，按以下顺序定位瓶颈。
  - 请求级拆解。按输入长度、实际输出长度和缓存状态分桶，对同一批典型请求和尾部请求拆解排队、prefill、KV 恢复和 decode。用负载对照区分排队和执行，用冷缓存、GPU 热缓存、主机热缓存对照区分恢复与重算。
  - 八卡关键路径。用 Nsight Systems 和 NVTX 对齐 CPU 调度、CUDA Graph 命中与 eager 回退、GPU 空档、各 rank 的计算和通信。统计实际阻塞下一步的耗时。单列 DSpark draft、verify、接受长度与每步实际输出 token。核对 MoE 专家负载和 DCP 融合 kernel 内的 NVLink 通信。
  - 资源上界与算子归因。根据已定位的热点，选用分阶段 MFU、HBM/L2 Roofline、KV 显存账本或通信微基准。说明有效算量、实际精度、搬运字节、带宽和计时口径。用同 shape 或同消息大小的诊断对照验证原因。
- 优化前交付一份可复核的瓶颈结论，写明适用负载、原始证据、关键路径耗时占比、解释原理和能推翻判断的对照，并结合 Amdahl 定律估算端到端收益上界。证据不足时先补测。再围绕已定位的瓶颈调研论文、官方实现、recipe 和 PR，参考 PaLM 的算力与带宽分析、Sarathi-Serve 的混跑分析、DeepSeek 的逐 rank Profile、Llama 的受控参数实验等跨模型经验。记录来源、版本和适用条件。
- 按 /nfs/AE/zhanghong/workflow/How_to_be_more_ambitious.pdf 的 Speed、Altitude、Depth、Range 设定目标。Speed 要求同等工作量用时更短。Altitude 要求最终交付可复现、可部署的单机方案。Depth 用原始实测、反证和独立复核确定改善空间。Range 用跨模型和跨层方法探索硬件、调度、缓存和算子方向。根据六点基线、自重复波动、关键路径上界和可比公开结果，在实测候选前冻结有挑战的最终 P90 端到端耗时目标、相对降幅与各阶段的量化目标。
  - 阶段一完成六点基线和独立复核，量化各点主要瓶颈及可消除耗时。阶段二针对主要瓶颈做单变量对照，按预先冻结的最小实质提升和波动判据确认在相同工作量下的收益。阶段三整合已验证的改动并成对复测六点，检查最终目标和逐点退化，保留每阶段的预期、实测和差距。
- 用独立 validator 检查受改动影响的多步生成、长上下文、缓存恢复、真实 DSpark 采样和任务质量。通过后关掉 profiler，在同一机器上以同一请求负载至少做三组交错成对测速，重算 P90 端到端耗时，并记录 TTFT、TPOT、成功率和实际输出长度。
- 完成六点复测并按预先冻结的标准确认显著提升后，再验证 1K、8K、32K、64K、96K、128K、256K 等输入 shape。沿用 Day0 单机矩阵各 case 的输出、并发和缓存口径，与同机同口径基线逐项成对复验。任何 shape 出现可确认的延迟、吞吐、成功率或正确性退化，候选不得通过最终验收。结果不确定时补测，确认退化后修正或保留基线。
- 使用仓库的 Best 报告模板，每完成一个 case 就更新 Markdown、HTML、PDF。交付基线复现记录、瓶颈分析、调研来源、候选配置与改动、正确性证据、逐组测速原件和可复现命令。结束后清理试验资源并核验 GPU 已释放。
```

## 搜索与最终验证

输入为相同模型／量化／tokenizer身份、已验收基线、实际可用硬件、负载、候选方案与可复现启动配置。优先根据实际瓶颈和预期收益调度，研究并复用成熟方案；不设总时间、GPU小时或候选数的隐式上限。

候选包括路由编排、单机或多机PD分离、专家并行、LMCache＋Mooncake共享KV池、通信、调度、batch与kernel配置。 混合KV模型按[官方共享池／PD资格步骤](docs/hybrid-kv-official-paths.md)区分原生connector、外部LMCache、ABI、完整组恢复及冷清理；资料和导入不算模型通过。优先官方vLLM／Triton和原生connector，尽量不改Attention/MoE核心算子；兼容性、API或局部数值不通过不能进入正式收益比较。优化期局部正确性请求也须完整输入≤100000，入口在部署前校验oracle合同及全部实际token ID；更长正确性样本留最终配置稳定后。

每轮保留原始请求、运行时身份和资源窗口，在实际完整输入≤100000的代表负载（如64K／96K）及不同前缀场景至少三组成对测量。多机／多实例对比使用同一指定网关；共享池开关保持相同GPU和物理缓存预算。不同资源规模分开解释，不能把扩卡当纯软件加速。TTFT／TPOT参考线不决定筛选、排名或停止。

每个场景保留Pareto选择；需要一套最终配置时使用事先冻结的单场景规则，例如96K、前缀0%、并发8下各轮P90 TTFT的算术均值最小。数据后复盘仍有高收益方向时继续新冻结实验，已有raw不重绑。没有确定加速时如实保留基线，不声称全局最优。

扩展实验的候选保留各自冻结合同、负载和raw身份。扩展方案进入最终选择时，按[扩展实验到最终部署](docs/extension-selection.md)接续。优化归档完成归属清理后，可通过[独立交接合同](docs/final-handoff.md)进入新的full部署：原始raw重新审核，所选官方参数保持一致，不重跑已经有效的三组比较，不修改旧运行状态。

选中配置重新部署并完成完整API、性能验证、新一轮1200互异样本、独立raw复算与新部署复现，输出最佳实践及测试报告。默认执行全部合法矩阵；用户已接受历史完整速度时，须冻结[显式速度保留合同](docs/measured-performance-policy.md#显式最终速度合同)，独立重算旧raw并另测64K／128K×三种前缀等当前代表case。两类结果保持各自版本和GPU数，不重复全矩阵，不转移上线通过状态。 独立复现先做API验收，再清空本次复现部署的全部KV并独立监控测速，保留新cache epoch；API请求不作为性能预热。`pause.request`支持trial／case边界暂停；`kseo serving-resume <run_dir>`恢复，`kseo serving-cleanup <run_dir>`按归属清理。

真实配额与取消按[逐引擎队列和全部GPU的验收步骤](docs/messages-quota.md)执行；模型服务和统一入口各保留一个实际队列、独立审核与逐项报告。

## Workflow关键步骤

**2026-12-01业务负载更新：标准／稳态入口总并发261，三小时回放入口总并发351。** 后续冻结合同及测试采用新负载；历史21／52结果保留原身份，不能替代261／351验收。Day0有限单轮／固定缓存case为3×并发，即783／1053样本；持续稳态、回放和1200样本仍按各自合同。

| 步骤 | 执行动作 | 可核对产物 |
| --- | --- | --- |
| 1. 接收基线并冻结条件 | 校验已验收基线包、模型身份、资源预算、负载、选择规则与网关 | 基线摘要、外部任务合同和比较条件 |
| 2. 诊断与方案调研 | 分析≤100000输入下的瓶颈，获取并核对成熟方案，按潜在收益排序 | Profile、来源／版本、假设与适用条件 |
| 3. 准备及筛选候选 | 实测路由、PD、EP、KV池、通信或kernel配置的兼容性，先过API和局部数值 | 候选配置、API／oracle原始证据、清理结果 |
| 4. 成对重复测量 | 同负载、同网关、明确GPU／缓存预算下至少三组；每个新实测点清空KV后再启动监控和采集 | 每轮延迟、吞吐、命中、资源窗口与波动 |
| 5. 数据后复盘与选择 | 独立重算并评估未解高价值方向；需要时新建冻结候选批次 | 复盘结论、Pareto集合、单场景选择依据 |
| 6. 最终重新部署 | 以选中配置新部署，重新验收API和Claude Code五类真实任务 | 选中配置身份、客户端／HTTP／工具／缓存／SSE证据 |
| 7. 最终验证 | 配置稳定后逐点清空全部自有KV；完成20分钟冷曲线、性能覆盖、1200样本、3小时、独立审计与新部署复现；显式保留旧矩阵时另做当前代表复验 | 新部署原件与历史来源分列，逐点冷启动、最终结果；探索短case不能代替上线验收 |
| 8. 最佳实践与交付 | 逐case更新报告，汇总选择理由、同资源对照、限制与复现；push并清理 | 最佳实践、测试报告、远端commit、资源释放证明 |

```mermaid
graph TD
  A["接收已验收基线与冻结条件"] --> B["瓶颈诊断与方案调研"]
  B --> C["候选兼容性、API和局部数值检查"]
  C --> D["至少三组成对实测"]
  D --> E{"数据后复盘"}
  E -->|仍有高价值方向| B
  E -->|证据充分| F["选择配置并重新部署"]
  F --> G{"API与Claude Code五类验收"}
  G -->|通过| H["配置稳定后的全量验收与冷曲线"]
  H --> I["独立审计与新部署复现"]
  I --> J["最佳实践、测试报告、push与清理"]
  G -->|失败| X["保留失败证据并清理"]
  C -->|失败| X
  X --> B
```

每个case完成即更新报告。参考线不控制循环结束；没有已验证收益时可保留基线，但仍完成最终验证。以上是完整验收流程；统一API adapter已提供，最终通过以各合同的当前实测记录为准。

最终full部署可按[逐case报告发布](docs/final-case-reports.md)接入外部冻结adapter：点前后核验实际进程和全GPU窗口，原HTTP／冷缓存独立复算后，由报告端再次审核并确认MD／HTML／PDF与发布索引，再进入下一点。报告可单独恢复，不重跑已有模型请求；CPU检查和实际部署验证分别记录。

协议转换只在vLLM模型服务入口执行，任务分发网关使用原文件逐字节副本；架构与配置见[模型服务层协议](docs/messages-model-service.md)。

**TPGS曲线逐点清KV：**首点及每个并发档位均需重启或以独立核验的等价方法，清空全部实例GPU KVCache及启用的LMCache／Mooncake池。点内自然复用照实记录，不能沿用上一并发的缓存。BSEO最终性能入口要求显式`cache_start` adapter；新的实测候选搜索要求`point_cache_isolation=true`，每点独立清KV、监控并核对请求时序；[配置、范围与拒绝规则](docs/tpgs-cold-start.md)。既有速度保留原缓存协议，不冒称新曲线点。 后端重启时，在计时外暂停并恢复本测试部署自有网关的同一进程，避免重入探针预置KV；网关源码和配置保持冻结。

冷启动入口及独立复现的既有资格分别见[冷点验证](docs/cold-point-qualification.md)与[实际入口范围](docs/cold-entry-qualification.md)。这些历史记录不自动转移为当前部署的API、稳定性或最终曲线通过。

## 服务与客户端验收

模型服务保留调用方原始输出/思考预算，完整输入加原预算越过原生上下文时明确拒绝，不能缩短预算后冒充成功。新API门禁、错误体证据及历史结果范围见[输出预算与上下文边界](docs/output-budget.md)；新门禁仍须在真实部署验收。

API输入范围按[阶段规则](docs/api-input-scope.md)冻结：Best优化的生成请求完整输入也≤100000，原生上下文边界留最终稳定配置补测；Day0与Best最终验收强制full范围。优化范围通过不得写成完整上线通过。

两个metrics入口`/metrics`、`/v1/metrics`及`/v1/messages`均需独立验收；检查流式／非流式、工具往返、缓存usage、TTFT／ITL／TPOT、取消、限流和错误传播。缓存计数取实际后端响应，未知值不能补0。

**Claude Code真实客户端是新增必验项。** 复制已授权本机用户的Claude Code可执行文件并核对版本和SHA256，以该用户运行副本，连接本次被测服务，分别实际验证：

| 场景 | 必须观察的结果 |
| --- | --- |
| 纯文本 | 简单任务的实际最终答案正确 |
| 图文 | 请求确实包含图像，模型根据图像给出正确答案；不能删除图像退回纯文本 |
| 工具调用 | 客户端真实执行受控工具，tool_use／tool_result关联正确，最终答案反映工具返回值 |
| 缓存复用 | 冷／热和不同前缀对照，usage与metrics证明实际缓存读取，答案正确 |
| 流式请求 | 真实增量事件可消费、首token与结束事件正确，完整答案无缺失、重复或截断 |

保存客户端argv、版本／摘要、请求、响应、SSE事件、工具轨迹、缓存与计时证据，并独立核对。仅HTTP 200、手写curl或模拟客户端不能替代这五项。客户端副本使用任务内隔离配置，原用户配置和凭据保持不变；所有模型请求指向被测服务。规范见[Claude Code验收要求](claude_code_acceptance_requirements.json)。

故意取消压力请求后，workflow先只读观察原网关，确认全部已登记后端健康、冷却结束且请求归零，再进入下一项API语义测试。每次观测与超时失败均保留；不会重试已失败case来覆盖结果。详见[API阶段隔离](docs/api-recovery.md)。

完整业务协议按[18项交付清单](docs/protocol-delivery-map.md)逐条核对，故障与恢复部署分别保留身份。

核心HTTP与真实客户端结果分别记账，并通过统一API adapter串联；集成方式见[API与客户端workflow](docs/api-clients-workflow.md)。 PD部署另按[阶段指标计数](docs/api-clients-workflow.md#pd部署的指标计数)核对Prefill与Decode，避免重复累计客户端请求和输出。模型服务层的图像／thinking与准入透传保留原实现，结果按实际部署和独立raw审计确认。

可选的[Messages速度测试](docs/messages-performance.md)使用同后端usage与原始SSE独立审计；默认completions结果继续有效，新协议需单独冻结并真实验证。

多实例局部oracle可用[冻结样本对到实例的adapter](docs/per-instance-oracle.md)，保留原校准样本、冷warm及分布门禁，避免跨实例路由混入同实例缓存检查。正式API与速度仍走原样网关，计时前按原流程重新部署。

大规模文件预检默认持续观测同一命令，观测窗口到期只记事件，不重复校验或判为成功；显式等待上限仍生效。旧控制器已超时时，保留失败并核对原命令终态，完整证据可在符合要求的新合同中复用。接入方式见[预检观测恢复](docs/preflight-recovery.md)。

## 报告与证据

完整报告使用本分支自带的持续生成工具。由Agent按[报告合同与步骤](docs/continuous-reports.md)填写模板，在测试开始时启动，逐case及真实客户端任务更新：

```bash
python3 tools/serving_reports.py --config "$TASK_ROOT/contracts/report.json" --watch
```

模板为 `examples/report-best.json`；`kseo serving-report`提供简要运行摘要。完整报告工具只读既有实测，不重复已测速度或稳定性。

以外部提供的`TASK_ROOT`保存日志、配置、原始数据和状态。`report_by_zh/`内分别维护Day0、Best同名Markdown／HTML／PDF，每完成一个case更新一次；一级仅保留`.md`、`.html`、`.pdf`，CSV、JSON、图表、截图、日志、渲染缓存和临时文件统一放入唯一`_process/`子目录。缺失或未要求的结果留空。

报告首先提供面向AI Coding平台组的[第0章“上线结论”](docs/launch-conclusion.md)，分别给出性能、能力和总体判断、逐项门槛证据、配置限流、风险及复核；技术流程通过不自动代表生产上线通过。后续章节包含测试说明、核心结论、精度测试、推理性能测试、稳定性测试、瓶颈分析和业务部署落地建议。HTML有桌面／移动章节导航；PDF有可点击目录、页码和分层书签。短诊断、历史轮与当前正式结果分别标识，局部数值检查不等于完整精度。

## 开发与同步

Python控制器只依赖标准库；模型运行环境、平台与网关依赖单独提供。提交前执行完整CPU检查和README入口检查，CPU结果不代表模型实测：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m kseo --help
PYTHONPATH=src python3 -m kseo best --help
PYTHONPATH=src python3 -m kseo serving-status --help
```

每次workflow代码、配置或流程说明更新后普通提交并同步本分支，禁止force。开发提交说明未完成项；真实全部验收后另行登记已验收经验及交付报告。凭据、内部地址、原始运维日志、权重不提交。详见[同步与目录约定](docs/workflow-sync-policy.md)。

## 详细步骤与数据

| 工作项 | 执行说明 | 独立核对 |
| --- | --- | --- |
| 交付合同与上线结论 | [执行步骤](docs/business-acceptance.md) | [验收口径](docs/launch-conclusion.md) |
| 模型服务与真实客户端 | [执行步骤](docs/api-clients-workflow.md) | [验收口径](docs/protocol-delivery-map.md) |
| 标准负载、阶梯与回放 | [执行步骤](docs/standard-load-audit.md) | [验收口径](docs/finite-concurrency-ladder.md) |
| 完整回放数据与独立核验 | [执行步骤](docs/replay-data-integrity.md) | [验收口径](docs/replay-report-confirmation.md) |
| 冷缓存曲线与连续扫描 | [执行步骤](docs/agentx-curve-execution.md) | [验收口径](docs/agentx-continuous-scan.md) |
| 边界、错误与恢复 | [执行步骤](docs/messages-native-boundary.md) | [验收口径](docs/native-failure-recovery.md) |
| 逐case报告与已有结果 | [执行步骤](docs/continuous-reports.md) | [验收口径](docs/measured-performance-policy.md) |
| 资源归属和清理 | [执行步骤](docs/allocation-lifecycle.md) | [验收口径](docs/preflight-recovery.md) |

完整46848条合成回放payload、独立官方tokenizer证书和清单见[回放数据](data/business-replay-target-complete-v1/README.md)；最终曲线的完整Agent DAG与原预算见[DAG数据](data/final-curve-agent-dag-v1/README.md)。源画像、合成数据、CPU数据核验、实机执行和业务验收分别记账。

饱和点测试前按模型预设最大步长，例如64先粗扫，定位区间后按32／16／8／4细化，最小步长4。每个并发只执行一轮固定1200秒冷缓存测试，不重复有效点；点内自然缓存复用如实报告。横轴为1/Q90（完整E2E秒／实际输出token），不能用P90 TPOT的倒数替代。

报告或控制中断时按[证据保留与报告恢复](docs/evidence-report-recovery.md)处理，已有有效速度与API结果保留原身份，仅补未完成工作。

流程图保留GitLab Mermaid 8.9.2已验证语法，也可[查看静态流程图](docs/diagrams/best-workflow.svg)；[兼容性记录](docs/mermaid-8.9.2-validation.json)。

固定输入长度、不同缓存命中率与并发的速度三表，逐列遵守`docs/report-speed-columns.json`，包括原文“每GPU总吞吐（tok/s）”；不能自行改列名、顺序或单位。HTML使用左侧固定章节目录，窄屏可展开；PDF使用左侧原生分层书签目录，导出时设置`PageMode=UseOutlines`请求默认展开，并保留页内可点击目录和真实页码。阅读器自身的显示偏好可能覆盖默认面板设置。
