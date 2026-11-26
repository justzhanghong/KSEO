<p align="center">
  <img src="assets/dseo-logo.png" alt="DSEO LOGO" width="560" />
</p>

# DSEO：Day0模型服务上线工具

Day-zero Serving Enablement Orchestrator，面向新模型的部署、服务验收、性能测试和稳定性验证。给定模型、官方recipe、资源及外部任务合同，完成可追溯的上线流程。

> 当前验证：已完成本模型的Day0流程技术验收、干净包复验和报告检查。126个既有TP2速度case继续有效；官方vLLM 0.34.0多模态TP4服务另有API、真实Claude五类与1200样本稳定性验收。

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

流程为：预检与模型校验 → 官方方式部署 → API验收 → 性能矩阵 → 1200互异样本稳定性 → 独立raw复算与新部署复现 → 上线报告与部署包。优先官方vLLM、Triton及原生connector，尽量不改Attention/MoE核心算子。

性能覆盖不同输入长度、缓存前缀与并发；重点64K、128K，分别记录Mean／P90 TTFT和TPOT。输入超出原生上下文时明确不支持，不缩短输入伪装完成。TTFT 10s、TPOT 50ms仅供参考，不决定验收或终止。完整精度可后续补充。

在运行目录创建`pause.request`后于case边界暂停；确认原服务身份与健康后移除文件并执行`kseo serving-resume <run_dir>`。`kseo serving-cleanup <run_dir>`仅清理该运行登记的服务。失败与中断记录保留，修复后使用新合同／新轮次。

交付可由BSEO读取的冻结基线包；当前演练不追溯宣称已经证明历史开源日当天上线。

## Workflow关键步骤

| 步骤 | 执行动作 | 可核对产物 |
| --- | --- | --- |
| 1. 冻结输入与预检 | 校验模型文件／revision、官方recipe、源码／镜像、GPU归属、测试负载和权限引用 | 任务合同、文件清单、环境与资源记录 |
| 2. 官方方式部署 | 启动模型、统一网关和Messages服务；图文任务启用官方视觉路径 | 部署ID、有效配置、健康与模型身份 |
| 3. API与客户端验收 | 验收双metrics、Messages、缓存及计时；Claude Code副本真实验证文本、图文、工具、缓存和流式 | HTTP／SSE原始记录、客户端与工具轨迹、逐项结论 |
| 4. 速度测试 | 保留用户确认有效的既有完整速度矩阵，必要时补测代表case，重点64K／128K | 逐请求raw、Mean／P90 TTFT和TPOT、吞吐与命中 |
| 5. 稳定性测试 | 同一配置处理1200个互异样本，检查失败、超时及服务异常 | 样本清单、1200分母、成功／失败和服务状态 |
| 6. 独立复核与复现 | 从raw重算，核对同一身份，再以新部署复现关键请求与API | 独立审计、复现结果及清理记录 |
| 7. 报告与部署包 | 每个已完成case更新报告，汇总上线结论和冻结基线包 | Markdown／HTML／PDF、机器可读结果、复现入口 |
| 8. 同步与释放 | 开发更新持续push，最终验收后登记经验；释放本任务服务与资源 | 远端commit、经验状态、资源释放证明 |

```mermaid
graph TD
  A["冻结输入与预检"] --> B["官方部署模型与服务"]
  B --> C{"API与Claude Code五类验收"}
  C -->|通过| D["保留有效速度并按需复验"]
  D --> E["1200样本稳定性"]
  E --> F["独立raw审计与新部署复现"]
  F --> G["上线报告与冻结基线包"]
  G --> H["同步分支并释放自有资源"]
  C -->|失败| X["保留证据并清理，修复后新建合同"]
  D -->|失败| X
  E -->|失败| X
  F -->|失败| X
  X --> A
```

报告随case持续更新，图中报告节点表示最终汇总。以上是完整验收流程；统一API adapter已提供，执行状态以本次合同和真实记录为准。

协议转换只在vLLM模型服务入口执行，任务分发网关使用原文件逐字节副本；架构与配置见[模型服务层协议](docs/messages-model-service.md)。

## 服务与客户端验收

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

核心HTTP与真实客户端结果分别记账，并通过统一API adapter串联；集成方式见[API与客户端workflow](docs/api-clients-workflow.md)。模型服务层的图像／thinking与准入透传保留原实现，结果按实际部署和独立raw审计确认。

可选的[Messages速度测试](docs/messages-performance.md)使用同后端usage与原始SSE独立审计；默认completions结果继续有效，新协议需单独冻结并真实验证。

## 报告与证据

完整报告使用本分支自带的持续生成工具。由Agent按[报告合同与步骤](docs/continuous-reports.md)填写模板，在测试开始时启动，逐case及真实客户端任务更新：

```bash
python3 tools/serving_reports.py --config "$TASK_ROOT/contracts/report.json" --watch
```

模板为 `examples/report-day0.json`；`kseo serving-report`提供简要运行摘要。完整报告工具只读既有实测，不重复已测速度或稳定性。

以外部提供的`TASK_ROOT`保存日志、配置、原始数据和状态。`report_by_zh/`内分别维护Day0、Best同名Markdown／HTML／PDF，每完成一个case更新一次；一级仅保留`.md`、`.html`、`.pdf`，CSV、JSON、图表、截图、日志、渲染缓存和临时文件统一放入唯一`_process/`子目录。缺失或未要求的结果留空。

报告包含测试说明、核心结论、精度测试、推理性能测试、稳定性测试、瓶颈分析和业务部署落地建议。HTML有桌面／移动章节导航；PDF有可点击目录、页码和分层书签。短诊断、历史轮与当前正式结果分别标识，局部数值检查不等于完整精度。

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
