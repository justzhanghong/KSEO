# DeepSeek-V4.1-Flash-1214 Best Deploy 工程约定

- 本分支 `best_deploy_dsv41_1214` 的任务范围为本次 DeepSeek-V4.1-Flash-1214 单机八卡 B300 优化流程、实验合同、诊断工具和实际经验。外部资源管理流程提供已经交接的可用机器和授权实验窗口。本任务负责 DeepSeek 候选的独立部署、测试与实验资源释放。
- 按 2026-12-25 用户新增 RSI 要求执行，以 Profiling 驱动业界最优；范围包括 Dynamo、vLLM、Mooncake、同类替代框架与工具、连接器、模型执行/关键 kernel、Workflow、合同、经验和 skill。深度行业调研至少持续 8 小时，并行推进实验，analyst 将有显著收益潜力的方向纳入候选。可由用户授权的 Claude-code 对明确边界的资料检索和离线任务并行辅助，主 Agent 仍负责三个角色和实际实验验收。
- 行业最优须同口径超过已复现的领先公开方案，完成服务到关键算子的实测 Profiling 与按 dtype/算力/HBM bytes/带宽绘制的 Roofline，以对照验证理论可达区间及剩余优化空间收敛。明确实测计数、估算及量测限制，存在可信收益方向继续 RSI。
- 执行 `docs/models/deepseek-v41-flash-1214-b300-best-deploy.md` 和 `examples/single-node-kv/deepseek-v41-flash-1214/best-deploy/contract.json`。同一 Agent 切换 analyst、developer、evaluator，analyst 综合日志与调研深入归因，developer 实施和正式测试，evaluator 只做离线证据链复核与复算，自主验收并持续推进。
- 共同优化目标是每配置自身最大 SLO 达标并发 C* 与该点 Total TPGS T* 双指标最大化，记录八卡总吞吐和两项同比。共同挑战 C1200/320,000 与 C1500/400,000；挑战值用于寻优，固定 SLO 与功能正确性为硬门槛。按双目标非支配关系保留候选。
- 正式 AgentX 固定 1.0.14、393 轨迹、Seed 42、900 秒、平均 TTFT≤10.00s 和平均 TPOT≤50.00ms，每配置每并发仅一轮有效正式测试，粗扫后整数二分。按 RSI 的低并发网格补测及公开配置复现要求，复用已验的同配置原始样本；中间点仍不替代自身 SLO 边界。边界 C* 或 T* 提升 ≥10% 时补齐 `2^n` 网格（n≥7），未达理论可达水平则重新计算并迭代；无显著提升则基于 Profiling 继续探索。最优实测边界的 MFU 按 Worker、适用的 P/D 角色及八卡整体输出分位数。
- 固定模型权重、上下文、输入输出语义、真实 DSpark 5 及 2 TiB CPU KV RDMA 共享能力。按用户 2026-12-26 明确授权，可移除、替换或组合 Dynamo、vLLM、Mooncake 与其他同类实现，依据实际瓶颈和功能等价证据选择。每种配置核对所用实际路由/缓存语义、完整新生成 Decode KV 跨实例复用、实际物理传输及零读写错误。不得通过裁剪负载、缩短上下文、关闭必要能力或降低源数据精度冒充收益。
- 模型上线与已修复 Bug 验收参考 DeepSeek 专用 `day0_deploy_dsv41_1214_single_node` 分支及其对应的模型文档与工具，按用户当前冻结合同执行 API、Thinking、官方图片准入、metrics、长上下文、速度与稳定性验收；技术优化和生产上线鉴定分别记账。
- 所有候选必须保存任务合同及配置哈希、镜像/源码、模型、实际拓扑、负载身份和正式证据。优化候选不得改变其 Validator 的判定口径。synthetic、replay、measured 和历史结果严格区分。缺失证据明确记录，不赋予真实验收信用。
- 每轮实际流程修改、新 Bug、参数语义变化、有效优化及无收益方向均更新模型专用 Workflow、`docs/models/deepseek-v41-flash-1214-b300-best-deploy-lessons.md`、必要的合同和诊断工具，并执行 CPU 检查、普通 Git 提交及 push 到本分支，核对远端提交。已有有效样本保持原身份。
- 用户说明、CLI 帮助、报告和经验卡优先使用中文，专业术语和代码标识保留英文。Python 控制器只依赖标准库，支持 Python 3.10 及以上。禁止使用 brainstorming、planning-with-files、grilling 和 grill-me skill。
- 凭据仅通过环境或外部配置注入；不提交内部地址、账号、模型权重、原始请求正文和运维日志。报告和所有中间产物放在外部任务目录，逐 case 同步 Markdown/HTML/PDF，沿用此模型已核准报告版式，浮点数保留两位小数，报告正文去掉材料链接。
- 提交前执行 `PYTHONPATH=src python3 -m unittest discover -s tests -v` 和 README 的三个 CLI 入口检查。CPU 检查不启动真实模型或占用 GPU；真实运行由已授权的 adapter、合同和隔离环境执行。
