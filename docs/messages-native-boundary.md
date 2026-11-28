# 当前部署的原生 Messages 上下文边界

本步骤用于Day0和Best最终交付配置，验证实际`/v1/messages`入口的完整模板、原输出预算与明确拒绝。原生`/v1/completions`边界、单图Claude任务或仅配置`max_model_len`不能替代它；优化期不提前运行超过100000完整输入的case。模型原生最大为256K时如实报告256K，不声明支持1M。

## 执行顺序

1. 冻结当前交付版本、原生上下文N、父任务/完整API、实际GPU/进程归属和同一部署的标准负载独立审计。`reference_audit`引用同一部署已经完成的标准负载独立审计；`reference_contract`使用该标准合同的父任务、完整API和身份绑定结构，其资源scope和observer必须对应本次实际进程，原镜像/模型/源码/有效配置保持不变。若点间清KV重启过后端，单独冻结新的资源观察引用，并保留原标准合同及审计的SHA链接；不修改旧合同，不把新的观察引用称为一次标准负载重测。准备期间不发送额外模型POST。等该部署的回放/速度/稳定性结束、原生与两级准入完全排空后单独执行；Best还需等待最终冷曲线结束。
2. 基于冻结tokenizer和Messages模板生成三类独立payload：输入加原输出预算恰满N、输入合法但加原输出预算超过N、输入本身超过N。保留原thinking及max_tokens，不通过缩短预算换成功。原生262144的示例为完整输入262142/输出预算2、输入262142/原输出预算64、输入262145/输出预算2；示例不是实际通过结论。
3. 每case先使用同一服务的`/v1/messages/count_tokens`核对完整输入。计数不符立即保存失败，禁止继续发送生成请求。采集器只发一次该case，保存原SSE/HTTP错误、时序、两级准入、双metrics和原生计数；观察覆盖所有实际GPU及模型进程，之后连续60秒空闲排空。计数请求不作为生成或稳定样本。
4. 用单独冻结的Validator重读原件，复算实际usage、SSE、预算与类型化错误、准入增量、原生计数、进程/GPU及排空。只有`context_length_exceeded`的真实Anthropic错误体且原输入+原预算确实超限，才能算预期拒绝；普通400、5xx、缺失usage或静默裁剪均不通过。合法边界必须实际使用预定的短输出预算，不能据此声称长文精度通过。
5. 每个case完成即把独立结论、版本/数据身份和原件摘要写入同一份MD/HTML/PDF，取得真实报告确认后再执行下一项。失败保存原件并停止，不自动重发；后续修复用新合同/源版本和明确复验记录。技术测试、完整业务上线和平台审批分别记录。

## 可复用入口

下面命令只执行指定的一个case。部署Agent负责冻结外部合同、准备源文件及资源observer，并在独立审计后完成报告更新；这些命令不因文档存在而自动注入任务。

```bash
PYTHONPATH=src python3 examples/adapters/serving_messages_boundary_capture.py \
  --config "$TASK_ROOT/contracts/messages-boundary/task.json" \
  --case native-exact-2 \
  --out "$TASK_ROOT/runs/messages-boundary/native-exact-2/raw"
PYTHONPATH=src python3 examples/adapters/serving_messages_boundary_audit.py \
  --config "$TASK_ROOT/contracts/messages-boundary/task.json" \
  --case native-exact-2 \
  --run "$TASK_ROOT/runs/messages-boundary/native-exact-2/raw" \
  --out "$TASK_ROOT/runs/messages-boundary/native-exact-2/independent.json"
```

`task.json`使用`native_messages_boundary_v2`，显式记录`mode=measured`、`context`、`request_timeout_seconds`、`cache_profile`、完整`identity`和`cases`。`files`逐一绑定`reference_contract`、`reference_audit`、`collector`、`auditor`等原文件的绝对路径及SHA256。每个case绑定`id/path/sha256/input_tokens/output_budget/expected`；payload行提供`request_id/input_tokens/output_budget/payload/payload_sha256/source_profile`，其中source_profile包含独立session与零起始offset。父标准合同已绑定当前部署、完整API原件、外部采集/审计源码、资源scope、observer和排空目标，不能引用另一个部署的参考合同。

采集器、Validator及所引用模块必须在模型请求前冻结为外部资产，不能由候选优化源码修改。模型运行源码与外部测试工具源码分别记录；新增测试工具版本不改变旧测量的模型版本。采集结果没有PASS，独立审计也不代签平台上线。

CPU测试只验证协议与失败门禁，并明确使用模拟物理检查；它们不等于真实GPU/模型边界通过。正式交付仍需要当前部署的实际三项边界原件、独立物理/协议审计和三种报告确认。

给定Qwen3.5模型可使用随工具交付的[原生Messages三case合成数据配方](../data/native-messages-boundary-v1/README.md)，包含72K来源及tokenizer摘要、确定性重建和原预算；它不携带当前模型实测信用。

## 已完成的真实验证范围

2026-11-28，同一适配器在给定Qwen3.5 AWQ模型、4张A800、TP4、官方vLLM 0.34.0的当前Day0恢复部署完成三项：完整输入262142＋实际输出2正常返回；输入262142保留原64输出预算明确400拒绝；输入262145＋原2预算明确400拒绝。后两项实际错误类型／code／request_id已重读匹配；没有裁剪输出预算。合法边界样本TTFT为18.25秒、完整耗时18.27秒，仅n=1的边界示例，不能当作C21业务速度、长文精度或SLO容量。

三项各自独立重读原HTTP/SSE、官方count_tokens、原生计数及全部4GPU／进程／60秒排空原件，均通过，并逐项取得同名MD／HTML／PDF报告确认。总计一次实际原生成功生成和两次预期超限拒绝，不称三次生成成功。两个分支的两份适配器与9个直接依赖模块均与实测源逐字节一致；[资格摘要](validation/day0-native-messages-boundary-v1.json)保存源版本和适用范围。

本记录只证明当前Day0三项原生Messages边界；Best最终配置、完整平台能力回归、三小时／速度和平台审批分别验收。CPU测试、输入配方以及同代码经验不自动取得另一部署的模型／物理通过。
