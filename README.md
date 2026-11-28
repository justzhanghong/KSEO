<p align="center">
  <img src="assets/bseo-logo.png" alt="BSEO LOGO" width="560" />
</p>

# BSEO：有限资源最佳部署优化工具

Budgeted Serving Efficiency Optimizer，在给定硬件、模型和负载下研究、实测并比较部署方式，选择适合场景的配置并重新完成上线验证。

> 2026-11-28当前验证：选定8卡配置已完成full核心API11、真实Claude五类和新一轮1200/1200样本；C21标准负载与C52三小时回放业务验收均不通过。最终冷缓存曲线正在执行，其余最终边界、故障恢复、复现与清理仍待完成。[查看实际计数、源码身份及限制](docs/current-business-validation.md)。

## 服务交付验收（后续Workflow通用规则）

本工具按[完整交付要求](docs/business-acceptance.md)逐项执行，覆盖02资料的配置、总体性能、分桶、并发阶梯、3小时回放、完整协议/上下文/图片边界、平台能力回归、附件和上线后观测。第0章面向AI Coding平台组，分别给出性能、能力和总体结论。后续Workflow也沿用这套原则，未知项保持证据不足。

本次Qwen原生最大256K（262144，含模板、输入和输出），不支持1M；标准测试输入**100000**、输出**768**、并发**21**稳态至少15分钟；3小时回放并发**52**。回放数据从外部MongoDB最近15个工作日选请求最多的8个小时冻结；收集或合成数据及其manifest/生成器随分支更新，准确标注数据类型，用Qwen tokenizer重新核对。1200样本与3小时回放分别验收，已有速度不重跑。300图能力按实际配置和测试结果声明。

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

## 搜索与最终验证

输入为相同模型／量化／tokenizer身份、已验收基线、实际可用硬件、负载、候选方案与可复现启动配置。优先根据实际瓶颈和预期收益调度，研究并复用成熟方案；不设总时间、GPU小时或候选数的隐式上限。

候选包括路由编排、单机或多机PD分离、专家并行、LMCache＋Mooncake共享KV池、通信、调度、batch与kernel配置。 混合KV模型按[官方共享池／PD资格步骤](docs/hybrid-kv-official-paths.md)区分原生connector、外部LMCache、ABI、完整组恢复及冷清理；资料和导入不算模型通过。优先官方vLLM／Triton和原生connector，尽量不改Attention/MoE核心算子；兼容性、API或局部数值不通过不能进入正式收益比较。优化期局部正确性请求也须完整输入≤100000，入口在部署前校验oracle合同及全部实际token ID；更长正确性样本留最终配置稳定后。

每轮保留原始请求、运行时身份和资源窗口，在实际完整输入≤100000的代表负载（如64K／96K）及不同前缀场景至少三组成对测量。多机／多实例对比使用同一指定网关；共享池开关保持相同GPU和物理缓存预算。不同资源规模分开解释，不能把扩卡当纯软件加速。TTFT／TPOT参考线不决定筛选、排名或停止。

每个场景保留Pareto选择；需要一套最终配置时使用事先冻结的单场景规则，例如96K、前缀0%、并发8下各轮P90 TTFT的算术均值最小。数据后复盘仍有高收益方向时继续新冻结实验，已有raw不重绑。没有确定加速时如实保留基线，不声称全局最优。

扩展实验的候选保留各自冻结合同、负载和raw身份。扩展方案进入最终选择时，按[扩展实验到最终部署](docs/extension-selection.md)接续。优化归档完成归属清理后，可通过[独立交接合同](docs/final-handoff.md)进入新的full部署：原始raw重新审核，所选官方参数保持一致，不重跑已经有效的三组比较，不修改旧运行状态。

选中配置重新部署并完成完整API、性能验证、新一轮1200互异样本、独立raw复算与新部署复现，输出最佳实践及测试报告。默认执行全部合法矩阵；用户已接受历史完整速度时，须冻结[显式速度保留合同](docs/measured-performance-policy.md#显式最终速度合同)，独立重算旧raw并另测64K／128K×三种前缀等当前代表case。两类结果保持各自版本和GPU数，不重复全矩阵，不转移上线通过状态。 独立复现先做API验收，再清空本次复现部署的全部KV并独立监控测速，保留新cache epoch；API请求不作为性能预热。`pause.request`支持trial／case边界暂停；`kseo serving-resume <run_dir>`恢复，`kseo serving-cleanup <run_dir>`按归属清理。

## Workflow关键步骤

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

代表性实机资格已通过：4×A800、非PD双TP2与共享KV池，8K的C1/C2两点30条请求，以及64K／128K各C1/C2四点60条请求。相同长度两并发有意复用输入；每点首请求缓存读取为0，所有KV层重启、原生计时前零计数和最终清理均已独立复核。[验证范围与结果](docs/cold-point-qualification.md)。选定稳定配置后的最终20分钟冷曲线和Best全量验收仍需单独完成。上述历史资格保留原执行版本；新增候选搜索入口已另行完成64K／128K四个冷点60请求、API11和原60响应oracle的独立验收及清理，新独立复现入口已完成API11后清空全部KV再测1K十请求的独立验收及清理。[两个实际入口的验证范围](docs/cold-entry-qualification.md)。这些是入口资格，完整候选排名、最终矩阵、1200及真实Claude五类仍需按最终配置验收。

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

本轮[已有速度结果使用规则](docs/measured-performance-policy.md)：126个合法case、19,980条已测请求继续有效；新增API要求不触发全量重跑，最终服务按需做代表性复验。结果保留原实际版本，API与Claude验收分别完成。

流程图按GitLab使用的Mermaid 8.9.2实测兼容；[查看静态流程图](docs/diagrams/best-workflow.svg)或[兼容性记录](docs/mermaid-8.9.2-validation.json)。

统一API adapter可在服务运行期间自动完成核心HTTP、真实Claude五类、补充语义/schema并绑定当前部署；[配置与调用](docs/api-clients-workflow.md)。

已收集并随本分支交付[46,848条回放源画像](data/business-replay-v1/README.md)及15工作日/8高峰小时排名、manifest；Qwen完整payload已独立核验；Day0真实C52回放已有不通过记录，Best最终回放按本次选定部署另行验收，不能转移身份。

回放源画像已补充输出预算与思考模式，见[数据说明](data/business-replay-v3/README.md)；尚不表示目标数据生成或三小时GPU回放完成。

回放数据生成、可重建索引与独立全量tokenizer审计见[数据流程](docs/replay-data-integrity.md)。已附6个完整会话/9条目标payload的独立CPU审计和最终曲线指定trace的全量源画像；完整46848条及3小时实机回放尚未验收。

三小时回放按[逐小时验收口径](docs/business-acceptance.md#回放逐小时成功率和上下文拒绝)核对最差小时及冻结成功率分母；上下文豁免必须有真实typed错误体和完整预算超限证明，普通400不豁免。

源画像[回放采集入口](docs/replay-load.md)已接入完整数据证明、父部署/API绑定、到达及会话调度和SSE原始材料；真实模式固定52/10800。执行完成与覆盖/业务通过分别记账；Day0完整三小时执行与独立whole-run收据已形成，不通过结果保持；Best最终回放按实际部署另验。

完整46848条目标合成payload（238分片）已随分支交付：[数据及当前独立审计状态](data/business-replay-target-complete-v1/README.md)。原始manifest未改为独立通过；新整轮验收器会另核对全计划、raw SSE、逐小时成功率、原生计数、进程与排空证据，不能把CPU／短时采集当三小时稳定性。

完整46848条官方tokenizer独立核验已通过，外部[全量证书](data/business-replay-target-complete-v1/independent-audit-v1/dataset_audit.json)与逐请求证明已随分支交付；原manifest保留生成时pending，不将CPU数据核验写成三小时服务通过。

用于Best最终曲线的[393条完整匿名源trace](data/final-curve-source-frozen-v1/README.md)已随工具交付：98827条请求、独立原字节／元数据核验及CPU恢复示例。目标Qwen映射和正式曲线仍待最终配置完成，不把源数据核验当模型实测。 [Qwen普通token池](data/final-curve-target-token-pool-v1/README.md)已完成官方分词器逐ID CPU核对；它只供后续映射使用，不是已完成的目标trace或曲线负载。

模型启动与清理须核验整个自有进程组，并另查全部GPU是否释放，详见[分配与通信临时目录](docs/allocation-lifecycle.md)。父进程退出0不能单独作为清理成功依据。

API错误验收须覆盖模型服务和统一入口的后端400／429／500、分词器失败、流内error及资源释放；CPU故障检查与真实部署结果分别记账，见[模型服务协议](docs/messages-model-service.md#错误路径与状态码)。

最终配置还须执行[原生故障、Messages限流与恢复步骤](docs/native-failure-recovery.md)。其中实测摘要来自Day0 TP4服务，只能作为同代码的已测经验，不能移作本分支Best最终部署、稳定性或冷曲线通过证明。

最终曲线已有[完整Agent DAG与明确范围的数据资产](data/final-curve-agent-dag-v1/README.md)，保留全部393条源trace，正式选择215条完整合法流程／14436请求；[Qwen ID配方](data/final-curve-target-recipe-v1/README.md)保留原预算。[执行步骤与采集入口](docs/agentx-curve-execution.md)覆盖逐点全层冷缓存、固定1200秒、自然排空及独立审计顺序；DAG／调度／HTTP组件已做CPU验证，点Validator入口已提供，连续扫描与Platform物理回调已有实现及CPU资格，完整实机20分钟链路仍待验证，不作为已测曲线或生产容量证明。

官方TP8／MTP三组优化已完成18点／1440请求，[实测复盘](docs/official-tp8-three-group-review.md)保留吞吐与TTFT取舍；双TP4布局及原生DP／EP扩展分别按实际版本留证，旧TP8速度继续有效，不重新测一遍。最终稳定性和20分钟冷缓存曲线另行验收。

[正式点独立审计步骤](docs/agentx-point-auditor.md)补充了点前代码／门槛冻结、原HTTP/SSE与源预算重算、同组进程和全GPU窗口核对。采集器不能自行给measurement_verified，完整实机20分钟及连续曲线尚待完成。

[连续粗到细扫描](docs/agentx-continuous-scan.md)已提供 `serving_agentx_scan` 和 `serving_agentx_platform`：每点冷启动、1200秒采集、独立审计、报告确认后再进入下一并发；报告可单独恢复，禁止重复已核验有效点。点策略使用v2，将所属后端的HTTP Date观测、探针RPC时间与GPU窗口独立绑定，避免节点时差或NFS延迟造成假缺口。完整实机曲线仍待最终配置验证。

API与真实Claude缓存复用按[实际缓存引擎拓扑](docs/cache-engine-functional-validation.md)预先冻结固定功能请求序列；最终暖请求仍须真实命中。功能填充结束后，性能点重新清空全部KV；不作为性能预热。

原生DP2×TP4／EP8已完成[实机局部数值与核心API资格](docs/native-dp-compatibility.md)，来源为BSEO；该记录不含新速度、真实Claude多引擎或最终稳定性／曲线通过。最终饱和扫描按模型预冻结大步长粗扫，再细化32／16／8／4，每并发只测一轮冷缓存1200秒。

性能点结束后追加的辅助访问日志按[原SHA精确前缀规则](docs/final-case-reports.md#后续请求追加辅助访问日志)复核，保留全部原统计与物理证明，避免因后续稳定性请求追加日志而要求重测有效速度。

最终粗到细扫描可在测试前冻结[正常准入过载的独立识别](docs/agentx-admission-overload.md)：符合原HTTP严格规则的容量429仍是不达标点，保留全部错误分母；其余错误立即停测。每并发一轮冷缓存1200秒、最小步长4的规则不变。

标准C21持续负载增加了[原HTTP/SSE与进程窗口独立审计](docs/standard-load-audit.md)：保留实际HTTP调用截止时刻，明确有限pool的复用策略，独立区分执行完成、业务SLO和完整资源证明。指定用户的Claude采集／审计入口从自身冻结包加载KSEO，避免用户切换清除PYTHONPATH后导入失败；仍须实际完成五类任务。

标准C21 case可接入[独立复算与三格式发布确认](docs/standard-report-confirmation.md)：原件再次核验、原列与可见数值校对后才继续，报告恢复保留原模型测试结果。

报告或控制流程中断后，可按[有效代表case续接](docs/retained-final-cases.md)保留已完成的同配置点并独立重读全部原件，只补未完成case；原版本和GPU分母保留，不合并不同部署的容量。

三小时回放采用[独立原件复算与报告确认](docs/replay-report-confirmation.md)：执行结束后另行核对整轮数据、原生计数和资源，真实 Markdown／HTML／PDF 列值一致后再确认，不把未发送请求当成已回放。

最终曲线逐点报告还提供[SVG绘图入口](docs/tpgs-final-curve.md)：从独立报告consumer核验后的数据生成HTML／PDF插图，按并发顺序连线，保留SLO超限／限流和技术错误，不将缺失坐标填0。绘图检查不替代原件审计，也不授予模型或生产验收通过。

当前交付另做[原生Messages上下文边界验收](docs/messages-native-boundary.md)：恰满原生长度、原输出预算超限、输入超限逐项保存原SSE／错误体和物理证明，独立审计后逐case更新报告；不能用Completions边界替代，也不能缩短预算。同代码采集与只读Validator已有[Day0的4×A800 TP4三项实测资格](docs/validation/day0-native-messages-boundary-v1.json)；本分支Best最终部署仍须独立验收，不能移用该模型／物理通过。

[当前图片配置边界步骤](docs/messages-configured-images.md)要求支持张数正常生成、上限加一张明确拒绝，并核对官方tokenizer错误、原SSE、全部GPU和请求释放；[数据配方](data/configured-image-boundary-v1/README.md)随工具交付。Day0已有当前4×A800配置的四图／五图实测；Best最终部署仍须独立验收，不移用物理通过。

[标准长度有限并发阶梯](docs/finite-concurrency-ladder.md)提供独立采集／审计入口和原数据切片配方，复用有效C21并逐档报告。当前Day0仅实测C1／10条与C4／40条；Best最终部署另验，有限点不替代20分钟冷缓存饱和扫描。

逐点采集先独立核验worker实际输出及进程归属，再写入非空回执指针。控制或报告失败时，已完成有效点按原部署身份保留，经独立复核后继续未测点，不重复有效并发。

远程worker成功后若共享文件系统暂未显示输出，控制器只在180秒内等待该原文件可读，再独立核验进程；不重新提交worker命令或模型请求，超时仍停止。
