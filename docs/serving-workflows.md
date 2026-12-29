# DSEO／BSEO 上线工作流

新增入口使用显式 `serving_v1` 合同，运行模式为 `measured`。DSEO先按官方recipe跑通后端部署，再交付并验收可挂接多个Instance的整个Gateway服务，业务范围不限于单机或单实例；BSEO接收已独立验收的DSEO基线，研究、实测并比较部署候选。原有 `kseo run` 的精度门禁保持不变；本profile记录 `accuracy_status=not_evaluated`。

```bash
kseo day0 "$TASK_ROOT/contracts/day0.json" --run-dir "$TASK_ROOT/runs/day0"
kseo serving-status "$TASK_ROOT/runs/day0"
kseo serving-resume "$TASK_ROOT/runs/day0"
kseo serving-audit "$TASK_ROOT/runs/day0" --out "$TASK_ROOT/reports/day0-audit.json"
kseo serving-report "$TASK_ROOT/runs/day0"
kseo serving-cleanup "$TASK_ROOT/runs/day0"
kseo best "$TASK_ROOT/contracts/best.json" --run-dir "$TASK_ROOT/runs/best"
```

合同中的模型、源码、镜像、数据、validator和配置必须有可核查的身份。凭据仅引用外部token文件或环境变量；平台地址、账号、资源ID、端口及日志位置从外部配置读取。AIHub适配器动态发现全部可访问集群，并在创建任务或镜像之前验证Web要求的必填项。未知创建结果保留ledger，不自动重发POST。

Kimi/B300 任务先选一台 B300 下载并冻结主模型与 DSpark 草稿，再把同一份权重与校验清单分发到目标节点。各机配置使用各机实际的模型路径和任务根目录。部署和验证步骤见 [B300 示例](../examples/single-node-kv/README.md#下载与分发模型)。

新Day0合同额外冻结`finite_samples_per_concurrency=3`：有限单轮/固定缓存每case为3×并发，业务并发为Gateway入口总数。控制器在资源锁/部署前核对manifest，模型预处理示例默认生成3倍；[完整样本规则](day0-sample-count.md)解释多轮回放、持续时长和1200样本的范围。旧合同/旧结果仍按原10倍规则只读审计，不能借此新开旧口径Day0运行。Best矩阵未更改。

`kseo.serving_platform`提供已明确归属的AIHub分配的preflight、部署、暂停后的健康与身份核验、重新部署复现以及清理。计算服务通过 `kseo.serving_allocation` 的argv队列启动，日志保留于任务目录。清理只处理当前运行登记的服务；保留平台分配必须显式配置并说明后续交接原因。

`kseo.serving_api`提供双metrics、Messages兼容和全局请求／token admission。缓存计数来自后端实际usage。已知零值和未知值区分处理，缓存语义需显式选择profile。完整上下文计数和原始输出预算校验先于reservation；越界明确拒绝，合法预算不裁剪。取消与断连关闭上游后释放额度。详见[预算门禁](output-budget.md)。

`kseo.serving_acceptance`记录真实HTTP响应，验收缓存冷／热／控制、流式和非流式Messages、metrics增量、Running／Waiting、上下文、两类额度、取消和错误传播。独立审计从原始响应重算，不能用developer提供的PASS字段替代。

性能使用closed-loop流式测量，持续落盘逐请求原始记录。TTFT包含首个有效reasoning／content／tool输出；TPOT按实际输出token数归一化首尾输出时间；chunk间隔不作为ITL。Mean和线性插值P90均保留。可选TTFT／TPOT参考线不参与硬门禁或Pareto选择，没有阈值也可比较候选。总时间、GPU小时和候选数量均无隐式上限；独立步骤与网络请求仍有用于识别故障的超时。

## 独立用例并行调度

执行 Agent 在部署和用例清单冻结后维护一份就绪队列。单机输入长度、目标缓存命中率与并发的每个组合都是独立用例。API、图片与其他测试有独立资源和证据时也可同时执行。

1. 为每个用例登记作用范围、目标入口、配置、冻结负载、前置依赖、资源及预计缓存起点。带顺序依赖的并发阶梯、逐轮图片降档和逐点精细扫描，在前一用例得到结果后放出下一档。已有效的用例直接引用原证据。
2. 只将通过相关前置检查的实例纳入队列。按机器、物理 GPU UUID、服务进程、实际入口和可写 KV 池核对归属。优先使用不同机器上的同配置实例。同机并行还须确认独占GPU、隔离CPU与内存预算、KV池、端口、日志、监控及压测客户端容量，且共享磁盘或网络不会使计时相互干扰。证明不足时，将共享同一资源的用例串行。
3. 优先给第0章就绪用例预留全部所需容量，其余独立空闲实例及时领取可跑且不会延迟第0章的用例。同一 Gateway 的整体速度、稳态、回放或稳定性轮，在预热、计时和排空期间预留整个被测拓扑。其他实例如属独立入口且资源不交叉，可以同时测试。单一整体服务的并发保持在一个测量窗口内。
4. 每个实例一次领取一个用例。开测前核对空闲、部署身份及缓存起点，按该点要求清理或隔离历史KV，需要的预热单独留证并排除在正式窗口外。Day0有限单轮或固定缓存测速每个case按其自身并发准备3倍样本，分别记录目标命中与后端usage。接上不同输入长度、命中档或并发时，重新核对这些条件。
5. 用例完成后先收齐原始记录并确认请求已排空。实例一旦重新就绪便领取下一个兼容用例。失败或暂停时保留原attempt，只暂停其影响的实例与依赖用例。其他独立实例可继续执行。记录仍待执行的用例及当前阻塞资源。
6. 每个用例独立核对窗口、GPU、部署、输入／输出、缓存usage、时延及吞吐，由同一个报告进程逐case更新MD／HTML／PDF。单机点按实际入口与实例版本展示至固定列速度表。第0章整体容量以Gateway统一入口的端到端窗口为准。

执行 Agent 在外部平台适配层按实例启动各自的采集及审计。可复用[单case采集](../src/kseo/serving_measure.py)与[独立原件重算](../src/kseo/serving_evaluator.py)，报告以具名诊断登记实例结果。每个实例使用自己的case目录、资源锁及缓存证据。整体服务的主控制器继续使用单一冻结入口处理正式业务轮。

在运行目录创建 `pause.request` 后，控制器在case边界暂停。移除文件后用 `serving-resume` 恢复；必须确认原部署仍在运行且身份一致。中断attempt和失败轮保留，失败轮不能通过重试覆盖变为PASS；修复后建立新正式运行。需要释放占用时使用 `serving-cleanup`。

模型环境中的数据adapter位于 `examples/adapters/`，它们可使用该模型的实际tokenizer。核心控制器仅使用Python标准库。显式token prompt采用实际chat template包裹正文，并保留默认thinking前缀；不重新解释历史模型的token计数。所有设计行、能力边界、来源、种子和摘要都进入manifest。

CPU单测和README示例用于协议与恢复验证，不能证明真实模型上线。完整交付仍需真实资源上的性能、1200稳定性、业务与API验收、独立raw审计、恢复演练及指定经验分支交付。Day0不要求公开基准或新部署复现，不自动调用参考benchmark；Best复现按其独立合同执行。

后续Day0同时执行[主要阶段计时](day0-stage-timing.md)：从实际下载开始记录下载、下载完成→真实部署就绪及各主要测试／交付阶段，按分钟更新报告。外部下载和准备不能漏记；原控制器elapsed_seconds不是这些阶段耗时的替代值。使用追加事件及证据摘要，失败／中断／复用分别标记，未知留空；真实就绪需入口推理成功及全部预定成员就绪，不以进程或health替代。

Day0的上线结论依赖阶段还执行适用于任意目标视觉模型的[图片限流流程](day0-image-admission.md)，每次重建来源与模型合同，不绑定历史示例参数：先按[特定模型调研流程](day0-model-research.md)收集模型方和云厂商原始条款、建立证据与缺口矩阵、选择适用方案并冻结合同、失败后逐轮张数下调25%并恢复验证，直到无崩溃且合法请求通过；1图仍失败则明确不通过。运行Agent使用显式外部合同及独立Validator执行，各档不覆盖原件；本次文档补充没有新增自动模型请求或新的CLI阶段。最终限流在模型服务层落实，任务分发网关保持原样。

当前Kimi-K3／K3.1采用用户确认的[专用图片策略](day0-kimi-image-admission.md)和[JSON](../examples/day0-kimi-image-limits.json)，优先于历史五家厂商组合示例：无格式白名单、Base64及原生图片解析成功、宽高各15～4096、宽高比≤150、单图完整Data URI≤10000000字节、整JSON≤64000000字节及完整预算校验。总C261／351逐档实测张数，有限样本3×并发；限制在vLLM服务层落实，原生Dynamo Frontend 19180验收整体，worker 19181仅系统／metrics。策略JSON不是自动准入插件，未实测不标生效或通过。


## 业务交付阶段

Day0按[Gateway整体业务流程](gateway-business-acceptance.md)冻结全部成员与资源；`KSEO_SERVICE_ENDPOINT`必须指向本次Gateway入口，261／351是该入口总并发。父deploy及平台adapter需实际交付完整拓扑资产、真实成员身份、跨实例观测与排空；当前工具不会自动扩容。只覆盖单allocation的observer不得作为整个Gateway的完整监控证明。各业务adapter、bundle、逐请求和evaluator收据绑定同一个整体父部署identity；有效配置摘要覆盖网关及所有后端，GPU集合覆盖全部物理卡，成员配置/源码/镜像差异逐项保留。独立evaluator实际核对成员证据后才填写覆盖通过，不能仅凭identity或聚合指标自证。网关保持原样，后端仅通过既有配置接口登记。

Day0固定Gateway入口19180、各Instance服务入口19181；复用部署脚本时为每个Instance新建日期+秒级时间+UUID目录，日志、状态、配置、mailbox及平台run/stage各自隔离。[统一Instance启动入口](../src/kseo/serving_day0_deploy.py)可执行官方服务命令并隔离输出/状态；外部adapter同样需要遵守全部路径规则，不会由旧单allocation平台自动扩容。不同Instance的19181必须位于不同机器或独立网络命名空间，端口冲突直接失败，原网关只通过已有配置设置19180与成员地址。

新交付按[完整验收要求](business-acceptance.md)冻结业务合同。serving_v1旧合同只记录技术验证；新增business_contract_asset引用assets中的业务JSON路径与SHA256，且必须提供business_acceptance adapter。新Day0须另提供`launch_conclusion_tests` adapter，在API通过后、剩余benchmark/stability前先采集上线结论依赖测试证据。Best不在优化中提前执行该阶段。完整业务审计仍在benchmark/stability后调用business_acceptance，并注入KSEO_BUSINESS_CONTRACT及KSEO_SERVICE_ENDPOINT；阶段结果保留常规kind=measured、identity、passed（执行有效性）及bundle相对路径。

bundle使用service_acceptance_evidence_v1、contract_sha256（规范JSON摘要）、固定交付identity及areas。每个area引用evaluator出具的收据path/sha256，收据含role=evaluator、kind=measured、相同identity、status及原始附件evidence。标准负载与回放还引用requests逐请求JSONL（字段见serving_business.py），记录load_window_seconds、concurrency_target_verified、monitoring_covered；回放含oom/process_restarts/hangs/leaks、source_manifest_verified、all_trace_requests_accounted。未知、未测保留证据不足，adapter执行有效不等于production_verdict通过。审计器会从raw重算长度/均值/分位/TPOT/成功率/缓存/并发/每小时统计，检查独立收据与身份；协议语义、资源、回归仍需外部冻结evaluator实际检查原证据，不能仅填写通过。

协议收据cases须覆盖合同全部清单；能力收据需平台冻结合同和两个评测集。缺失area默认业务证据不足，不修改既有技术accepted。原始请求不得重试覆盖，失败修复用新合同/轮次；本模块不替平台签署上线审批。使用python3 -m kseo.serving_business --contract <contract> --bundle <bundle> --identity <parent-deployment-identity> --out <audit>可独立复核。完整业务结论由报告第0章和平台复核共同交付。

业务bundle和逐请求记录必须与父Workflow当前deploy步骤的部署ID、模型revision、源码、镜像、有效配置和GPU身份一致；不能借用另一部署的结果。独立CLI须另传--identity，由父部署记录提供，不由候选bundle自证。
