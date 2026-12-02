# DSEO／BSEO 上线工作流

新增入口使用显式 `serving_v1` 合同，运行模式为 `measured`。DSEO负责单机上线，BSEO接收已独立验收的DSEO基线，研究、实测并比较部署候选。原有 `kseo run` 的精度门禁保持不变；本profile记录 `accuracy_status=not_evaluated`。

复现外部 benchmark、分析瓶颈并在正确性通过后优化单机延迟时，使用 [`single_node_latency_v1` 合同](single-node-latency.md)。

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

`kseo.serving_platform`提供已明确归属的AIHub分配的preflight、部署、暂停后的健康与身份核验、重新部署复现以及清理。计算服务通过 `kseo.serving_allocation` 的argv队列启动，日志保留于任务目录。清理只处理当前运行登记的服务；保留平台分配必须显式配置并说明后续交接原因。

一次GPU释放查询仅证明对应provider节点的资源状态，返回实际查询的GPU身份；涉及多个节点时，每个provider分别查询，不能把一台机器的空闲结果计为整个跨节点资源池已释放。

`kseo.serving_api`提供双metrics、Messages兼容和全局请求／token admission。缓存计数来自后端实际usage。已知零值和未知值区分处理，缓存语义需显式选择profile。完整上下文计数和原始输出预算校验先于reservation；越界明确拒绝，合法预算不裁剪。取消与断连关闭上游后释放额度。详见[预算门禁](output-budget.md)。

缓存合同区分两种后端：`vllm_automatic_prefix_cache_v1`适用于没有独立creation计数的已核验旧运行时，`prompt=input+read`，creation为该合同下的0；`vllm_prefix_creation_v1`使用原生`created_cache_tokens`，`prompt=input+creation+read`，三段互斥。新合同的未知creation会报错，不能填0。Messages非流式响应与流式最终累计usage同时保留`kseo_backend_usage`和`kseo_cache_profile`，便于独立重算；OpenAI原生Completions保持其原生usage，不强行补造它未提供的creation计数。

P/D的用户缓存read取P侧。creation计入P侧实际写入；只有P输入少最后一个token时，才另计D对该独立尾token的真实创建，D接收的整段KV不算用户新增缓存写入。原始P/D计数另行保留，防止重复计数。

`kseo.serving_acceptance`记录真实HTTP响应，验收缓存冷／热／控制、流式和非流式Messages、metrics增量、Running／Waiting、上下文、两类额度、取消和错误传播。独立审计从原始响应重算，不能用developer提供的PASS字段替代。

完整交付还要运行补充API evaluator。原有11项检查没有直接覆盖实际模型的命名工具往返和负载中两条metrics别名，不能单凭11个flag宣布这些要求通过。`examples/adapters/serving_validate_final_api.py`等待正式轮完成后取得同一资源锁，按父合同的冻结源码／平台配置创建新部署，重新验收原有API和一个合法case，再执行真实tool_use／tool_result、reasoning／content、双metrics在空闲／负载／排空三阶段的检查；语义和HTTP标签／类型／单位分别从raw独立审计。完成后清理自有部署，父运行证据不变。

```bash
cp examples/serving_api_supplement_requirements.json \
  "$TASK_ROOT/contracts/api-supplementary-requirements.json"
python3 examples/adapters/serving_validate_final_api.py \
  --task-root "$TASK_ROOT" --parent-run "$TASK_ROOT/runs/day0" \
  --platform "$TASK_ROOT/contracts/day0/platform.json" \
  --requirements "$TASK_ROOT/contracts/api-supplementary-requirements.json" \
  --name day0-final-api
```

`--platform`必须是父合同中的冻结资产。BSEO使用`search_selection.json`选中的平台配置和自己的父运行，不能沿用Day0的API地址。可选`--controller-receipt`绑定父CLI的PID与start_ticks；外部调度也应确保父CLI退出后再运行。结果在独立运行的`report.json`，完整验收须同时满足正式轮COMPLETED、独立raw审计／复现通过及补充API COMPLETED。失败保留原记录，修复后新建名称，不覆盖旧运行。

补充协议的输入为既有API合同中的model、短payload文件和与正式性能输入互斥的load_probe_prefix_ids。工具schema、生成负载和实际请求均进入原始证据；完整模型精度仍未评测。三个采集／审计脚本只用Python标准库，可单独用于重算已有raw。

性能使用closed-loop流式测量，持续落盘逐请求原始记录。TTFT包含首个有效reasoning／content／tool输出；TPOT按实际输出token数归一化首尾输出时间；chunk间隔不作为ITL。Mean和线性插值P90均保留。可选TTFT／TPOT参考线不参与硬门禁或Pareto选择，没有阈值也可比较候选。总时间、GPU小时和候选数量均无隐式上限；独立步骤与网络请求仍有用于识别故障的超时。

在运行目录创建 `pause.request` 后，控制器在case边界暂停。移除文件后用 `serving-resume` 恢复；必须确认原部署仍在运行且身份一致。中断attempt和失败轮保留，失败轮不能通过重试覆盖变为PASS；修复后建立新正式运行。需要释放占用时使用 `serving-cleanup`。

模型环境中的数据adapter位于 `examples/adapters/`，它们可使用该模型的实际tokenizer。核心控制器仅使用Python标准库。显式token prompt采用实际chat template包裹正文，并保留默认thinking前缀；不重新解释历史模型的token计数。所有设计行、能力边界、来源、种子和摘要都进入manifest。

`examples/adapters/serving_gateway_8th.py`为本轮实际使用的8th网关适配源码的等字节副本，依赖可选的httpx和PyYAML；平台地址、后端及端口由外部`--task-root`配置提供。该可选服务不增加KSEO核心的运行依赖。

单机MP启动若在共享NFS的FileStore锁处等待，可评估可选的`serving_tcp_bootstrap.TcpBootstrapExecutor`。它复用原生MP执行器，只将初始化握手改为loopback TCPStore，结束初始化后恢复原生模块hook；不修改已安装的vLLM文件。该adapter显式拒绝多机配置，需先按目标vLLM版本验证CLI、API和局部数值，再纳入部署合同；CPU stub检查不能证明模型可用。

CPU单测和README示例用于协议与恢复验证，不能证明真实模型上线。完整交付还需在真实资源上完成两阶段性能、各1200稳定性、独立复现、恢复演练及指定经验分支交付。


## BSEO 搜索合同与最终配置

`search_contract`与`baseline_bundle`本身也是父合同的冻结资产。候选配置以文件和SHA256列入`candidates`；每个配置给出实际活动GPU、归属ledger、启动argv与清理方法。父合同锁定整个实验资源池，测量分母采用该候选的真实活动GPU数，另行记录分配GPU数。每次清理检查整个已锁定池的计算进程。

`kseo.serving_search`按轮转顺序对baseline与候选重新部署，在`representative_cases`上执行至少`repeat_groups=3`组成对重复。64K与128K都必须覆盖。每轮保留全部raw、输出、后端metrics、GPU采样和模型日志；失败trial不覆盖。聚合字段是各轮同名指标的算术平均，例如“各轮P90的平均”，不是混合样本的P90。独立进程从全部raw复算，伪造均值或缺失重复组会被拒绝。

每个候选的每轮实际计时部署在性能前执行完整11项API门禁，并保存该轮API合同快照、部署／候选／group身份和全部HTTP证据SHA256。局部oracle后的新部署同样执行API，不只引用历史兼容性probe。API使用与性能输入互斥的前缀，不预热正式case。独立搜索审计重算每轮API raw并核对冻结配置；API失败的轮次不会开始性能计时。真实measured搜索禁止将`require_candidate_api`设为false，CPU synthetic统计fixture才可单独关闭。

BSEO的搜索及后续生命周期adapter可统一指向`python3 -m kseo.serving_search --config <frozen_search_contract>`，由`KSEO_SERVING_STAGE`分派。最终`api`阶段读取选中候选的API合同，核对实际部署的候选ID、配置SHA与入口，再将HTTP原始证据直接写入父运行的`steps/api`供独立审计；不得固定使用baseline的API地址。已有API证据不会被静默覆盖重试。

搜索输出逐场景Pareto推荐，不设置跨场景权重。需要选出一套做最终全量验收时，冻结单场景规则，例如`final_selection={"case_id":"i131072-p0-c8","metric":"ttft_p90","direction":"min"}`。该配置仅是本次完整验证对象，不能宣称对所有流量都最优；其他Pareto选择及其权衡保留在报告中。TTFT／TPOT参考线不参与筛选。

整体搜索没有超时上限，生命周期和单次请求仍有故障超时。搜索在trial边界响应`pause.request`，恢复时保留已完成trial及前次adapter日志；正式最终性能测试在case边界暂停。

真实搜索完成当前批次测量后，在`post_measurement_review`边界自动暂停，写出`search_terminal_review_request.json`。执行者必须结合实际瓶颈、失败、资源效率和研究材料复盘高价值方向，生成`search_terminal_review.json`；这属于实验复盘，无需用户另行批准。复盘用`identity`和`measurements_sha256`绑定本次全部候选／trial证据，须包含`kind=measured_review`、`decision=accept_cohort`、非空`rationale`／`directions`及空的`unresolved_high_value`。仍有值得验证的方向时保持暂停，另建冻结扩展实验，不能仅为结束流程清空未解决项。既有测量不因等待复盘而重跑；有效复盘后使用`serving-resume`完成选择与后续全量验证。缺失、过期或不匹配的复盘不能产生最终选择，独立验收会重算其绑定摘要。

PD／KV共享／kernel候选必须提供冻结的局部oracle与raw证据。`kseo.serving_pd`支持NIXL的完整P/D传输描述符，合并usage时使用P侧真实APC读取，保留D侧传输读取计数作为单独证据；D收到全部KV不能自动计为用户前缀命中。P/D服务与未分离对照仍从同一外部路由网关进入，协调与转移开销均进入端到端计时。


## 路由证据与部署收据

BSEO最终性能／TPGS测量在每点前调用必需的`cache_start` adapter，重启全部自有易失缓存后端组并独立确认空KV。每点独立epoch和原始证据绑定正式请求，禁止跨并发继承缓存；[接入及边界](tpgs-cold-start.md)。此规则优先于参考材料的跨批次不flush旧约定，既有有效速度按原口径保留。

`tools/serving_audit_routes.py`按当前部署ID、完整runtime和运行身份核对生命周期收据，唯一定位`deploy`或`benchmark_deploy`中的原始网关日志，再按正式请求ID关联。无局部oracle的候选直接使用初部署；有oracle的候选使用验证后同配置新部署。缺失、身份不符或冲突收据保持失败，不按文件存在猜测。每次审计保留新的输出和收据SHA，旧记录及原始速度保持原身份；此工具只读证据，不修改网关或重新发送模型请求。


## 业务交付阶段

新交付按[完整验收要求](business-acceptance.md)冻结业务合同。serving_v1旧合同只记录技术验证；新增business_contract_asset引用assets中的业务JSON路径与SHA256，且必须提供business_acceptance adapter。新Day0须另提供`launch_conclusion_tests` adapter，在API通过后、剩余benchmark/stability前先采集上线结论依赖测试证据。Best不在优化中提前执行该阶段。完整业务审计仍在benchmark/stability后调用business_acceptance，并注入KSEO_BUSINESS_CONTRACT及KSEO_SERVICE_ENDPOINT；阶段结果保留常规kind=measured、identity、passed（执行有效性）及bundle相对路径。

bundle使用service_acceptance_evidence_v1、contract_sha256（规范JSON摘要）、固定交付identity及areas。每个area引用evaluator出具的收据path/sha256，收据含role=evaluator、kind=measured、相同identity、status及原始附件evidence。标准负载与回放还引用requests逐请求JSONL（字段见serving_business.py），记录load_window_seconds、concurrency_target_verified、monitoring_covered；回放含oom/process_restarts/hangs/leaks、source_manifest_verified、all_trace_requests_accounted。未知、未测保留证据不足，adapter执行有效不等于production_verdict通过。审计器会从raw重算长度/均值/分位/TPOT/成功率/缓存/并发/每小时统计，检查独立收据与身份；协议语义、资源、回归仍需外部冻结evaluator实际检查原证据，不能仅填写通过。

协议收据cases须覆盖合同全部清单；能力收据需平台冻结合同和两个评测集。缺失area默认业务证据不足，不修改既有技术accepted。原始请求不得重试覆盖，失败修复用新合同/轮次；本模块不替平台签署上线审批。使用python3 -m kseo.serving_business --contract <contract> --bundle <bundle> --identity <parent-deployment-identity> --out <audit>可独立复核。完整业务结论由报告第0章和平台复核共同交付。

业务bundle和逐请求记录必须与父Workflow当前deploy步骤的部署ID、模型revision、源码、镜像、有效配置和GPU身份一致；不能借用另一部署的结果。独立CLI须另传--identity，由父部署记录提供，不由候选bundle自证。

## 优化归档进入最终部署

优化合同保持≤100000输入，全部trial完成并归属清理后，通过[final_handoff_asset](final-handoff.md)由独立子进程复算原归档，建立新的full最终合同。单配置`final_validation`只调度生命周期，不重新搜索；原测量身份与当前部署分列。用户已接受历史完整速度时，另冻结[final_benchmark_scope_asset](measured-performance-policy.md#显式最终速度合同)，独立重算旧矩阵、另做当前64K/128K×三类前缀代表复验；缺省仍跑全部合法case。full API、真实Claude五类、1200、三小时和最终冷曲线由新部署完成。
