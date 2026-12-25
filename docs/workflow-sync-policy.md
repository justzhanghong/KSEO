# DeepSeek-V4.1-Flash-1214 Best Deploy 持续同步约定

本分支 `best_deploy_dsv41_1214` 维护本次单机八卡 DeepSeek 自动优化的 [模型专用 Workflow](models/deepseek-v41-flash-1214-b300-best-deploy.md)、[冻结合同](../examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/contract.json) 与 [历史经验](models/deepseek-v41-flash-1214-b300-best-deploy-lessons.md)。执行目标为各配置自身的最大 SLO 达标并发 C* 与同一点 Total TPGS T* 双指标最大化，以各配置 SLO 边界同比；中间并发用于搜索边界、必要诊断和 RSI 低并发补测。此模型的 Day0 验收交付由 [DeepSeek Day0 专用分支](https://github.com/justzhanghong/KSEO/tree/day0_deploy_dsv41_1214_single_node) 提供参考。

## RSI 研究与自我改进

面向业界最优，由 analyst 持续至少 8 小时深入调研并把有显著收益潜力的方向转为实验候选。每轮核对公开实测身份、用户约定的复现与理论/Profiling/对比闭环。Dynamo、vLLM、Mooncake、连接器、执行与关键 kernel、Best Deploy Workflow、合同、经验、诊断工具和 skill 均可根据证据持续改进。改进源码或工具时记录适用仓库/版本、实际差异、语义等价与回归、构建身份、可回退方法和可复算证据；同时把有效经验和流程变化持续普通提交至本分支。历史实测、同口径正式对照和外部参考保持可追溯。

## 自动维护

任务执行中每次有效流程修改、新发现 Bug、参数语义或配置修订、已验证改进及失败方向，均同步更新 Workflow 和经验，记录适用版本、真实候选、原始证据索引、对照结果、归因、变更原因及下一步。合同变更保留历史有效样本原身份。同一 Agent 依次切换 analyst/developer/evaluator，自主离线验收，不重测已有效的模型测试。更新后完成 CPU 测试及 README 入口检查，普通提交并推送本分支，核对远端 SHA。

使用外部已完成交接的隔离实验机器与授权窗口，记录本次 DeepSeek 实际配置、测试及资源释放证据。模型、凭据、内部服务器地址和原始请求/运维日志保存在外部任务目录。

## 持续测试报告

每个有效 case 完成后更新相应同名 Markdown、HTML 和 PDF。报告保存在外部运行根目录的 `report_by_zh/`；一级保留报告文件，原始 CSV、JSON、图表、日志等放入唯一 `_process/` 子目录。模型专用验收保留原报告版式及真实计量单位，浮点数保留两位小数。HTML 有可点击左侧目录，PDF 保留分层书签和页码。中间边界诊断、历史结果和当前有效 SLO 边界分别记录；CPU 或版式检查与真实模型技术验收分别记账。
