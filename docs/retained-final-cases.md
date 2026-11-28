# 中断后的有效代表case续接

报告收集或控制流程失败后，完整完成并有真实原件的速度case仍可保留。该能力只省略已经有效的同配置case，不把旧测量改写为新部署通过，不合并不同部署的吞吐或容量。

新最终合同在显式速度保留合同中声明 `retained_final_cases`，每个case指向冻结的 `serving_final_retrospective_review_v1` 复核合同。其余未完成case继续列入 `fresh_case_ids`。两类case必须互斥，合并覆盖64K／128K×0%／80%／95%代表组合。旧完整矩阵继续单独保存，每行保留原版本和实际GPU分母。

复核合同包含 `case_kind=benchmark`、`case_id` 及以下SHA绑定资产：`reviewer_source`、`original_registration`、`original_parent_task`、`original_audit`、`original_state`、`original_selection`。这些资产以及复核合同本身均须在新父任务中冻结。复核器必须与新交付内的 `examples/adapters/serving_final_evidence.py` 完全同字节，不能用任意脚本提供PASS。

执行顺序如下：

1. 核对原Best full任务已归属清理，原模型、权重、镜像、负载、实际GPU及部署配置一致。
2. 比较实际服务入口及其本地导入源码，包含包初始化文件。模型服务源码或并行／缓存参数变化时拒绝省略代表case；评测工具更新不转移原测量版本。
3. 启动单独的只读复核进程，重读原HTTP／usage／metrics、完整API、逐点全层冷缓存、GPU采样及关键进程／时钟证明。原任务、原失败记录和原始材料不修改，不发送新模型请求。
4. 原统计、测量身份、冷缓存和物理证明与冻结独立原件逐项一致才接受。失败保留实际退出码与日志，不自动重测模型。
5. 新最终部署只执行未完成case；原样保留旧点出处。1200样本、标准负载、三小时和最终冷缓存曲线仍按各自完整合同验收。

只读复核入口增加 `--review-contract <frozen_review.json>`；普通最终case无需此参数。初次性能保留和最终整轮独立审计分别运行复核，材料存入本次任务目录；两次复核结果须一致。`retained_final_rows` 与 `historical_rows`、当前 `case_results` 分开记账，`current_deployment_measurement` 明确为false。

外部 bridge 和 consumer 始终读取自身同目录的冻结证据审计器，避免同一报告进程缓存旧轮次模块后读取错误版本。切换轮次时新注册、新协议文件与新报告消费链一同冻结，旧轮次文件保持不变。
