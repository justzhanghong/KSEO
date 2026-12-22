# DeepSeek-V4.1-Flash-1214 · 单机八卡 B300 Best Deploy

本分支 `best_deploy_dsv41_1214` 仅维护本次 DeepSeek-V4.1-Flash-1214 的单机八卡优化流程、实验合同、诊断工具和已验证经验。实验资源由外部提供已授权、已完成交接的八卡 B300 及可用时间窗口。

## 执行入口

- [Best Deploy Workflow](docs/models/deepseek-v41-flash-1214-b300-best-deploy.md)：两种部署形态各自七章，同一 Agent 在 analyst、developer、evaluator 角色间切换，自主分析、实施、离线验收与持续寻优。
- [实验合同](examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/contract.json)：AgentX 900 秒、393 条轨迹、Seed 42、每配置每并发一轮有效正式测试、粗扫后整数二分、平均 TTFT/TPOT SLO。
- [已有实测经验](docs/models/deepseek-v41-flash-1214-b300-best-deploy-lessons.md)：拓扑、Graph/slots、KV 事件与 Decode KV 修复、Conditional PD、路由、LMCache、逐 Worker MFU 和待验证方向。
- [可复用诊断工具和补丁](examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/README.md)：AgentX 证据离线复算、Scheduler/模型形状观测、MFU、Mooncake Decode KV 修复。
- [DeepSeek Day0 专用分支](https://github.com/justzhanghong/KSEO/tree/day0_deploy_dsv41_1214_single_node)：此模型已验证的 API、图片、Thinking、metrics、工具调用修复及最终上线验收参考。

## 整体目标

固定单机 8×B300、1214 模型、2 TiB Mooncake RDMA、DSpark 5 和一致的 AgentX 负载，优化非 PD 分离及 PD 分离两种形态。每个候选独立搜索最大 SLO 达标并发 C*，以 C* 同一正式窗口 Total TPGS T* 为吞吐目标。SLO 为平均 TTFT≤10.00s、平均 TPOT≤50.00ms。

| 挑战级别 | C* | T*（tok/s/GPU） | 八卡总吞吐（tok/s） |
| --- | ---: | ---: | ---: |
| 当前已测高水位参考 | 932 | 254,165.03 | 2,033,320.24 |
| 第一阶段 | ≥1200 | ≥320,000.00 | ≥2,560,000.00 |
| 进一步突破 | ≥1500 | ≥400,000.00 | ≥3,200,000.00 |

以各配置自身边界进行同比，保留双指标非支配候选。中间点只用于边界搜索或必要归因。当前已测边界与待验证配置见经验文档；挑战目标为寻优方向，固定 SLO 与功能正确性为验收门槛。

以高度（八卡业务容量及产出）、深度（专业工具、原始关键路径数据、可证伪的因果分析）、广度（跨角色、调度、Graph、KV、计算、访存、通信及并行形态）共同驱动下一步最有可能有效的优化。按实际资源和运行证据选择候选。

## 实验闭环

1. Analyst 综合当前边界日志、源码与技术调研，提出可验证的首选方向及预计 C*/T* 收益。
2. Developer 冻结合同、部署候选并完成 API/KV 等功能探针，搜索候选自己的 SLO 边界并采集该点吞吐。
3. Evaluator 基于同一批原始证据离线审查与复算，无人工作业等待、无模型重测。
4. 同一 Agent 根据双指标同比及验收状态自行晋级、保留或回退，确定下一轮方向；最终最大达标点逐 Worker、分角色及全八卡统计 MFU。
5. 从外部已授权资源窗口获取隔离运行环境，保存真实配置、证据与结果，实验结束释放本任务资源。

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
