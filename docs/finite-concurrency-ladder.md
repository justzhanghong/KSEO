# 同部署100000／768有限并发阶梯

> 2026-12-01业务负载已更新：后续标准／稳态为总C261、回放为总C351。本文已有21／52并发结果属于历史负载，只保留原身份；不能作为261／351验收证明。

这是业务交付中的有限并发档位测试；不据小样本确定饱和点。最终BSEO曲线仍使用完整Agent DAG，每并发一轮1200秒、逐点全层冷缓存、预设最大步长粗扫再细化32／16／8／4，最小4，不重复有效点。

## Workflow步骤

1. 复核当前部署完整API和父任务／源码／镜像／配置／所有GPU身份；冻结标准数据tokenizer证明、原始payload和独立采集／审计源码。完整输入100000、原输出预算768、原thinking不变。已有同部署C21／900秒有效结果保留，不重发。
2. 按[源数据配方](../data/standard-finite-ladder-v1/README.md)准备互异原始请求。事先冻结从低到高的档位和停止条件，每档一轮；实际示例为C1／10条、C4／40条，首个已测不达标档停止补发更高档。这只结束有限阶梯，不停止Best继续优化。
3. 明确缓存准备。本实测没有业务预热，使用尚未在前次标准负载发送的原始样本；保留实际usage，不把自然缓存状态称为全层冷启动。后续冷曲线仍按自己的全部KV清空规则执行。
4. 采集每条原SSE、独立ID和实际dispatch时间；用后端usage确认完整输入、实际输出、缓存读入及原预算。线程数不替代实测峰值在途并发，SSE事件数不替代token数。逐点保留三套metrics、两层准入、全部GPU／进程及60秒空闲释放原件。
5. 独立Validator只读重算全部请求及完整E2E口径TPOT=(E2E−TTFT)/(实际输出−1)。普通429等错误保留失败分母；只有已证实的原预算上下文拒绝按业务合同豁免。未独立确认的字段留空，不由采集退出0签发通过。
6. 每档更新同名MD／HTML／PDF并核对参考速度三表9／8／10列后，再测下一档；原件或审计失败只恢复报告／只读复核，不自动重发有效模型请求。第0章记录首个已测不达标档和样本限制，不承诺未测区间或生产容量。

## 采集与独立审计入口

两份适配器使用标准库和本工具已有测量模块，分别执行：

```bash
PYTHONPATH=src python3 examples/adapters/serving_finite_messages_capture.py --config "$TASK_ROOT/contracts/finite/task.json" --case finite-i100000-o768-c1 --out "$TASK_ROOT/runs/finite/c1/raw"
PYTHONPATH=src python3 examples/adapters/serving_finite_messages_audit.py --config "$TASK_ROOT/contracts/finite/task.json" --case finite-i100000-o768-c1 --run "$TASK_ROOT/runs/finite/c1/raw" --out "$TASK_ROOT/runs/finite/c1/independent"
```

`finite_messages_cohort_v1`合同绑定当前full阶段的参考标准合同／原件审计、identity、context、cache_profile、原超时和`cases`。各case包含独立id、正整数concurrency／requests、源source_start和gzipJSONL的绝对路径／SHA256；每行记录原payload及摘要、input_tokens=100000、output_budget=768、独立request_id和source_profile。`files`绑定采集器、Validator、原始标准payload、参考合同／审计及冻结外部模块；参考合同已绑定父任务、实际API原件和全部GPU／关键进程observer。路径和凭据由自己的任务环境注入，不复制别的部署身份。

本例供Day0或Best最终业务验收阶段使用；优化阶段需要符合≤100000输入规则的独立父绑定，不能用它绕过输入范围或借用另一部署的full API／物理证明。外部Validator和合同不由优化候选修改。

## 给定模型的具名实测

当前Day0、官方vLLM0.34.0、4张A800／TP4：C1共10／10，Mean TTFT4.45秒、Mean TPOT5.27毫秒，通过；C4共40／40，Mean TTFT11.22秒、Mean TPOT14.29毫秒，因TTFT均值未达参考线而不通过。缓存usage均0；全GPU／原生计数／进程及释放均独立核对，逐项取得实际MD／HTML／PDF确认。C2／C3未测，不宣称饱和点恰为4；既有当前C21／900秒未重测。阈值只是优化参考，不阻止Best寻找更好方案。

[实测范围](validation/day0-finite-ladder-v1.json)保留实际源版本、两档样本及限制。本记录不转移为Best最终部署、900秒稳态、3小时或20分钟冷曲线通过。
