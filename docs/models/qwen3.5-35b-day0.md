# Qwen3.5-35B-A3B-AWQ-4bit 的 Day0 测试示例

本页汇总该模型的运行材料和历史验收。新运行按[通用 Day0 流程](../../README.md#workflow关键步骤)重新冻结模型、镜像、硬件及业务合同。模型来源与部署指南见下方 Prompt。该模型历史原生上下文为 262,144 token（含模板和原输出预算）。

| 材料 | 入口 |
| --- | --- |
| 该模型的完整业务合同示例 | [service-acceptance.json](../../examples/service-acceptance.json) |
| A800部署配置和经验 | [8卡配置](../selected-a800-practice.md)、[部署经验](../validated-deployment-lessons.md) |
| 稳态负载与并发阶梯数据 | [100000／768 稳态](../../data/day0-standard-100000-768-v1/README.md)、[有限阶梯](../../data/standard-finite-ladder-v1/README.md) |
| 上下文与图片边界用例 | [原生 Messages 边界](../../data/native-messages-boundary-v1/README.md)、[图片边界](../../data/configured-image-boundary-v1/README.md) |
| 三小时回放负载与证明 | [完整合成数据及逐请求证书](../../data/business-replay-target-complete-v1/README.md) |
| 历史业务结果和限制 | [具名状态与证据](../current-business-validation.md)、[增量API验收](../current-day0-api-validation.md)、[上线报告](../reports/day0/report.html) |
| 原生DP／EP配置验证 | [部署资格及边界](../native-dp-compatibility.md) |

## 历史实测范围

> 2026-11-29当前交付：Day0技术Workflow及交付包复现已验证，53页报告全页／导航终验与自有资源释放已完成。C21与C52业务验收均不通过；平台能力及签字留空，精度未评估。 [实测范围及限制](../current-business-validation.md)／[部署经验](../validated-deployment-lessons.md)／[选定8卡配置](../selected-a800-practice.md)。

下述既有实测保留当时冻结的拓扑、端口与样本数，不代表本次19180／19181、多Instance或3倍样本新规则已完成GPU验收。流程、图表和CPU验证的更新不改变历史业务不通过结论。

当前恢复部署的100000／768、C21／900秒实测210/210成功，Mean/P90 TTFT为29.54/40.49秒，Mean/P90 TPOT为85.03/105.99毫秒。C52回放627条中成功437、已证实上下文拒绝59、429为131，计划46848条仍有46221条未发送。两项业务结论均为“不通过”；[完整口径与未完成项](../current-business-validation.md)另行列明。历史配置结果保留在后文，126个既有TP2有效速度不重测、不改身份。

## Qwen3.5 示例 Prompt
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

## 原生上下文边界示例

给定Qwen3.5模型可使用随工具交付的[原生Messages三case合成数据配方](../../data/native-messages-boundary-v1/README.md)，包含72K来源及tokenizer摘要、确定性重建和原预算；它不携带当前模型实测信用。

## 已完成的真实验证范围

2026-11-28，同一适配器在给定Qwen3.5 AWQ模型、4张A800、TP4、官方vLLM 0.34.0的当前Day0恢复部署完成三项：完整输入262142＋实际输出2正常返回；输入262142保留原64输出预算明确400拒绝；输入262145＋原2预算明确400拒绝。后两项实际错误类型／code／request_id已重读匹配；没有裁剪输出预算。合法边界样本TTFT为18.25秒、完整耗时18.27秒，仅n=1的边界示例，不能当作C21业务速度、长文精度或SLO容量。

三项各自独立重读原HTTP/SSE、官方count_tokens、原生计数及全部4GPU／进程／60秒排空原件，均通过，并逐项取得同名MD／HTML／PDF报告确认。总计一次实际原生成功生成和两次预期超限拒绝，不称三次生成成功。两个分支的两份适配器与9个直接依赖模块均与实测源逐字节一致；[资格摘要](../validation/day0-native-messages-boundary-v1.json)保存源版本和适用范围。

本记录只证明当前Day0三项原生Messages边界；Best最终配置、完整平台能力回归、三小时／速度和平台审批分别验收。CPU测试、输入配方以及同代码经验不自动取得另一部署的模型／物理通过。

## 给定模型的具名实测

当前Day0、官方vLLM0.34.0、4张A800／TP4：C1共10／10，Mean TTFT4.45秒、Mean TPOT5.27毫秒，通过；C4共40／40，Mean TTFT11.22秒、Mean TPOT14.29毫秒，因TTFT均值未达参考线而不通过。缓存usage均0；全GPU／原生计数／进程及释放均独立核对，逐项取得实际MD／HTML／PDF确认。C2／C3未测，不宣称饱和点恰为4；既有当前C21／900秒未重测。阈值只是优化参考，不阻止Best寻找更好方案。

[实测范围](../validation/day0-finite-ladder-v1.json)保留实际源版本、两档样本及限制。本记录不转移为Best最终部署、900秒稳态、3小时或20分钟冷曲线通过。

## 历史示例的使用边界

Qwen3.5-35B只是已用于跑通Workflow的一个示例。其历史配置4图正常／5图拒绝，只属于该模型、配置、负载和部署身份；不为其他模型预设4图、不沿用其256K上下文或精度／稳定性结论。新模型若缺少图片能力、processor或原生运行时支持，先如实记录能力状态，不换成Qwen来代测或继承通过记录。

## 回放准备与独立核验的模型示例

这是数据准备流程。尚未完成46848条数据全量目标tokenizer审计和真实三小时回放，不能据此写稳定性通过。标准并发261持续负载与并发351源画像回放分开记账。

## 数据与完整会话

源画像[manifest](../../data/business-replay-v3/manifest.json)来自最近15个工作日选出的8个高峰小时，保留全部46848个请求ID、到达偏移、会话、用量、原输出预算和thinking字段。原始正文/HTTP内容没有采集，目标payload使用KSEO72K合成；源用量和缓存提示不能冒充Qwen实际usage或缓存命中。

缺失正用量按完整源会话的正数中位数填补，会话无正数时使用全局正数中位数；每次填补及最小模板开销调整显式记录。原max_tokens及numeric thinking预算保留，超出256K的请求也保留并标记预期上下文拒绝，不截断输入或缩小预算。未知原输出预算使用原生剩余上下文，且不降低numeric thinking预算。原错误元数据保留；不会声称合成数据重现了源错误原因。目标不支持的effort值保留在源画像中并标记未转发，不能把该转换称完全等价的原始内容回放。

新[完整会话子集](../../data/business-replay-target-pilot-v2/manifest.json)包含预先选定的6个完整会话、9条实际合成payload，已逐条用官方Qwen tokenizer核对长度、完整token ID摘要、原预算、thinking和前后请求LCP。保留原始全局ordinal，不改成全量数据。旧9条边界试样的会话填补仅依据被抽中的会话成员，不能替代全量会话口径；全量数据必须独立逐条审计，子集通过不作该项通过。

## 生成与索引

在外部冻结的官方Transformers/tokenizers CPU环境运行，不启动模型推理或使用GPU；workflow核心Python模块仅用标准库。准备[生成配置](../../examples/replay-generation-config.json)，替换全部绝对路径，输出和日志放任务目录。固定配置、源文件、模型tokenizer、代码及环境身份后执行：

```bash
"$TOKENIZER_PYTHON" examples/adapters/serving_prepare_replay_payloads.py --config /absolute/task_root/generation.json --workers 16
```

生成器按会话串行、会话之间并行，全部46848条完成后才输出manifest及gzip shards。生成中间SQLite保留，观察原进程至实际终态；观测超时不能触发重启。payload保存实际完整输入与目标token摘要，但其中tokenizer_verified来自生成器，不能替代独立审计。

manifest完成后建立可重建索引：

```bash
PYTHONPATH=src python3 -m kseo.serving_replay_index --dataset-manifest /absolute/task_root/replay_payloads_v1/manifest.json --source-manifest data/business-replay-v3/manifest.json --out /absolute/task_root/replay_index_v1
```

逐shard核对SHA、字节数、请求数；逐行核对全部源ID、ordinal、源画像、payload SHA及原预算。SQLite保留完整原始行的压缩字节、session、到达时间与所有摘要，不能只保留统计值或截断正文。索引收据明确写tokenizer审计pending，不表示该项通过。失败目录保留，禁止覆盖。

## 独立全量tokenizer审计

```bash
"$TOKENIZER_PYTHON" examples/adapters/serving_audit_replay_tokenizer.py --source /absolute/workflow --dataset-manifest /absolute/task_root/replay_payloads_v1/manifest.json --source-manifest /absolute/workflow/data/business-replay-v3/manifest.json --index-directory /absolute/task_root/replay_index_v1 --model /absolute/model --workers 16 --out /absolute/task_root/replay_audit_v1
```

审计器不导入生成器或索引器。首先逐行重读全部源画像、shards及SQLite原始字节，再按完整会话重新套官方模板并tokenize；独立计算填补、原预算、thinking、effort和LCP。每个worker只保留当前会话上一次token序列，避免把所有会话大输入常驻内存。仅在全部请求、所有token摘要与预算均一致，且审计前后文件和代码身份未变时输出dataset_audit.json与逐请求证明。不得手改源manifest中的pending字段冒充独立通过。

这些入口当前针对Qwen3.5 AWQ、262144原生上下文及本schema；换模型需冻结新的模板、预算与上下文合同。通过后仍须接入10800秒、并发351真实SSE回放执行器、逐小时成功率、原生计数和独立资源审计；数据索引或CPU审计不提供模型性能/稳定性信用。当前源画像回放[采集入口](../replay-load.md)已接入，完整whole-run业务收据尚待补齐。

## 最终TPGS曲线数据

[指定trace全量画像](../../data/final-curve-source-profile-v1/manifest.json)冻结393 traces、98827个模型请求及文件SHA。输入是每块64的局部hash序列，没有原始正文；不能把源in当Qwen实际token数。源输入加记录输出超过262144的有29832条；42条记录输出小于2。目标合成、实际模板核对、会话/子agent拓扑及不支持范围需明确保留，不允许通过max-isl丢请求或max-osl缩预算来伪造全量覆盖。

该画像不是最终曲线结果。最佳配置稳定后再按原[曲线合同](../tpgs-final-curve.md)执行，每点固定20分钟、全层冷缓存、一个有效点一轮，粗到细最小步长4。

SQLite索引的只读校验、执行前数据绑定和官方tokenizer adapter均在成功／异常路径显式关闭连接；写入测试也显式关闭。SQLite连接的事务context不等于关闭连接，NFS上保留打开句柄会让临时目录清理失败。此修复不改变数据、预算、统计或独立验收门槛，已冻结运行的旧审计源码保持原样。

完整目标payload现已交付data/business-replay-target-complete-v1，原manifest保留独立审计pending；238分片覆盖46848条，独立全量证书及逐请求证明已另行附加并通过46848条（仅CPU数据完整性，不是3小时模型实测）。旧9条pilot仍只证明原选择范围，不扩充其信用。

Best最终曲线的全部393条匿名源trace已在data/final-curve-source-frozen-v1交付，98827请求、1697显式子Agent标记，独立源SHA／层级位置元数据核验通过。Qwen目标tokenizer、预算与完整拓扑映射另行验证；源预算画像不是最终可支持子集选择，不裁剪后宣称完整覆盖。

## Messages 与 Completions 协议速度对照

模型服务入口使用 `service_role=model_service` 和 `messages_model_profile=qwen3_5_native_v1`。该profile将图像与Read工具返回的图像保留为原始字节并转换成官方 `image_url`；inline system按相对次序合并到首条system。adaptive／enabled启用原生thinking，disabled关闭，显式预算映射到 `thinking_token_budget`，effort透传到 `reasoning_effort`。此配置仅支持keep-all上下文语义。通用边界见[模型服务层协议](../messages-model-service.md)。

`examples/adapters/serving_prepare_messages_data.py` 在模型官方运行环境中使用其 tokenizer 和聊天模板，从基础材料生成 Messages/completions 配对输入。控制器仍仅依赖 Python 标准库；此预处理适配器使用该模型原有 Transformers 环境。模板显式 `return_dict=False`，避免把新版 Transformers 返回对象的字段数当成 token 数。

```bash
<model_python> examples/adapters/serving_prepare_messages_data.py --model <model_path> --source <base_fixture.json> --out <task_root>/data/protocol-pairs --requests 16
```

当前适配器针对已给定 Qwen3.5 模型的原生 Messages profile 与 `qwen35-awq` 服务别名，生成64K／128K、0%／80%／95%、并发8的诊断输入。每条配对请求的实际模板 token 完全相同，输出请求上限256；共享前缀按实际 token 核对，0%正文保留短固定协议框架。生成的数据是 synthetic workload，只有服务运行产生的原始 HTTP 结果才属于 measured。

按[通用协议对照步骤](../messages-performance.md#同输入协议对照)分别冻结两路及实测。

## 图片张数边界实测

2026-11-28，Day0的官方vLLM0.34.0、4张A800／TP4恢复部署：四图请求完整输入336、实际输出25，返回正确颜色JSON；五图请求明确400拒绝，原生tokenizer同时明确“最多4张”。两项均独立核对原HTTP／SSE、实际usage或拒绝信息、原生计数及全部4GPU／进程／请求释放，并逐项更新三格式报告。

四图只发送一次。最初只读审计遇到文件路径类型错误，原异常和当时报告保留；修正后仅重读同一次原件，不新增生成请求。五图另发送一次，为预期拒绝，不能称两次生成成功。

[资格摘要](../validation/day0-configured-images-v1.json)记录源码、工具、样本与适用范围；[图片及原请求配方](../../data/configured-image-boundary-v1/README.md)可供当前部署重建。本记录不含300图、全面视觉精度、Best最终部署或平台生产批准。

本轮图片测试的原输出预算为512，thinking关闭。

## 历史补充API验收

以下描述保留历史Qwen已执行的补充API路径；新Day0直接在当前交付服务补齐API与真实客户端验收，不要求为该脚本重新部署或跑代表性能复现。原有11项检查没有直接覆盖实际模型的命名工具往返和负载中两条metrics别名，不能单凭11个flag宣布这些要求通过。`examples/adapters/serving_validate_final_api.py`等待正式轮完成后取得同一资源锁，按父合同的冻结源码／平台配置创建新部署，重新验收原有API和一个合法case，再执行真实tool_use／tool_result、reasoning／content、双metrics在空闲／负载／排空三阶段的检查；语义和HTTP标签／类型／单位分别从raw独立审计。完成后清理自有部署，父运行证据不变。

```bash
cp examples/serving_api_supplement_requirements.json \
  "$TASK_ROOT/contracts/api-supplementary-requirements.json"
python3 examples/adapters/serving_validate_final_api.py \
  --task-root "$TASK_ROOT" --parent-run "$TASK_ROOT/runs/day0" \
  --platform "$TASK_ROOT/contracts/day0/platform.json" \
  --requirements "$TASK_ROOT/contracts/api-supplementary-requirements.json" \
  --name day0-final-api
```

`--platform`必须是父合同中的冻结资产。BSEO使用`search_selection.json`选中的平台配置和自己的父运行，不能沿用Day0的API地址。可选`--controller-receipt`绑定父CLI的PID与start_ticks；外部调度也应确保父CLI退出后再运行。结果在独立运行的`report.json`，历史该轮的完整验收同时核对正式轮COMPLETED、独立raw审计／复现和补充API COMPLETED；新Day0不沿用复现要求。失败保留原记录，修复后新建名称，不覆盖旧运行。

补充协议的输入为既有API合同中的model、短payload文件和与正式性能输入互斥的load_probe_prefix_ids。工具schema、生成负载和实际请求均进入原始证据；完整模型精度仍未评测。三个采集／审计脚本只用Python标准库，可单独用于重算已有raw。


## Messages兼容性修复

对于实际生成完整工具调用但后端以自然stop结束的响应，兼容层依据真实tool block返回`tool_use`；达到输出上限仍返回`max_tokens`。补充思考测试提供4096 token预算，独立检查实际thinking与正文，不能将截断思考当作通过。接口或打包修正后保留用户认可的有效速度，按新服务实际身份补验API、必要代表case和稳定性；历史失败保留，结果以最终报告为准。


本模型已完成技术验收、干净安装包复验和逐页报告检查，报告与分版本范围见[上线报告](../reports/day0/report.html)。实际Claude客户端五类全部通过。新增API要求不作废已有速度，不跨版本混合均值。
