<p align="center">
  <img src="assets/dseo-logo.png" alt="DSEO LOGO" width="560" />
</p>

# DSEO：Day0模型服务上线工具

Day-zero Serving Enablement Orchestrator，面向新模型的部署、服务验收、性能测试和稳定性验证。给定模型、官方recipe、资源及外部任务合同，完成可追溯的上线流程。

所有测试步骤均为通用流程，以当次任务合同中的目标模型、tokenizer／processor、运行时、资源和业务要求为准。下文Qwen3.5-35B的Prompt、参数和实测只用于展示如何跑通流程，不是新模型的默认配置或验收结果；新模型重新冻结自身能力和限制。

**Kimi-K3.1新的单机部署入口：[负载与GPU缓存感知Dynamo → vLLM → Mooncake跨实例共享KV](examples/single-node-kv/README.md)。** Kimi客户端直接访问原生Dynamo Frontend 19180，默认`kv`模式综合负载与GPU前缀缓存选择vLLM worker，**不接自研Gateway**；复用官方Kimi镜像与聚合/KV路由示例，独立Mooncake CPU池在实例退出后保留。保留`least-loaded`和轮询对照；缓存路由、负载分发和共享KV分别验收，当前未启用Mooncake共享池命中感知路由。Kimi默认启用原生DSpark投机解码（4个draft tokens、真实standard rejection），冻结本地草稿权重；提供TP8串行切换、小模型同机双实例并行及原生vLLM对照。当前仅准备和CPU校验，部署、真实分发、跨实例命中和完整API均待实机验收。Kimi这条架构约定优先于下文历史Qwen的自研Gateway路径；业务指标仍衡量实际交付入口及全部worker的整体能力。

![Kimi-K3.1多实例目标架构：负载与GPU缓存感知、任务分发、KV跨实例共享](assets/kimi-k31-dynamo-mooncake.png)

[SVG矢量原图](assets/kimi-k31-dynamo-mooncake.svg)

单实例参数重点参考[InferenceX B300 (vLLM) 六个单机复现点](examples/single-node-kv/reference/inferencex-b300-vllm/README.md)，当前模板采用C64的TP8/DCP8/EP8＋4-token DSpark＋CUDA Graph作为待实测候选；与多机PD参考分开保存。真实采样、图文、Dynamo版本及Mooncake共享池的差异见[参数说明](examples/single-node-kv/README.md#单实例参数的重要参考inferencex-b300-vllm)。

已收到的单台B300规格为2×Intel 6767P、4TB内存、8 GPU、4×7.68T NVMe、8×800Gbps CX8，RDMA网络补充为RoCEv2，当前标记为用户报告、未实测。新增[4TB资源候选与核验步骤](examples/single-node-kv/hardware/b300-hardware.md)：整机共享CPU KV池先设2TiB、host预留768GiB；GPU、NUMA、磁盘和网络拓扑到位后冻结。

最新资源策略：[总预算5台、当前可用5台B300，昼夜5↔1，vLLM与本机Mooncake CPU池联动启停](examples/single-node-kv/elastic/README.md)。北京时间每天07:00–22:00目标5台，22:00–次日07:00目标1台；退役4台核验CPU/GPU和segment释放后交还其他用户。固定原生API入口与常驻控制面保留在一台。已提供策略和离线计划；真实跨机执行、提前量和资源交还仍待到机验收。

[图示配色规范](assets/PALETTE.md)：仅Dynamo、vLLM、Mooncake组件使用固定色，其余使用黑灰色，保持白底。

该图展示多实例目标拓扑；当前单机脚本中，Kimi TP8使用A/B串行切换，小模型使用独立GPU双实例并行。多机Kimi部署须另行冻结网络、池及资源配置。

**重点参考示例：[Kimi-K3.1-Pro / B300 六个 InferenceX 测试点](examples/kimi-k31-b300/README.md)。** 六份入口、原始recipe、版本/digest、并发和来源摘要已备齐，默认离线检查，可生成独立准备包。对应1P1D、1P2D、1P3D两档并发、2P3D、4P5D；最后一项需9台八卡B300，超出当前5台可用资源。原点含DSpark合成接受率，真实解码候选单独记账。当前未部署、未压测；机器到位后按用户后续要求执行，不能视为生产验收结果。

**业务验收测整个 Gateway 的推理能力。** 客户端统一访问 Gateway，其后可挂接 Instance 1…N，在允许资源内通过多个实例满足整体吞吐和耗时要求。并发261／351均为Gateway入口的总并发，TTFT、TPOT、成功率和吞吐依据该入口端到端实测；单实例结果保留其范围。完整步骤、拓扑冻结及监控要求见[整个Gateway业务验收](docs/gateway-business-acceptance.md)。任务分发网关保持原样。

Day0固定Gateway端口**19180**、每个Instance服务端口**19181**。统一[Instance部署入口](src/kseo/serving_day0_deploy.py)为每次启动创建`$TASK_ROOT/instances/日期_时间_UUID/`独立目录，时间精确到秒；stdout/stderr、状态及配置互相隔离。同端口的多个Instance使用不同机器或独立网络命名空间，不能在同一空间冲突绑定，也不能自动改端口。用法及所有子脚本路径约束见[部署步骤](docs/gateway-business-acceptance.md#固定端口与共享磁盘隔离)。

## Gateway / Instance架构与验收范围

![Day0 Gateway与多个Instance：入口19180，后端19181，逐实例日志和状态隔离](assets/day0-gateway-instances.svg)

业务测试客户端只连接Gateway，实际流量由原网关分发。Instance是逻辑模型服务，可以使用多张GPU；各实例的机器、网络命名空间、部署参数及资源均需冻结。下表中的“两者”表示分别核对入口行为和后端证据，不要求把已有有效速度重跑两遍；缺少后端关联或全程观测时如实记录证据不足。

| 验收 / 测试 | 对象 | 必须测量或核对的范围 |
| --- | --- | --- |
| 官方recipe、权重/tokenizer校验、模型启动与smoke | Instance | 逐实例模型身份、用卡、启动参数及实际推理；单机跑通不代表业务容量通过 |
| Kimi-K3.1-Pro/B300六点重点参考复现 | Instance | 一个逻辑Instance可包含多台P/D及共享KV；原AgentX并发/3600秒与版本分别冻结，六点均未执行；仅可选参考，不是上线前置或完成门槛 |
| 固定端口、成员注册、版本与资源冻结 | 两者 | Gateway 19180；所有Instance 19181及原有路由配置；完整拓扑、总卡数和健康 |
| `/metrics`、`/v1/metrics`、`/v1/messages`及完整协议 | 两者 | Gateway入口HTTP/SSE/usage/缓存/TTFT/ITL/错误实际可用；逐实例原生计量与协议兼容性，避免聚合重复计数 |
| Claude Code真实文本、图文、工具、缓存复用、流式 | 两者 | 客户端连接Gateway完成五类真实任务；关联后端记录并确认全部可路由Instance兼容，直连检查作补充 |
| 业务shape 100000/768、0%/80%/95%缓存速度 | 两者 | 经Gateway分别测总C261/351，每档783/1053正式样本；全成员清空/按需预热，实际usage复核，不能用256输出矩阵代替 |
| 标准100000/768、总C261、至少15分钟稳态 | Gateway | 整体实际吞吐、端到端时延/成功率；全部Instance持续资源监控及排空，不能单实例结果乘N |
| 输入分桶、并发阶梯和首个超载点 | Gateway | 档位为入口总并发；有限单轮每档3×并发样本，保留实际在途及逐实例流量 |
| 单轮速度 / 固定缓存命中率矩阵 | 两者 | 主结果经Gateway，每个case固定3×入口并发样本；Instance直连仅作具名诊断，保留实际缓存usage，不将两类结果混算 |
| 图片限流、上下文、取消、配额及错误边界 | 两者 | Gateway实际响应/释放；所有可路由Instance支持声明能力，模型服务层落实限制；有限单轮每档3×并发，超限/恢复检查另列 |
| 1200互异样本稳定性 | Gateway | 同一整体拓扑经入口处理1200样本，保留所有Instance异常/资源和排空证据，不改成3×并发 |
| 最近15工作日数据、8小时源轨迹的C351三小时回放 | Gateway | 入口总C351、原到达/背压/覆盖/逐小时口径，监控全部Instance；不适用3×并发截断 |
| 同模型参考/候选能力回归 | Gateway | 通过实际交付入口按平台冻结评测集执行，参考/候选各自冻结完整版本；缺集/阈值保持证据不足 |
| 日志隔离、故障恢复、独立审计与资源释放 | 两者 | Gateway整体版本/自身目录；各Instance独立日期_秒级时间_UUID目录、PID/状态/mailbox与归属，监控及停止覆盖实际组件 |
| 第0章上线结论 | Gateway | 评价整个Gateway配置是否满足业务要求，列出N个Instance/总资源及逐实例证据，技术通过和平台审批分别记录 |

业务指定shape **完整输入100000 / 实际输出768** 还须分别测 **0% / 80% / 95%缓存命中率**下的速度，入口总并发261/351各测三档（783/1053正式样本）；执行顺序、预热隔离和独立审计见[业务shape缓存测速](docs/day0-standard-cache-speed.md)。这组六档不替代至少900秒稳态或三小时回放。

有限单轮/固定缓存测试的统一样本规则见[Day0样本数](docs/day0-sample-count.md)。Gateway业务流程、实例隔离及父部署身份见[执行说明](docs/gateway-business-acceptance.md)。

> 2026-11-29当前交付：Day0技术Workflow及交付包复现已验证，53页报告全页／导航终验与自有资源释放已完成。C21与C52业务验收均不通过；平台能力及签字留空，精度未评估。 [实测范围及限制](docs/current-business-validation.md)／[部署经验](docs/validated-deployment-lessons.md)／[选定8卡配置](docs/selected-a800-practice.md)。

下述既有实测保留当时冻结的拓扑、端口与样本数，不代表本次19180／19181、多Instance或3倍样本新规则已完成GPU验收。流程、图表和CPU验证的更新不改变历史业务不通过结论。

当前恢复部署的100000／768、C21／900秒实测210/210成功，Mean/P90 TTFT为29.54/40.49秒，Mean/P90 TPOT为85.03/105.99毫秒。C52回放627条中成功437、已证实上下文拒绝59、429为131，计划46848条仍有46221条未发送。两项业务结论均为“不通过”；[完整口径与未完成项](docs/current-business-validation.md)另行列明。历史配置结果保留在后文，126个既有TP2有效速度不重测、不改身份。


## 使用示例 Prompt

将以下任务交给执行 Agent，替换尖括号内的环境信息。Agent 先核实输入、准备外部任务合同与平台 adapter，优先完成第0章上线结论依赖测试，再运行其余 Day0 case；示例不会自动启动模型。

```text
使用 DSEO（day0_deploy 分支）完成 Qwen3.5-35B-A3B-AWQ-4bit 的 Day0 模型服务部署与上线验证。

- 基础材料：
  - 工具仓库：<gitlab_repo_url>，使用 day0_deploy 分支。
  - 模型来源：https://www.modelscope.cn/models/cyankiwi/Qwen3.5-35B-A3B-AWQ-4bit
  - 模型本地目录：<model_path>；核验实际 revision、权重、tokenizer/processor 与 AWQ-4bit 量化配置。
  - 官方部署指南：https://recipes.vllm.ai/Qwen/Qwen3.5-35B-A3B
  - 基础镜像：<base_image_uri_or_digest>；选择兼容的官方 vLLM 稳定版，冻结实际镜像 digest、源码及依赖版本。
  - 性能与报告参考：<reference_report_html>；速度表严格采用本分支 docs/report-speed-columns.json 的列名、顺序和单位。

- 硬件与权限：
  - 从 AIHub 账号有权访问的所有集群中选择资源，先用一台可用的八卡 A800 跑通官方 recipe；业务交付允许 Gateway 挂接多个 Instance／机器，冻结实际成员、总卡数与各实例 TP 配置。
  - AIHub 地址：<aihub_url>；使用文档：<aihub_docs_path>。
  - AIHub token：<aihub_token_file>，或使用外部账号密码文件 <aihub_credentials_file>；创建镜像或任务时填齐必选项。
  - 服务器权限：<server_credentials_file>；GitLab 执行用户：<authorized_user>，已授权访问、管理分支及推送。
  - Claude Code：使用该授权本机用户的可执行文件副本，隔离配置，并核对版本与 SHA256。
  - 凭据仅在运行时从外部文件读取，不写入仓库、镜像、报告或日志。

- 部署目标与约束：
  - 按官方 recipe 跑通单机上线流程，尽量不做模型适配，不改官方 Attention、MoE 等核心算子。
  - 使用官方支持的 Triton、并行方式与 connector，保留后续 PD 分离和 KV 池部署能力。
  - 本模型最大上下文为 262144 token，包含消息模板、正文与输出；1K=1024 token。超限场景明确记为不支持，不缩短输入伪装通过。
  - 业务验收使用给定的原样网关 <gateway_source_dir>，Gateway固定19180，仅通过既有配置接口登记Instance 1…N，各Instance固定19181并处于独立机器/网络命名空间；不修改任务分发网关，HTTP协议转换放在模型服务层。
  - 多Instance使用同一部署脚本时，每次创建日期+秒级时间+UUID的独立目录，日志、PID/状态、配置和mailbox不得互相覆盖；使用python3 -m kseo.serving_day0_deploy入口或满足同一规则的冻结平台adapter。
  - 不限制总执行时间；完整精度可后续补充，记录 accuracy_status=not_evaluated，不沿用 KSEO 主分支的默认精度门槛。

- 必须完成的验证：
  - 实际验收 /metrics、/v1/metrics、/v1/messages，覆盖流式与非流式、工具往返、缓存命中信息、TTFT/ITL/TPOT、上下文、准入、取消与错误传播。
  - 用 Claude Code 副本真实发送纯文本、图文、工具调用、缓存复用、流式五类简单任务；独立核对答案、工具轨迹、缓存 usage 与完整 SSE。
  - 速度测试：输入 1K/8K/32K/64K/96K/128K/256K，前缀目标 0%/80%/95%，并发 1/2/4/8/16/32/48；每个有限单轮/固定缓存合法case固定3×入口并发样本，例如16并发48样本，固定输出256 token。新Day0合同冻结finite_samples_per_concurrency=3；旧结果保持原样本数，多轮回放/定时持续负载及1200稳定性分别按原合同。
  - 业务指定shape：另从同一Gateway测完整输入100000、实际输出768，在总并发261/351下分别测0%/80%/95%实际缓存命中率，六个有限case各783/1053正式样本；先清空全体Instance和共享池，80%/95%预热另存且不计测速样本，按docs/day0-standard-cache-speed.md核对实际usage，逐case更新报告；不能借用旧256输出矩阵或自然命中稳态。
  - 重点分析 64K、128K，按请求分别统计 Mean/P90 TTFT 与 TPOT，记录实际缓存读取和吞吐，不把 SSE 事件数当 token 数。
  - TTFT Mean/P90≤10s、TPOT Mean/P90≤50ms 仅作参考，不用参考线代替技术验收或停止依据。
  - 可用 KSEO 的 72K 基础材料合成数据；使用本模型实际 tokenizer/模板重新核对长度及共享前缀，不继承历史 token 计数。
  - 保留原始max_tokens与数值thinking预算；完整输入加原预算越界时明确400，不缩短预算，并保留原始错误体与admission证据。
  - 同一交付配置完成 1200 个互异样本的稳定性测试，保留每条请求和服务异常记录。
  - 按 docs/business-acceptance.md 和 docs/gateway-business-acceptance.md 从客户端经同一Gateway完成100000/768、总并发261、至少15分钟稳态，输入分桶和并发阶梯；从外部MongoDB最近15工作日挑请求最多8小时，冻结数据并以入口总并发351回放至少3小时；保留背压和未发送数。多个Instance共同满足业务目标，禁止以单实例峰值乘N或汇总分位数代替整体实测；监控和排空覆盖全部后端。
  - 补齐thinking、usage、停止原因、取消、错误、256K边界与图片上限；平台冻结能力集后完成同模型参考/候选回归，否则生产结论保持证据不足。
  - 图片限流按 docs/day0-image-admission.md：先收集阿里云、腾讯云、火山引擎、百度智能云、华为云的官方图片限制，逐项取最严格条件并结合本模型上限；实测不通过时每轮仅将张数降为max(1, floor(原张数×0.75))，直到无崩溃且合法请求通过。单图仍失败则判图片能力不通过，各档保留原始失败并逐case更新报告。
  - 独立 Validator 从当前部署 raw 复算，核对API、业务与稳定性证据，并完成受控暂停/恢复演练。Day0无需公开基准或新部署复现，不自动执行InferenceX/AgentX六点测试。
  - 用户已确认有效的既有速度结果继续使用，标明实际版本；新增 API 或客户端要求只做必要代表复验，不触发全量重跑。

- 产物与持续同步：
  - 所有日志、中间结果、数据、缓存与状态写入 <task_root>，开始时解析为固定绝对路径。
  - 每完成一个测试 case，更新 <task_root>/report_by_zh/ 下同一份 Day0 Markdown、HTML、PDF 测试报告。
  - 报告目录一级只保留 html/pdf/md，其余材料统一放入 _process/；未要求或未测项目留空。
  - 报告第0章为面向AI Coding平台组的“上线结论”，按冻结业务合同逐项填写性能与能力门槛、上一版本对比、证据和适用范围；缺失数值留空，证据不足不能判生产上线通过。其后包括环境、方法、速度、API/Claude、稳定性、限制及建议；HTML 有章节导航，PDF 有可点击目录、真实页码和书签。
  - 每次 workflow 更新，完成 CPU 检查及 Mermaid 8.9.2 实际解析/渲染后，普通提交并 push 到 day0_deploy，禁止 force。
  - 交付可复现部署包、配置、原始证据索引和可供 BSEO 使用的冻结基线；仅在真实验证完成后登记已验收经验，并按归属释放本任务资源。
```

## Kimi-K3.1／B300 使用示例 Prompt

将下面的任务交给执行Agent，填写尖括号中的外部资源与权限信息。该示例使用本分支的Day0流程和Kimi-K3.1-Pro候选配置；先核实实际模型、硬件和脚本能力，再执行真实部署及验收。

```text
使用DSEO（KSEO仓库day0_deploy分支），在B300服务器上完成Kimi-K3.1-Pro的Day0部署与上线验收，并交付当前服务的上线结论、部署包和测试报告。

输入与资源：
- 仓库：<仓库地址>，分支day0_deploy；模型目录：<kimi_model_path>，模型及草稿来源/revision/完整文件清单：<外部模型合同>。
- 机器清单与权限：<B300机器及外部凭据文件>。总预算5台，每台8张B300、2×Intel 6767P、4TB内存、4×7.68TB NVMe、8×800Gbps CX8，RDMA采用RoCEv2；先核验实际容量、NUMA、GPU/NIC/GID和可用资源，不用标称链路带宽当实测带宽。
- TASK_ROOT固定为<本次任务目录，默认./kseo_plus_v1>并在开始时解析为绝对路径。凭据只从外部文件或环境读取，不写入仓库、镜像、报告或日志；实例目录使用日期_秒_UUID隔离。

部署架构与候选：
- 采用原生Dynamo Frontend :19180 → 多个vLLM worker → Mooncake跨实例CPU KV共享池，不接自研Gateway，不改任务分发层或官方Attention/MoE核心算子。
- 以examples/single-node-kv/kimi-b300-4tb-dynamo-vllm.json为首个候选，按examples/single-node-kv/README.md及hardware、elastic文档核对版本、实际启动参数和资源预算。单机脚本和昼夜计划不等于已经实现跨机联动，正式多机编排、就绪、排空及资源交还需要真实完成并留证。
- 使用Dynamo原生kv路由，验证负载感知、worker GPU前缀缓存事件和真实多worker分发；Mooncake负责CPU KV offloading及跨实例复用，不能把共享池命中宣称为Dynamo共享池索引感知。worker的19181只用于系统/metrics，不当作推理API。
- 原生支持时开启真实投机解码，冻结草稿revision并验证正确性、接受率和KV恢复；不使用synthetic接受率。实际context按模型config/processor核验，保留完整图文与原输出/思考预算，不使用language-model-only。
- 按Asia/Shanghai每天07:00–22:00目标5台、22:00–次日07:00目标1台设计并验证。退役节点摘流、排空后，同步停止本机vLLM和Mooncake provider，核验CPU/GPU、锁页/RDMA、segment及端口释放，再交还机器；允许退役KV失效并验证原生重算。

按当前Day0顺序执行：
- 优先完成报告第0章上线结论所需测试，再补其余case；不要求InferenceX/AgentX公开基准复现。参考配置与真实上线要求冲突时，按业务验收取舍，记录实际参数及新摘要。
- 从原生Frontend验收整个服务和全部可路由worker：/metrics、/v1/metrics、/v1/messages、真实缓存usage、TTFT/ITL/TPOT、流式/非流式、工具、取消、额度、错误及完整上下文边界。协议兼容只放在vLLM模型服务层。
- 使用已授权本机用户的Claude Code副本，隔离配置并核对版本/SHA，真实验证文本、图文、工具调用、缓存复用、流式五类任务，保留请求、响应、SSE和工具轨迹。
- 业务shape为实际完整输入100000、实际输出768，入口总并发261/351，各测0%/80%/95%缓存速度；有限case各783/1053样本，不乘实例数。各档先清全成员和共享池，80%/95%预热另记，usage核对真实命中。
- 标准稳态为总C261、至少900秒；三小时回放为总C351、10800秒。从外部提供的MongoDB源冻结最近15工作日请求最多8小时，保留到达/会话/背压/未发送及逐小时审计，使用本模型tokenizer/模板核对数据。收集或合成数据与manifest随Workflow同步，可使用KSEO 72K基础材料。
- 图片按docs/day0-kimi-image-admission.md及examples/day0-kimi-image-limits.json：不设格式白名单，以Base64及原生图片解析成功为准；宽高各15～4096、长短边比≤150、完整单图Data URI≤10000000字节、完整JSON≤64000000字节，并满足实际完整上下文预算。在C261/351下实测张数；失败只将张数降为max(1,floor(N×0.75))，1图仍失败则停止并如实判定。
- 补剩余速度矩阵（重点64K/128K）和1200互异样本稳定性，保留Mean/P90等原始统计与独立审核。历史21/52结果保持原身份，不迁移为261/351通过；已有有效速度不做无关重测。完整精度可后续补充，未评估如实标记。

阶段耗时与交付：
- 按docs/day0-stage-timing.md调用tools/day0_stage_timing.py，记录模型下载、环境/预检、模型部署、API/Claude、各主要业务/图片/速度/稳定性测试、审核与交付的实际起止和证据，按分钟汇总。
- 单列“下载完成→真正成功部署”，结束点须全部预定成员就绪且交付入口真实推理成功；等待和失败尝试计入跨度，复用/未知时间留空，失败轮次不覆盖，重叠阶段不相加。
- 先复制templates/day0的MD/HTML/PDF模板，每完成一个case更新同名报告，重点检查数据、单位、实际输出/命中、并发、窗口、GPU及版本身份。阶段耗时写入1.4节，并同步HTML/PDF及第0章上线结论。
- 报告放TASK_ROOT/report_by_zh，一级仅保留md/html/pdf，其余材料统一放_process；保持固定速度列、HTML左侧目录和PDF分层书签目录。未测数据留空，执行完成、业务验收与平台审批分别记账。
- 每次Workflow更新，执行适当CPU/合同检查，保持Mermaid 8.9.2兼容，普通提交并同步GitLab和GitHub的day0_deploy，禁止force；仅按本任务归属释放资源。
```

**Day0上线验收优先，公开参数仅参考，不要求复现测试。** 与上线结论要求冲突的参考配置（如`language-model-only`）应丢弃或调整，记录原因并重新冻结；不为对齐参考禁用图文、裁剪上下文或放弃真实采样。当前服务的API、业务、稳定性和独立原始记录审计照常完成；详见[单机部署的取舍规则](examples/single-node-kv/README.md#day0上线优先参考配置按验收取舍)。

## 报告模板：复制后填数据

[MD／HTML／PDF模板与填写核查步骤](templates/README.md)已随本分支提供。先复制`templates/day0/report-template.*`，以MD为唯一编辑源，每完成一个case更新数据、核对分母/单位/缓存/窗口/GPU/版本及原始证据，再同步生成HTML/PDF。第0章结论、当前实测和历史来源分别填写；未测留空，模板不提供验收通过信用。

## 服务交付验收（后续Workflow通用规则）

本工具按[完整交付要求](docs/business-acceptance.md)逐项执行，覆盖02资料的配置、总体性能、分桶、并发阶梯、3小时回放、完整协议/上下文/图片边界、平台能力回归、附件和上线后观测。第0章面向AI Coding平台组，分别给出性能、能力和总体结论。后续Workflow也沿用这套原则，未知项保持证据不足。

Day0先完成官方recipe后端部署，再按[Gateway整体范围](docs/gateway-business-acceptance.md)登记一个或多个Instance并冻结完整交付版本。标准负载、回放、API及Claude客户端均从该入口验收，报告同时写出整体结果与逐实例资源/流量证据。挂接数量由实际资源和业务测试决定，工具不会自动扩容或用单台observer代替跨实例监控；证据缺失时不得判整体通过。

本次Qwen原生最大256K（262144，含模板、输入和输出），不支持1M；标准测试输入**100000**、输出**768**、并发**261**稳态至少15分钟；3小时回放并发**351**。回放数据从外部MongoDB最近15个工作日选请求最多的8个小时冻结；收集或合成数据及其manifest/生成器随分支更新，准确标注数据类型，用Qwen tokenizer重新核对。1200样本与3小时回放分别验收，已有速度不重跑。300图能力按实际配置和测试结果声明。

当前实测范围和未完成项集中记录在[当前验证状态](docs/current-business-validation.md)，每份结果保留实际部署、源码和GPU数量。

Day0新增适用于任意待交付视觉模型的[图片限流测试](docs/day0-image-admission.md)：每次交付重新官方调研 → 最严格条件集合并与目标模型／processor／运行时／资源求交 → 每轮图片张数下调25%，直至不崩溃并通过合法请求验收。2026-11-30的[五家云厂商来源与组合基线](examples/day0-image-limits.json)仅是带日期的示例快照，10图不是固定默认值；Qwen3.5及其历史4图配置只作为跑通流程的示例。降档向下取整，可降至1；未执行新GPU测试，不将流程更新计作新实测通过。

**当前Kimi-K3／K3.1图片约束按用户确认策略执行**：不设格式白名单，以Base64及原生图片解析成功为准；宽、高各**15～4096**像素（允许**4096×4096**），长短边比≤150；完整单图Data URI≤**10000000字节**，完整UTF-8 JSON请求体≤**64000000字节**，完整多模态输入加原输出／thinking预算不超实际上下文。经原生Dynamo Frontend总C261／351实测张数，有限case各783／1053样本，失败后仅将张数下调25%。此策略优先于五家厂商历史示例，不继承其格式白名单、10图、16MiB或1QPS；检查落实在vLLM模型服务层。见[执行步骤与验收](docs/day0-kimi-image-admission.md)和[可复制约束JSON](examples/day0-kimi-image-limits.json)。当前仅写入Workflow，运行时落实和实机验收仍待执行。

新交付合同在assets中冻结[业务合同](examples/service-acceptance.json)，将business_contract_asset设为该资产名称，并提供business_acceptance adapter。新Day0同时提供launch_conclusion_tests adapter，在API之后先采集上线结论依赖测试。控制器在性能/稳定性之后执行完整业务审计，独立复算业务证据，记录生产结论；旧技术合同不自动变成生产验收通过。接口及逐步执行方法见完整说明。

```bash
# 仅检查合同，不启动GPU或声称实测；实际任务必须另外提供adapter和独立证据bundle
PYTHONPATH=src python3 -m kseo.serving_business --contract examples/service-acceptance.json --out "$TASK_ROOT/reports/business-contract-check.json"
```

Day0优先完成第0章上线结论依赖测试，再测其余case。 完整顺序和阶段合同见[测试调度规则](docs/business-acceptance.md#测试调度顺序)。Best最终[TPGS–Interactivity曲线](docs/tpgs-final-curve.md)每并发一轮固定20分钟、逐点全层冷缓存；按预冻结最大步长粗扫后细化到4。P90 TTFT≤10s、P90 TPOT≤50ms单独判定；横轴为完整耗时/实际输出token的P90之倒数。

## 安装与运行

本分支可独立安装和使用，无需检出主分支。要求Linux、Python 3.10及以上和Git；实际模型服务另外需要兼容的GPU、推理运行时和平台权限。

```bash
git clone --branch day0_deploy --single-branch <repository_url> dseo
cd dseo
python3 -m pip install .

# TASK_ROOT为本次任务日志与结果的固定绝对路径；合同由部署环境提供
kseo day0 "$TASK_ROOT/contracts/day0.json" --run-dir "$TASK_ROOT/runs/day0"
kseo serving-status "$TASK_ROOT/runs/day0"
kseo serving-audit "$TASK_ROOT/runs/day0" --out "$TASK_ROOT/reports/day0-audit.json"
kseo serving-report "$TASK_ROOT/runs/day0"
```

安装后的`kseo day0`即本工具入口，也可用`python3 -m kseo day0`。CLI采用显式`serving_v1`合同，不会从缺失配置猜测机器、镜像或权限。平台合同与adapter接口见[运行合同](docs/serving-workflows.md)。

## 输入与执行流程

输入包括固定模型revision与文件清单、官方部署recipe、源码／镜像／依赖身份、可用GPU与归属、启动配置、API合同、测试负载和独立validator。平台权限仅从外部文件或环境注入。

流程为：预检与模型校验 → 官方方式部署后端 → 通过原Gateway既有配置挂接Instance 1…N并冻结整体拓扑 → Gateway入口API及真实客户端验收 → 优先完成Gateway整体上线结论依赖测试（标准负载、分桶/阶梯、3小时回放、协议及能力边界）→ 剩余性能矩阵 → 1200互异样本稳定性 → 完整业务独立审计 → 上线结论与部署包。优先官方vLLM、Triton及原生connector，尽量不改Attention/MoE核心算子。

性能覆盖不同输入长度、缓存前缀与并发；重点64K、128K，分别记录Mean／P90 TTFT和TPOT。输入超出原生上下文时明确不支持，不缩短输入伪装完成。TTFT 10s、TPOT 50ms在优化搜索中仅供参考，不决定搜索终止；业务上线另按冻结交付合同判定。完整精度可后续补充，平台能力证据不足时不能声明生产验收通过。

在运行目录创建`pause.request`后于case边界暂停；确认原服务身份与健康后移除文件并执行`kseo serving-resume <run_dir>`。`kseo serving-cleanup <run_dir>`仅清理该运行登记的服务。失败与中断记录保留，修复后使用新合同／新轮次。

交付可由BSEO读取的冻结基线包；当前演练不追溯宣称已经证明历史开源日当天上线。

真实配额与取消按[逐引擎队列和全部GPU的验收步骤](docs/messages-quota.md)执行；模型服务和统一入口各保留一个实际队列、独立审核与逐项报告。

## Workflow关键步骤

**2026-12-01业务负载更新：标准／稳态入口总并发261，三小时回放入口总并发351。** 后续冻结合同及测试采用新负载；历史21／52结果保留原身份，不能替代261／351验收。Day0有限单轮／固定缓存case为3×并发，即783／1053样本；持续稳态、回放和1200样本仍按各自合同。

**各主要阶段必须记录耗时，展示精确到分钟。** 覆盖模型下载、环境准备／预检、下载完成→真实部署成功、API／Claude、上线结论依赖测试、业务六档、稳态／三小时、图片、剩余速度、1200稳定性及审核／报告交付。按[阶段计时步骤](docs/day0-stage-timing.md)调用`tools/day0_stage_timing.py`记录实际起止与证据，自动派生下载后到就绪的墙钟跨度，逐case更新报告1.4节及HTML／PDF。进程启动或仅health通过不算部署成功；失败轮次、等待、并行与复用分别记账，未知不填0。

| 步骤 | 执行动作 | 可核对产物 |
| --- | --- | --- |
| 1. 冻结输入与预检 | 校验模型文件／revision、官方recipe、源码／镜像、GPU归属、测试负载和权限引用 | 任务合同、文件清单、环境与资源记录 |
| 2. 官方方式部署 | 跑通recipe后端；Gateway固定19180、Instance固定19181，通过原配置挂接Instance 1…N；逐实例日期/秒级时间/UUID目录隔离，冻结完整拓扑 | 整体部署ID、网关/全部成员有效配置、总资源、逐实例目录/日志/状态、健康与模型身份 |
| 3. API与客户端验收 | 经Gateway验收双metrics、Messages、缓存及计时；Claude Code副本真实验证文本、图文、工具、缓存和流式，核对全部可路由实例兼容性 | 入口HTTP／SSE原始记录、客户端与工具轨迹、逐实例关联及结论 |
| 4. 上线结论依赖测试 | 先从Gateway完成100000/768的0%/80%/95%缓存速度、总C261稳态、分桶/阶梯、总C351三小时、协议及上下文/图片边界，核对平台能力；监控覆盖全部成员 | 整体吞吐/端到端耗时、完整拓扑监控、第0章性能/能力结论；缺失项不能判通过 |
| 5. 速度测试 | 保留用户确认有效的既有完整速度矩阵，必要时补测代表case，重点64K／128K | 逐请求raw、Mean／P90 TTFT和TPOT、吞吐与命中 |
| 6. 稳定性测试 | 同一配置处理1200个互异样本，检查失败、超时及服务异常 | 样本清单、1200分母、成功／失败和服务状态 |
| 7. 独立复核 | 从当前部署raw重算并核对同一身份；不另起复现测试 | 独立审计及清理记录 |
| 8. 报告与部署包 | 每个已完成case更新报告，汇总上线结论和冻结基线包 | Markdown／HTML／PDF、机器可读结果、部署入口 |
| 9. 同步与释放 | 开发更新持续push，最终验收后登记经验；释放本任务服务与资源 | 远端commit、经验状态、资源释放证明 |

```mermaid
graph TD
  A["冻结输入与预检"] --> B["官方部署模型与服务"]
  B --> C{"API与Claude Code五类验收"}
  C -->|通过| L["优先完成上线结论依赖测试"]
  L --> D["保留有效速度并按需复验"]
  D --> E["1200样本稳定性"]
  E --> F["独立raw审计"]
  F --> G["上线报告与冻结基线包"]
  G --> H["同步分支并释放自有资源"]
  C -->|失败| X["保留证据并清理，修复后新建合同"]
  L -->|失败| X
  D -->|失败| X
  E -->|失败| X
  F -->|失败| X
  X --> A
```

报告随case持续更新，图中报告节点表示最终汇总。以上是完整验收流程；统一API adapter已提供，执行状态以本次合同和真实记录为准。

协议转换只在vLLM模型服务入口执行，任务分发网关使用原文件逐字节副本；架构与配置见[模型服务层协议](docs/messages-model-service.md)。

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

核心HTTP与真实客户端结果分别记账，并通过统一API adapter串联；集成方式见[API与客户端workflow](docs/api-clients-workflow.md)。模型服务层的图像／thinking与准入透传保留原实现，结果按实际部署和独立raw审计确认。

可选的[Messages速度测试](docs/messages-performance.md)使用同后端usage与原始SSE独立审计；默认completions结果继续有效，新协议需单独冻结并真实验证。

大规模文件预检默认持续观测同一命令，观测窗口到期只记事件，不重复校验或判为成功；显式等待上限仍生效。旧控制器已超时时，保留失败并核对原命令终态，完整证据可在符合要求的新合同中复用。接入方式见[预检观测恢复](docs/preflight-recovery.md)。

## 报告与证据

完整报告使用本分支自带的持续生成工具。由Agent按[报告合同与步骤](docs/continuous-reports.md)填写模板，在测试开始时启动，逐case及真实客户端任务更新：

```bash
python3 tools/serving_reports.py --config "$TASK_ROOT/contracts/report.json" --watch
```

模板为 `examples/report-day0.json`；`kseo serving-report`提供简要运行摘要。完整报告工具只读既有实测，不重复已测速度或稳定性。

以外部提供的`TASK_ROOT`保存日志、配置、原始数据和状态。`report_by_zh/`内分别维护Day0、Best同名Markdown／HTML／PDF，每完成一个case更新一次；一级仅保留`.md`、`.html`、`.pdf`，CSV、JSON、图表、截图、日志、渲染缓存和临时文件统一放入唯一`_process/`子目录。缺失或未要求的结果留空。

报告首先提供面向AI Coding平台组的[第0章“上线结论”](docs/launch-conclusion.md)，分别给出性能、能力和总体判断、逐项门槛证据、配置限流、风险及复核；技术流程通过不自动代表生产上线通过。后续章节包含测试说明、核心结论、精度测试、推理性能测试、稳定性测试、瓶颈分析和业务部署落地建议。HTML有桌面／移动章节导航；PDF有可点击目录、页码和分层书签。短诊断、历史轮与当前正式结果分别标识，局部数值检查不等于完整精度。

## 开发与同步

Python控制器只依赖标准库；模型运行环境、平台与网关依赖单独提供。提交前执行完整CPU检查和README入口检查，CPU结果不代表模型实测：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m kseo --help
PYTHONPATH=src python3 -m kseo day0 --help
PYTHONPATH=src python3 -m kseo serving-status --help
```

每次workflow代码、配置或流程说明更新后普通提交并同步本分支，禁止force。开发提交说明未完成项；真实全部验收后另行登记已验收经验及交付报告。凭据、内部地址、原始运维日志、权重不提交。详见[同步与目录约定](docs/workflow-sync-policy.md)。

## 详细步骤与数据

| 工作项 | 执行说明 | 独立核对 |
| --- | --- | --- |
| 交付合同与上线结论 | [执行步骤](docs/business-acceptance.md) | [验收口径](docs/launch-conclusion.md) |
| 模型服务与真实客户端 | [执行步骤](docs/api-clients-workflow.md) | [验收口径](docs/protocol-delivery-map.md) |
| Day0图片限流与25%降档 | [执行步骤](docs/day0-image-admission.md) | [云厂商来源及组合基线](examples/day0-image-limits.json) |
| 当前Kimi-K3／K3.1图片准入 | [用户确认策略与逐case验收](docs/day0-kimi-image-admission.md) | [约束JSON：无格式白名单、4096×4096](examples/day0-kimi-image-limits.json) |
| Day0主要阶段耗时 | [边界、分钟口径与记录步骤](docs/day0-stage-timing.md) | [记录／汇总工具](tools/day0_stage_timing.py) |
| 标准负载、阶梯与回放 | [执行步骤](docs/standard-load-audit.md) | [验收口径](docs/finite-concurrency-ladder.md) |
| 完整回放数据与独立核验 | [执行步骤](docs/replay-data-integrity.md) | [验收口径](docs/replay-report-confirmation.md) |
| 冷缓存曲线与连续扫描 | [执行步骤](docs/agentx-curve-execution.md) | [验收口径](docs/agentx-continuous-scan.md) |
| 边界、错误与恢复 | [执行步骤](docs/messages-native-boundary.md) | [验收口径](docs/native-failure-recovery.md) |
| 逐case报告与已有结果 | [执行步骤](docs/continuous-reports.md) | [验收口径](docs/measured-performance-policy.md) |
| 资源归属和清理 | [执行步骤](docs/allocation-lifecycle.md) | [验收口径](docs/preflight-recovery.md) |

完整46848条合成回放payload、独立官方tokenizer证书和清单见[回放数据](data/business-replay-target-complete-v1/README.md)；最终曲线的完整Agent DAG与原预算见[DAG数据](data/final-curve-agent-dag-v1/README.md)。源画像、合成数据、CPU数据核验、实机执行和业务验收分别记账。

饱和点测试前按模型预设最大步长，例如64先粗扫，定位区间后按32／16／8／4细化，最小步长4。每个并发只执行一轮固定1200秒冷缓存测试，不重复有效点；点内自然缓存复用如实报告。横轴为1/Q90（完整E2E秒／实际输出token），不能用P90 TPOT的倒数替代。

报告或控制中断时按[证据保留与报告恢复](docs/evidence-report-recovery.md)处理，已有有效速度与API结果保留原身份，仅补未完成工作。

流程图保留GitLab Mermaid 8.9.2已验证语法，也可[查看静态流程图](docs/diagrams/day0-workflow.svg)；[兼容性记录](docs/mermaid-8.9.2-validation.json)。

固定输入长度、不同缓存命中率与并发的速度三表，逐列遵守`docs/report-speed-columns.json`，包括原文“每GPU总吞吐（tok/s）”；不能自行改列名、顺序或单位。HTML使用左侧固定章节目录，窄屏可展开；PDF使用左侧原生分层书签目录，导出时设置`PageMode=UseOutlines`请求默认展开，并保留页内可点击目录和真实页码。阅读器自身的显示偏好可能覆盖默认面板设置。
