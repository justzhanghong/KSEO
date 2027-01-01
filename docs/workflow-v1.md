# Workflow v1 实测与验收

## 测量与晋级

首次开钟后连续计时 43,200 秒，每组四卡、48 卡时。部署、计分、排空、精度、写入、失败、重启和回退均计入。过程超时仍执行幂等清理，清理失败或总预算耗尽的结果禁止晋级。恢复沿用 state.json 的首次单调时钟及墙钟锚点。旧运行缺少锚点时拒绝续跑。单轮用时写入 round_seconds，累计用时写入 budget_elapsed_seconds。阶段执行以剩余预算为限，保留各命令的操作超时。报告按候选排序，搜索入口、参数空间及提案协议沿用基础任务。

## 实测接入

使用 workflow-v2 分支的 kseo workflow-v1。基础合同提供部署、幂等清理、资源锁和 public_evaluator（受信任的绝对路径 argv）。控制端冻结命令、代码和服务入口，隔离候选与评测进程。按首页实测参数生成合同。--agentx 指向只读 JSON，含 fixed_concurrency、baseline_tpgs、run_id、contract_sha256、endpoint_sha256、manifest_sha256、vllm_correct 和 vllm_raw_sha256，质量并发 max_inflight 默认 48。测量端独立核实外部许可，持有原始题目、回放、评分器和每次登记的证据。CPU demo 使用合成数据。

命令从 KSEO_STAGE、KSEO_IDENTITY_PATH、KSEO_RUN_DIR 取得阶段、实验身份和任务，向 KSEO_RESULT_PATH 原子写入 schema_version=1、kind=measured、identity、stage、summary。两个阶段共享本组 run_id、service_sha256 和合同摘要，各自附 raw_sha256。字段定义见 [公共回执](../src/kseo/public_eval.py) 和 [合成测试](../tests/test_public_workflow.py)。控制器重新校验回执门禁，逐条原始证据审计由独立评测方执行。

## 固定并发

AgentX 以冻结的活跃 Agent 客户端数闭环回放。子请求依赖、请求超时、计量、完整性与去重均由公共端验证。计分窗为 900 秒，只有窗内派发且关窗前完整完成的逻辑输入和实际输出进入分子。关窗后停止派发并排空。TPGS 等于分子除以 900 再除以 4。S0 复用冻结结果，候选按部署唯一登记。最终阶段复算胜者的同一运行及原始摘要，禁止重复派发。重复登记、并发偏移或证据缺失拒绝晋级。

## GSM8K

固定非 Thinking、上下文 131072、温度 0、top_p=1、冻结种子、每题仅计首次请求，单题 1800 秒。每题最多生成 32,768 个词元（32 × 1024），输入另计。遇到原生 EOS 提前结束。第 32,768 个输出词元仍在判分范围，按原规则提取末行 `#### 数值`。用满额度未给答案或无法解析均计错，禁止续写、重试或用上限后的答案补分。达到规定上限的完整响应有效。未用满额度却因长度停止、输出超限和使用量不符均视为异常。固定分母 1319。首个四卡拓扑完成 AgentX 饱和点测试后，用同一模型和 vLLM 测全量 GSM8K。首轮相对历史 1255 题允许上下 5 个百分点，即至少 1190 题。用这次首轮正确数 vllm_correct 和原始证据摘要 vllm_raw_sha256 锁定精度基准。所有组及复验统一按正确数绝对差乘 100 不超过 2 × 1319 判定，即最多相差 26 题。超过上界仍独立核查异常，超出区间不能晋级。漏题、重复、超时、异常截断、思考开关漂移、完整性或语义异常单独阻断。末行和精确十进制判分由独立端完成。最终阶段沿用原生验证流程，封存后独立验收由控制端安排。


回执的 run_id 使用组内不透明编号。benchmark 和 quality 服务摘要一致，精度比 vLLM 基准高出 2 个百分点以上时使用 pending、approved 或 rejected。批准必须带 independent_review=true 且 reviewed_sha256 绑定本次 raw_sha256。正常区间或低于下限填 not_required。每次回执都需绑定相同的 vllm_correct 和 vllm_raw_sha256。质量服务回执首次请求资格与异常标志均由独立端从已封存证据产生。
