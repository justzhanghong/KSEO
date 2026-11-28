<p align="center">
  <img src="assets/dseo-logo.png" alt="DSEO LOGO" width="560" />
</p>

# DSEO：Day0模型服务上线工具

Day-zero Serving Enablement Orchestrator，面向新模型的部署、服务验收、性能测试和稳定性验证。给定模型、官方recipe、资源及外部任务合同，完成可追溯的上线流程。

> 2026-11-28当前交付：恢复部署已完成full核心API11、真实Claude五类及原生Messages／图片边界验证；C21和C52业务验收均不通过。1200保留同源码配置的显式等价证据；独立全流程复现、最终附件和清理尚待完成。[查看当前验证及限制](docs/current-business-validation.md)。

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
  - 从 AIHub 账号有权访问的所有集群中选择一台可用的八卡 A800 机器，实际用卡数与 TP 配置由部署预检确定。
  - AIHub 地址：<aihub_url>；使用文档：<aihub_docs_path>。
  - AIHub token：<aihub_token_file>，或使用外部账号密码文件 <aihub_credentials_file>；创建镜像或任务时填齐必选项。
  - 服务器权限：<server_credentials_file>；GitLab 执行用户：<authorized_user>，已授权访问、管理分支及推送。
  - Claude Code：使用该授权本机用户的可执行文件副本，隔离配置，并核对版本与 SHA256。
  - 凭据仅在运行时从外部文件读取，不写入仓库、镜像、报告或日志。

- 部署目标与约束：
  - 按官方 recipe 跑通单机上线流程，尽量不做模型适配，不改官方 Attention、MoE 等核心算子。
  - 使用官方支持的 Triton、并行方式与 connector，保留后续 PD 分离和 KV 池部署能力。
  - 本模型最大上下文为 262144 token，包含消息模板、正文与输出；1K=1024 token。超限场景明确记为不支持，不缩短输入伪装通过。
  - 如需网关，使用给定的原样网关 <gateway_source_dir>；不修改任务分发网关，HTTP 协议转换放在模型服务层。
  - 不限制总执行时间；完整精度可后续补充，记录 accuracy_status=not_evaluated，不沿用 KSEO 主分支的默认精度门槛。

- 必须完成的验证：
  - 实际验收 /metrics、/v1/metrics、/v1/messages，覆盖流式与非流式、工具往返、缓存命中信息、TTFT/ITL/TPOT、上下文、准入、取消与错误传播。
  - 用 Claude Code 副本真实发送纯文本、图文、工具调用、缓存复用、流式五类简单任务；独立核对答案、工具轨迹、缓存 usage 与完整 SSE。
  - 速度测试：输入 1K/8K/32K/64K/96K/128K/256K，前缀目标 0%/80%/95%，并发 1/2/4/8/16/32/48；每个合法 case 为 10×并发请求，固定输出 256 token。
  - 重点分析 64K、128K，按请求分别统计 Mean/P90 TTFT 与 TPOT，记录实际缓存读取和吞吐，不把 SSE 事件数当 token 数。
  - TTFT Mean/P90≤10s、TPOT Mean/P90≤50ms 仅作参考，不用参考线代替技术验收或停止依据。
  - 可用 KSEO 的 72K 基础材料合成数据；使用本模型实际 tokenizer/模板重新核对长度及共享前缀，不继承历史 token 计数。
  - 保留原始max_tokens与数值thinking预算；完整输入加原预算越界时明确400，不缩短预算，并保留原始错误体与admission证据。
  - 同一交付配置完成 1200 个互异样本的稳定性测试，保留每条请求和服务异常记录。
  - 按 docs/business-acceptance.md 完成100000/768、并发21、至少15分钟稳态，输入分桶和并发阶梯；从外部MongoDB最近15工作日挑请求最多8小时，冻结数据并以并发52回放至少3小时；保留背压和未发送数。
  - 补齐thinking、usage、停止原因、取消、错误、256K边界与图片上限；平台冻结能力集后完成同模型参考/候选回归，否则生产结论保持证据不足。
  - 独立 Validator 从 raw 复算，完成新部署的 API 与代表性能 case 复现，以及受控暂停/恢复演练。
  - 用户已确认有效的既有速度结果继续使用，标明实际版本；新增 API 或客户端要求只做必要代表复验，不触发全量重跑。

- 产物与持续同步：
  - 所有日志、中间结果、数据、缓存与状态写入 <task_root>，开始时解析为固定绝对路径。
  - 每完成一个测试 case，更新 <task_root>/report_by_zh/ 下同一份 Day0 Markdown、HTML、PDF 测试报告。
  - 报告目录一级只保留 html/pdf/md，其余材料统一放入 _process/；未要求或未测项目留空。
  - 报告第0章为面向AI Coding平台组的“上线结论”，按冻结业务合同逐项填写性能与能力门槛、上一版本对比、证据和适用范围；缺失数值留空，证据不足不能判生产上线通过。其后包括环境、方法、速度、API/Claude、稳定性、限制及建议；HTML 有章节导航，PDF 有可点击目录、真实页码和书签。
  - 每次 workflow 更新，完成 CPU 检查及 Mermaid 8.9.2 实际解析/渲染后，普通提交并 push 到 day0_deploy，禁止 force。
  - 交付可复现部署包、配置、原始证据索引和可供 BSEO 使用的冻结基线；仅在真实验证完成后登记已验收经验，并按归属释放本任务资源。
```

## 服务交付验收（后续Workflow通用规则）

本工具按[完整交付要求](docs/business-acceptance.md)逐项执行，覆盖02资料的配置、总体性能、分桶、并发阶梯、3小时回放、完整协议/上下文/图片边界、平台能力回归、附件和上线后观测。第0章面向AI Coding平台组，分别给出性能、能力和总体结论。后续Workflow也沿用这套原则，未知项保持证据不足。

本次Qwen原生最大256K（262144，含模板、输入和输出），不支持1M；标准测试输入**100000**、输出**768**、并发**21**稳态至少15分钟；3小时回放并发**52**。回放数据从外部MongoDB最近15个工作日选请求最多的8个小时冻结；收集或合成数据及其manifest/生成器随分支更新，准确标注数据类型，用Qwen tokenizer重新核对。1200样本与3小时回放分别验收，已有速度不重跑。300图能力按实际配置和测试结果声明。

2026-11-27当前TP4服务的核心API11、真实Claude五类及补充API均完成独立验收，并发4有限阶梯也已补测；[实测范围、版本及未完成项](docs/current-day0-api-validation.md)。API通过不代表完整业务上线通过。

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

流程为：预检与模型校验 → 官方方式部署 → API及真实客户端验收 → 优先完成上线结论依赖测试（标准负载、分桶/阶梯、3小时回放、协议及能力边界）→ 剩余性能矩阵 → 1200互异样本稳定性 → 完整业务独立审计与新部署复现 → 上线结论与部署包。优先官方vLLM、Triton及原生connector，尽量不改Attention/MoE核心算子。

性能覆盖不同输入长度、缓存前缀与并发；重点64K、128K，分别记录Mean／P90 TTFT和TPOT。输入超出原生上下文时明确不支持，不缩短输入伪装完成。TTFT 10s、TPOT 50ms在优化搜索中仅供参考，不决定搜索终止；业务上线另按冻结交付合同判定。完整精度可后续补充，平台能力证据不足时不能声明生产验收通过。

在运行目录创建`pause.request`后于case边界暂停；确认原服务身份与健康后移除文件并执行`kseo serving-resume <run_dir>`。`kseo serving-cleanup <run_dir>`仅清理该运行登记的服务。失败与中断记录保留，修复后使用新合同／新轮次。

交付可由BSEO读取的冻结基线包；当前演练不追溯宣称已经证明历史开源日当天上线。

## Workflow关键步骤

| 步骤 | 执行动作 | 可核对产物 |
| --- | --- | --- |
| 1. 冻结输入与预检 | 校验模型文件／revision、官方recipe、源码／镜像、GPU归属、测试负载和权限引用 | 任务合同、文件清单、环境与资源记录 |
| 2. 官方方式部署 | 启动模型、统一网关和Messages服务；图文任务启用官方视觉路径 | 部署ID、有效配置、健康与模型身份 |
| 3. API与客户端验收 | 验收双metrics、Messages、缓存及计时；Claude Code副本真实验证文本、图文、工具、缓存和流式 | HTTP／SSE原始记录、客户端与工具轨迹、逐项结论 |
| 4. 上线结论依赖测试 | 先完成100000/768、C21稳态、分桶/阶梯、C52三小时、完整协议及上下文/图片边界，核对平台能力证据状态 | 第0章逐项证据与性能/能力结论；缺失项不能判通过 |
| 5. 速度测试 | 保留用户确认有效的既有完整速度矩阵，必要时补测代表case，重点64K／128K | 逐请求raw、Mean／P90 TTFT和TPOT、吞吐与命中 |
| 6. 稳定性测试 | 同一配置处理1200个互异样本，检查失败、超时及服务异常 | 样本清单、1200分母、成功／失败和服务状态 |
| 7. 独立复核与复现 | 从raw重算，核对同一身份，再以新部署复现关键请求与API | 独立审计、复现结果及清理记录 |
| 8. 报告与部署包 | 每个已完成case更新报告，汇总上线结论和冻结基线包 | Markdown／HTML／PDF、机器可读结果、复现入口 |
| 9. 同步与释放 | 开发更新持续push，最终验收后登记经验；释放本任务服务与资源 | 远端commit、经验状态、资源释放证明 |

```mermaid
graph TD
  A["冻结输入与预检"] --> B["官方部署模型与服务"]
  B --> C{"API与Claude Code五类验收"}
  C -->|通过| L["优先完成上线结论依赖测试"]
  L --> D["保留有效速度并按需复验"]
  D --> E["1200样本稳定性"]
  E --> F["独立raw审计与新部署复现"]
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

本轮[已有速度结果使用规则](docs/measured-performance-policy.md)：126个合法case、19,980条已测请求继续有效；新增API要求不触发全量重跑，最终服务按需做代表性复验。结果保留原实际版本，API与Claude验收分别完成。

流程图按GitLab使用的Mermaid 8.9.2实测兼容；[查看静态流程图](docs/diagrams/day0-workflow.svg)或[兼容性记录](docs/mermaid-8.9.2-validation.json)。

统一API adapter可在服务运行期间自动完成核心HTTP、真实Claude五类、补充语义/schema并绑定当前部署；[配置与调用](docs/api-clients-workflow.md)。

## 本次实测报告

[上线测试报告](docs/reports/day0/report.html) · [PDF](docs/reports/day0/report.pdf) · [Markdown](docs/reports/day0/report.md) · [验收摘要](docs/reports/day0/summary.json)。两类运行配置分别列明，不把历史TP2全矩阵称为TP4新测速度。历史模型未证明新发布当天上线SLA；精度和B300留待后续。

检索[本次独立经验](docs/day0-experience.json)：

```bash
PYTHONPATH=src python3 -m kseo knowledge --context docs/day0-context.json --extra docs/day0-experience.json --limit 20
```

已收集并随本分支交付[46,848条回放源画像](data/business-replay-v1/README.md)及15工作日/8高峰小时排名、manifest；Qwen完整payload已独立核验；Day0真实C52回放已有不通过记录，Best最终回放按本次选定部署另行验收，不能转移身份。

回放源画像已补充输出预算与思考模式，见[数据说明](data/business-replay-v3/README.md)；尚不表示目标数据生成或三小时GPU回放完成。

2026-11-27新增交付标准实测：官方vLLM 0.34.0、TP4/4张A800、完整输入100000、输出768、并发21，稳态900秒，210/210请求成功且长度正确，实际缓存读取为0。Mean/P90 TTFT为32.30/47.76秒，Mean/P90 TPOT为80.74/105.44毫秒；该配置此负载的性能结论为“不通过”。这不撤销旧技术验收或126个TP2有效速度case，不代表1200样本或三小时回放已经补测。详见[增量标准负载证据摘要](docs/reports/day0/standard-load-20261127.json)。

回放数据生成、可重建索引与独立全量tokenizer审计见[数据流程](docs/replay-data-integrity.md)。已附6个完整会话/9条目标payload的独立CPU审计和最终曲线指定trace的全量源画像；完整46848条及3小时实机回放尚未验收。

三小时回放按[逐小时验收口径](docs/business-acceptance.md#回放逐小时成功率和上下文拒绝)核对最差小时及冻结成功率分母；上下文豁免必须有真实typed错误体和完整预算超限证明，普通400不豁免。

源画像[回放采集入口](docs/replay-load.md)已接入完整数据证明、父部署/API绑定、到达及会话调度和SSE原始材料；真实模式固定52/10800。执行完成与覆盖/业务通过分别记账；Day0完整三小时执行与独立whole-run收据已形成，不通过结果保持；Best最终回放按实际部署另验。

完整46848条目标合成payload（238分片）已随分支交付：[数据及当前独立审计状态](data/business-replay-target-complete-v1/README.md)。原始manifest未改为独立通过；新整轮验收器会另核对全计划、raw SSE、逐小时成功率、原生计数、进程与排空证据，不能把CPU／短时采集当三小时稳定性。

完整46848条官方tokenizer独立核验已通过，外部[全量证书](data/business-replay-target-complete-v1/independent-audit-v1/dataset_audit.json)与逐请求证明已随分支交付；原manifest保留生成时pending，不将CPU数据核验写成三小时服务通过。

用于Best最终曲线的[393条完整匿名源trace](data/final-curve-source-frozen-v1/README.md)已随工具交付：98827条请求、独立原字节／元数据核验及CPU恢复示例。目标Qwen映射和正式曲线仍待最终配置完成，不把源数据核验当模型实测。 [Qwen普通token池](data/final-curve-target-token-pool-v1/README.md)已完成官方分词器逐ID CPU核对；它只供后续映射使用，不是已完成的目标trace或曲线负载。

模型启动与清理须核验整个自有进程组，并另查全部GPU是否释放，详见[分配与通信临时目录](docs/allocation-lifecycle.md)。父进程退出0不能单独作为清理成功依据。

API错误验收须覆盖模型服务和统一入口的后端400／429／500、分词器失败、流内error及资源释放；CPU故障检查与真实部署结果分别记账，见[模型服务协议](docs/messages-model-service.md#错误路径与状态码)。

本次独立A800 TP4部署已完成[限定范围实机验证](docs/validation/day0-messages-runtime-v6.json)：full API11、真实Claude五类、404四项与1200互异样本。随后完成[真实原生500／流内错误、同配置恢复及Messages429／取消释放](docs/native-failure-recovery.md)；恢复部署另验full API11及真实Claude五类。三小时、完整能力和生产上线结论仍分别记账。

最终曲线已有[完整Agent DAG与明确范围的数据资产](data/final-curve-agent-dag-v1/README.md)，保留全部393条源trace，正式选择215条完整合法流程／14436请求；[Qwen ID配方](data/final-curve-target-recipe-v1/README.md)保留原预算。[执行步骤与采集入口](docs/agentx-curve-execution.md)覆盖逐点全层冷缓存、固定1200秒、自然排空及独立审计顺序；DAG／调度／HTTP组件已做CPU验证，点Validator入口已提供，连续扫描与Platform物理回调已有实现及CPU资格，完整实机20分钟链路仍待验证，不作为已测曲线或生产容量证明。

已完成的C52三小时回放原始证据有效，合规请求成功率57.92%，覆盖与监控门槛未满足，业务验收不通过；处理规则见[三小时回放经验](docs/day0-business-replay-lessons.md)。不把执行结束当作上线通过，不将该部署信用转移给修复版。

[正式点独立审计步骤](docs/agentx-point-auditor.md)补充了点前代码／门槛冻结、原HTTP/SSE与源预算重算、同组进程和全GPU窗口核对。采集器不能自行给measurement_verified，完整实机20分钟及连续曲线尚待完成。

[连续粗到细扫描](docs/agentx-continuous-scan.md)已提供 `serving_agentx_scan` 和 `serving_agentx_platform`：每点冷启动、1200秒采集、独立审计、报告确认后再进入下一并发；报告可单独恢复，禁止重复已核验有效点。完整实机曲线仍待最终配置验证。

API与真实Claude缓存复用按[实际缓存引擎拓扑](docs/cache-engine-functional-validation.md)预先冻结固定功能请求序列；最终暖请求仍须真实命中。功能填充结束后，性能点重新清空全部KV；不作为性能预热。

原生DP2×TP4／EP8已完成[实机局部数值与核心API资格](docs/native-dp-compatibility.md)，来源为BSEO；该记录不含新速度、真实Claude多引擎或最终稳定性／曲线通过。最终饱和扫描按模型预冻结大步长粗扫，再细化32／16／8／4，每并发只测一轮冷缓存1200秒。

最终粗到细扫描可在测试前冻结[正常准入过载的独立识别](docs/agentx-admission-overload.md)：符合原HTTP严格规则的容量429仍是不达标点，保留全部错误分母；其余错误立即停测。每并发一轮冷缓存1200秒、最小步长4的规则不变。

标准C21持续负载增加了[原HTTP/SSE与进程窗口独立审计](docs/standard-load-audit.md)：保留实际HTTP调用截止时刻，明确有限pool的复用策略，独立区分执行完成、业务SLO和完整资源证明。指定用户的Claude采集／审计入口从自身冻结包加载KSEO，避免用户切换清除PYTHONPATH后导入失败；仍须实际完成五类任务。

标准C21 case可接入[独立复算与三格式发布确认](docs/standard-report-confirmation.md)：原件再次核验、原列与可见数值校对后才继续，报告恢复保留原模型测试结果。

三小时回放采用[独立原件复算与报告确认](docs/replay-report-confirmation.md)：执行结束后另行核对整轮数据、原生计数和资源，真实 Markdown／HTML／PDF 列值一致后再确认，不把未发送请求当成已回放。

当前交付另做[原生Messages上下文边界验收](docs/messages-native-boundary.md)：恰满原生长度、原输出预算超限、输入超限逐项保存原SSE／错误体和物理证明，独立审计后逐case更新报告；不能用Completions边界替代，也不能缩短预算。同代码采集与只读Validator已在Day0的4×A800 TP4服务完成三项真实验证和逐项三格式报告确认；[实测范围](docs/validation/day0-native-messages-boundary-v1.json)不包含长文精度或生产通过。

[当前图片配置边界步骤](docs/messages-configured-images.md)要求支持张数正常生成、上限加一张明确拒绝，并核对官方tokenizer错误、原SSE、全部GPU和请求释放；[数据配方](data/configured-image-boundary-v1/README.md)随工具交付。Day0已有当前4×A800配置的四图／五图实测；Best最终部署仍须独立验收，不移用物理通过。

[标准长度有限并发阶梯](docs/finite-concurrency-ladder.md)提供独立采集／审计入口和原数据切片配方，复用有效C21并逐档报告。当前Day0仅实测C1／10条与C4／40条；Best最终部署另验，有限点不替代20分钟冷缓存饱和扫描。

逐点采集先独立核验worker实际输出及进程归属，再写入非空回执指针。控制或报告失败时，已完成有效点按原部署身份保留，经独立复核后继续未测点，不重复有效并发。

远程worker成功后若共享文件系统暂未显示输出，控制器只在180秒内等待该原文件可读，再独立核验进程；不重新提交worker命令或模型请求，超时仍停止。
