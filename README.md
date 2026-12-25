# DeepSeek-V4.1-Flash-1214 · 单机八卡 B300 Best Deploy

本分支 `best_deploy_dsv41_1214` 仅维护本次 DeepSeek-V4.1-Flash-1214 的单机八卡优化流程、实验合同、诊断工具和已验证经验。实验资源由外部提供已授权、已完成交接的八卡 B300 及可用时间窗口。

## 执行入口

- [Best Deploy Workflow](docs/models/deepseek-v41-flash-1214-b300-best-deploy.md)：两种部署形态各自七章，同一 Agent 在 analyst、developer、evaluator 角色间切换，自主分析、实施、离线验收与持续寻优。
- [实验合同](examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/contract.json)：AgentX 900 秒、393 条轨迹、Seed 42、每配置每并发一轮有效正式测试、粗扫后整数二分、平均 TTFT/TPOT SLO。
- [已有实测经验](docs/models/deepseek-v41-flash-1214-b300-best-deploy-lessons.md)：拓扑、Graph/slots、KV 事件与 Decode KV 修复、Conditional PD、路由、LMCache、逐 Worker MFU 和待验证方向。
- [可复用诊断工具和补丁](examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/README.md)：AgentX 证据离线复算、Scheduler/模型形状观测、MFU、Mooncake Decode KV 修复。
- [DeepSeek Day0 专用分支](https://github.com/justzhanghong/KSEO/tree/day0_deploy_dsv41_1214_single_node)：此模型已验证的 API、图片、Thinking、metrics、工具调用修复及最终上线验收参考。

## 整体目标

固定单机 8×B300、1214 模型、2 TiB Mooncake RDMA、DSpark 5 和一致的 AgentX 负载，以 RSI 方式优化非 PD 分离及 PD 分离两种形态，并通过 Profiling 寻求可验证的业界最优。可提升或对照切换 Dynamo、vLLM、Mooncake 等同类框架与工具，优化模型执行与 GPU kernel、相关 Workflow、合同、经验和 skill。每个候选独立搜索最大 SLO 达标并发 C*，以 C* 同一正式窗口 Total TPGS T* 为吞吐目标。SLO 为平均 TTFT≤10.00s、平均 TPOT≤50.00ms。

| 挑战级别 | C* | T*（tok/s/GPU） | 八卡总吞吐（tok/s） |
| --- | ---: | ---: | ---: |
| 当前已测高水位参考 | 932 | 254,165.03 | 2,033,320.24 |
| 第一阶段 | ≥1200 | ≥320,000.00 | ≥2,560,000.00 |
| 进一步突破 | ≥1500 | ≥400,000.00 | ≥3,200,000.00 |

以各配置自身边界进行同比，保留双指标非支配候选。中间点用于边界搜索、必要归因及 RSI 低并发网格补测。当前已测边界与待验证配置见经验文档；挑战目标为寻优方向，固定 SLO 与功能正确性为验收门槛。

以高度（八卡业务容量及产出）、深度（专业工具、原始关键路径数据、可证伪的因果分析）、广度（跨角色、调度、Graph、KV、计算、访存、通信及并行形态）共同驱动下一步最有可能有效的优化。按实际资源和运行证据选择候选。

## RSI 自主寻优要求

- 至少 8 小时持续深度调研行业结果与优化实现，与实验并行。遇到可靠的领先公开配置，优先完整复现其原模型、镜像、脚本、配置与测量口径，必要时下载该历史 checkpoint。再每次控制一个关键变量，逐步迁移至本地 1214 固定合同。公开原始结果、迁移点及本地正式边界分别记账。
- 对当前最优建立不同 AgentX 并发理论可达结果，覆盖服务、调度、执行形状、GPU 资源和 TopK 等关键 kernel Profiling，循证提出对照优化。C* 或其对应 T* 提升 ≥10% 时补齐自身 `2^n` 并发网格（n≥7），未达理论水平则重新计算上限并循环。无显著提升则继续基于 Profiling 探索。
- 行业最优要求同口径超过已复现的领先公开方案、实测服务到算子级 Profiling 和 Roofline，并以对照验证理论可达水平及剩余优化空间收敛。
- 优化层级不限，保留固定模型、正式回放、SLO、功能、资源窗口及验收证据。主 Agent 依次切换三角色，用户授权下可并行调用 Claude-code 辅助独立检索及离线任务。完整流程及验收参见 [RSI 自主优化与业界最优目标](docs/models/deepseek-v41-flash-1214-b300-best-deploy.md#rsi-自主优化与业界最优目标)。

## 实验闭环

同一 Agent 依次切换 Analyst、Developer、Evaluator 三个角色，基于原始证据自主决策，持续优化非 PD 和 PD 两种形态。

```mermaid
%%{init: {"theme": "neutral", "flowchart": {"rankSpacing": 32, "nodeSpacing": 30, "curve": "linear"}}}%%
flowchart TD
    I["同一 Agent · 初始化<br/>冻结八卡、负载和 SLO<br/>非 PD / PD 分别建立基线"] --> A
    A["Analyst 分析与调研<br/>日志、源码、外部经验<br/>因果定位 → 首选候选"] --> P{"发现领先公开配置？"}
    P -->|"是，尚未复现"| X["复现原始公开口径<br/>模型、镜像、脚本、负载"]
    X --> M["单变量迁移至本地合同<br/>保留每步差异与实测证据"]
    M --> D
    P -->|"已复现或无新方向"| D
    D["Developer 实施与测试<br/>冻结配置、功能探针<br/>粗扫、二分 C*，记录 T*"] --> E
    E["Evaluator 离线复核<br/>复算指标、核对证据与门禁"] --> Q{"验收通过？"}
    Q -->|"通过"| R["各配置边界 C* / T* 同比<br/>晋级 / 保留 / 回退"]
    Q -->|"失败"| F["记录失败<br/>补齐证据或回退"]
    R --> U["记录瓶颈迁移与经验<br/>按需更新 Workflow 并推送"]
    F --> U
    U --> N{"收益及窗口决策"}
    N -->|"有潜在收益、窗口允许"| A
    N -->|"行业对照、Roofline 与理论证据收敛"| Z["冻结最优配置<br/>输出边界吞吐、MFU 与 Roofline<br/>按 Day0 验收交付"]
    N -->|"窗口到期或阻塞"| W["保存边界、证据与待测候选<br/>释放本任务资源，后续续测"]
```

C* 为候选自身最高 SLO 达标并发，T* 为该点同一正式窗口 Total TPGS。功能探针通过后才进入正式 AgentX 边界搜索，每配置每并发仅一轮有效采样。Evaluator 复用原始证据离线复核，三角色交接由同一 Agent 自动完成。

## 持续同步及交付

本分支流程、合同、DeepSeek 实验经验或相关修复发生变化时，按 [同步约定](docs/workflow-sync-policy.md) 更新主 Workflow、证据索引及诊断材料，普通提交并推送到本分支，核对远端 SHA。模型、凭据、部署环境地址及原始请求日志通过外部任务目录提供。

最终配置按 DeepSeek Day0 模型专用验收执行 API、Bug 回归、速度、长上下文、三小时稳定性等实测和逐 case 报告，交付部署包与 Markdown、HTML、PDF；实测、历史参考、未测试和技术验收状态分别记录。

## CPU 检查

提交前执行以下检查。模型运行器与实际部署环境通过已授权的外部 adapter 和具体任务合同提供。

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m kseo --help
PYTHONPATH=src python3 -m kseo day0 --help
PYTHONPATH=src python3 -m kseo serving-status --help
```

离线 AgentX 复核及诊断模块使用方式见[诊断工具说明](examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/README.md)。CPU 通过是工程检查结果，与真实模型验收分别记账。
