# KSEO 工程约定

- 用户说明、CLI 帮助、报告和经验卡优先使用中文；专业名词和代码标识保持英文。
- 禁止使用 brainstorming、planning-with-files、grilling 和 grill-me skill。
- Python 运行时仅依赖标准库，支持 Python 3.10 及以上。
- 任务合同和 Validator 独立于候选源码，不能由优化候选修改。
- synthetic、replay 与 measured 结果严格区分；禁止把示例或历史回放称为新实测收益。
- 源码、镜像、配置和负载身份必须进入实验记录。未知身份不能默认为验证通过。
- credentials 只通过环境或外部配置注入，不提交内部地址、账号、原始运维日志或模型权重。
- 提交前运行 `PYTHONPATH=src python3 -m unittest discover -s tests -v` 和 README 中的 CPU 示例。
- 不为测试启动真实模型或占用 GPU；真实运行需要明确提供 adapter 和任务合同。

- 后续Workflow按交付要求逐项落实执行步骤、冻结合同、证据、报告字段和验收状态；新交付接入business_contract_asset与独立业务验收。优先完成Day0，资源独立可用时并行Best。已有有效速度保持来源，新增要求补对应验证；技术完成、生产验收和平台审批分别记账。

- Day0先完成上线结论依赖测试。Best优化实际完整输入≤100000；1200、3小时和更长输入留最终稳定配置。最终曲线每并发一轮固定20分钟，逐点全层冷缓存；按预冻结最大步长粗扫后细化至4，禁止更小步长及重复有效点；P90 TTFT≤10s、P90 TPOT≤50ms，横轴按完整E2E/实际输出的P90再求倒数。

- 优先将可独立执行的测试用例并行分配给已就绪的空闲模型实例。上线结论用例优先。每个实例同一时刻只执行一个会影响性能、缓存或服务状态的用例，结束并核实状态后立即领取下一个可跑用例。Gateway整体轮独占其冻结拓扑。单机输入长度、缓存命中率和并发矩阵按实例分别采集、独立复算及逐case更新报告。执行边界见 docs/serving-workflows.md 的独立用例并行调度。

- 当前业务合同优先于历史经验。严格预算合同对输入加原预算超出上下文的请求返回明确拒绝。Kimi Day0 按专用合同保留完整输入，允许原生输出上限缩至剩余上下文，记录原请求及最终 usage。输入本身超限仍须拒绝，独立记录错误体。仅修改模型服务层，任务分发网关和官方 Attention/MoE 不改。

- Best优化期API也按完整输入≤100000执行；Messages使用实际服务count_tokens，完整ID含独立前缀。优化scope明确延后原生输入边界；Day0和最终稳定配置必须full scope，不能缩小原生上下文或裁剪预算。

- Day0回放合同使用 all_requests_or_deadline_v1：当前46,848条全量有终态可提前结束，或按冻结并发回放至10800秒后停止派发并排空。服务正常且审计通过时，两种情况都可判稳定性通过。报告结束条件、实际用时、覆盖及未发送清单。三小时回放的execution_completed、coverage_complete和业务验收分别记账；完整数据/父部署/full API原始证明均需冻结。采集器退出0不得直接发稳定性通过，必须有独立whole-run原生/资源与逐小时审计。

- Day0回放结束后在报告5.2节按真实后端usage统计输入／输出各16K（16384 token）分布、TTFT／TPOT区间直方表、实际／理论Token加权缓存命中率。理论命中来自目标tokenizer审计的同会话相邻成功请求前缀。统计保留本窗口发出且排空期间完成的成功请求，TPOT仅含至少2个输出token的请求。来源与公式见docs/replay-report-confirmation.md，原速度表列保持固定。

- Day0业务验收对象为整个Gateway，可挂接Instance 1…N；Gateway固定19180、Instance固定19181，同端口实例使用不同机器/网络命名空间。每次部署用日期+秒级时间+UUID独立目录隔离日志、状态、配置、mailbox与run/stage，禁止覆盖或清理其他实例。入口261/351是总并发，端到端原件计算整体时延/吞吐；全体实例均需监控及排空，不用单实例峰值乘N。README保留架构图和Gateway/Instance/两者的测试范围表。

- 新Day0合同冻结finite_samples_per_concurrency=3：有限单轮或固定缓存每case样本数固定3×入口并发（16并发48样本）；资源锁/部署前核对manifest。多轮回放/900秒稳态按原时长，1200稳定性仍1200；Best合同不变。历史有效10倍结果保持原身份，只读审计，不重标、不因新规则全量重测。

- Day0业务指定shape完整输入100000/实际输出768额外测0%/80%/95%缓存速度；Gateway总C261/351各三档，正式样本3×并发。每档全成员/共享池清空，80%/95%预热单独记账，实际命中usage独立核对；不替代900秒稳态、三小时回放或用256输出矩阵冒充。按docs/day0-standard-cache-speed.md执行。

- Kimi-K3.1新增部署遵循用户最新架构：客户端直连原生Dynamo Frontend 19180→vLLM worker，不接自研Gateway；优先复用官方示例。单独原生vLLM对照用19181；Dynamo worker的19181仅为系统/metrics端口，不当作推理API。业务验收以原生Frontend及全部worker的整体拓扑为对象；模型专用部署和参考实测集中放在docs/models目录的对应示例。单机CPU共享池使用独立provider，串行更换TP8实例时保留池；多实例并行不得重叠占用GPU。新增例见examples/single-node-kv。

- Day0新的Dynamo＋vLLM＋Mooncake路径默认显式kv模式，综合负载与worker GPU前缀缓存；原生KV事件发布、CLI与事件桥接能力预检须通过，不静默回退。least-loaded/round-robin仅作另行冻结的对照。共享池由vLLM原生connector读写，不宣称Dynamo已感知Mooncake共享池命中。配置、事件应用、真实多worker分发、跨实例KV复用和业务验收分别记录；单TP8串行切换不能替代多worker负载分发验证。

- 新增或更新的Workflow图示只对Dynamo、vLLM、Mooncake组件使用固定色；其余标题、正文、连线和图例使用黑/灰，白底，无装饰底色或渐变。组件色从用户六色色板选择，Dynamo优先#AF2E3D。规则见assets/PALETTE.md；SVG和PNG保持一致。

- 原生支持投机解码的正式部署默认开启。Kimi单机模板使用官方DSpark和真实standard rejection，冻结草稿模型revision及完整文件清单，原生能力缺失或组合测试失败时明确记账，不静默关闭或使用synthetic acceptance替代。实际接受率、输出正确性、长上下文及共享KV恢复须单独验收。

- Kimi-K3.1-Pro 沿用原生默认思考档位 `max`。Workflow 的默认档请求省略档位覆盖字段，保留原输出与思考预算。按 examples/single-node-kv/README.md 在实际交付入口核对并记录生效档位。

- Kimi单实例参数以用户指定InferenceX模型页的B300 (vLLM)聚合单机复现为重要参考，独立保存来源与SHA；不要与Dynamo vLLM多机PD点混同。真实服务参数、图文、镜像版本、草稿和共享池差异明确记账，保留图配置且不被演示脚本固定eager覆盖。当前模板为待实机验证候选，不能声称复现了原始synthetic性能。

- Kimi总预算5台八卡B300，当前可用恢复为5台；按Asia/Shanghai每天07:00–22:00目标5副本，22:00–次日07:00目标1副本设计，缩容交还4台。实际资源归属、机器身份和Ready状态到位后核验。生产退役必须将本机vLLM与CPU provider按摘流/排空/原生卸载顺序一并停止，核验自有CPU/GPU、锁页/RDMA、segment和端口释放后再交还其他用户。Frontend/发现/事件/Master驻留保留节点。允许退役KV失效并验收原生重算；单机A/B保留池仅为诊断。策略/离线计划不冒充跨机执行、就绪或资源交还证明，启动与排空提前量待实测冻结。

- Day0以第0章上线结论和当前业务验收为优先，不要求公开基准复现或另起新部署复现，不自动运行InferenceX/AgentX参考测试。参考配置与上线能力、图文、真实采样、协议、上下文或资源冲突时丢弃冲突项，记录理由并重新冻结实际候选；不能为对齐参考关闭图文（language-model-only）、裁剪预算或跳过业务验收。保留独立raw审计与已测有效结果，历史复现原件只读保留。

- 后续测试先复制templates下本Workflow的MD/HTML/PDF模板，沿用第0章及固定速度列，以MD或既有结构化原件作唯一内容源同步三件套；每case重点核对身份、样本分母、计时单位、实际输出/命中、窗口、GPU及历史可比性。未测留空，模板/渲染成功不算实测或验收通过，过程材料放report_by_zh/_process。

- 固定输入/缓存/并发结果三表列名、顺序和单位逐字按当前参考合同，末列为“每GPU总吞吐（tok/s）”；实际数值仍按真实窗口及实际GPU数归一化。HTML必须有可点击左侧目录；PDF必须有完整分层书签并设置PageMode=UseOutlines请求打开左侧目录，不能仅提供正文目录页。更新模板及持续报告渲染器后验证实际PDF元数据和跳转。

- 当前Kimi-K3／K3.1 Day0图片策略按docs/day0-kimi-image-admission.md及examples/day0-kimi-image-limits.json冻结：不设格式白名单，以Base64及原生图片解析成功为准；宽、高各15～4096像素，长短边比≤150，完整单图Data URI≤10000000字节、完整UTF-8 JSON≤64000000字节，完整输入加原输出／thinking预算不超限。此用户策略优先于历史五家云示例，不沿用JPEG／PNG、10图、16MiB、1024字符、1QPS或2160短边限制。Frontend总C261／351实测张数，有限case3×并发；失败仅下调张数25%，单图仍失败则终止。检查在vLLM模型服务层落实，不改Dynamo；worker19181仅系统／metrics。新JSON仅为交付策略，不自动安装准入、请求GPU或授予实机验收信用。每case更新第0章和MD／HTML／PDF。

- 后续Day0必须按docs/day0-stage-timing.md用tools/day0_stage_timing.py记录下载、预检、部署、API／Claude、主要业务／图片／性能／稳定性测试、审核与交付的实际起止和证据，按分钟汇总到报告1.4节并同步HTML／PDF。下载完成→第一次真实成功部署单独派生，含中间等待／失败尝试；部署结束须交付入口真实请求成功及全部成员就绪，不能只看进程／health。复用和未知下载耗时留空，不写0；失败／中断新轮次保留，进行中不伪造结束；并行、父子和跨度行不可相加。原始时间带时区，日志和汇总留TASK_ROOT，阶段耗时不替代负载窗口或上线验收。

- 2026-12-01运营负载更新：后续业务标准／稳态入口总并发261，三小时回放总并发351；Day0有限单轮／固定缓存每档3×并发为783／1053。合同、源画像回放并发及所有可路由实例按新口径冻结。历史21／52原件和有效速度保留原身份，不能重标为新负载通过；原900／10800秒、1200样本和Best最终20分钟冷缓存曲线规则继续按各自合同。

- 本分支 `best_deploy_dsv41_1214` 的 DeepSeek-V4.1-Flash-1214 单机八卡 B300 寻优执行 `docs/models/deepseek-v41-flash-1214-b300-best-deploy.md` 及 `examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/contract.json`。该模型专用 AgentX 合同优先于通用 Best 的 20 分钟冷缓存、P90 SLO、最小步长 4、固定输入上限规则；正式 900 秒、Mean TTFT≤10s/Mean TPOT≤50ms、393 轨迹、Seed 42、每配置每并发一轮有效正式样本、粗扫后整数二分。三个角色由同一 Agent 自主切换；analyst 综合日志与调研进行因果分析和候选选择，developer 执行测试，evaluator 仅离线证据审查及复算，自动推进，无人工验收等待。最终最大 SLO 达标点逐节点、分角色、全机统计 MFU。流程、合同、修复、实验经验及适用性发生变化时，立即更新 Workflow、`docs/models/deepseek-v41-flash-1214-b300-best-deploy-lessons.md` 和必要材料，按 CPU 检查后普通 Git 提交及 push 本分支，核对远端提交。Day0 模型专用分支为 `day0_deploy_dsv41_1214_single_node`。
