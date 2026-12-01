# 标准C261负载的原件审计

标准测试使用完整输入100000、原输出预算768、并发261、持续至少900秒。serving_business_load负责采集，serving_standard_audit在另一进程独立重读HTTP/SSE、实际usage、发送截止时刻、全GPU进程窗口及排空原件。执行完成、此项业务SLO和整体上线结论分别记录。既有有效速度保持原身份，不因新增采集器重跑。

Day0业务标准负载测[整个Gateway](gateway-business-acceptance.md)：endpoint指向Gateway的Messages入口，261为所有Instance合计的客户端总并发。按同一窗口的客户端端到端原件计算时延与整体吞吐，不相加单实例峰值。父部署身份和资源合同必须覆盖Gateway及全部可路由实例，跨机器监控/排空由实际平台adapter和独立evaluator落实；本页单allocation采集配置不能自动证明多实例完整覆盖。缺少任一成员窗口证据时，整体监控保持证据不足。

正式稳态前，先用交付入口的 Messages 和原待测样本核对完整输入及实际输出。流式请求以最终服务端 usage 和原始 SSE 为准，消息开始时的估算值只用于观察。保留原始输出上限和默认 thinking。自然早停时按实测输出归类，并保留分母。使用其他接口取得的同形状结果注明其协议和部署身份，另保留正式 Messages 的实测证据。

## 合同与执行

继续使用service_duration_load_v1，显式设置standard_audit_profile=raw_protocol_process_window_v2和实际cache_profile。父合同须为full阶段，绑定已选配置、当前部署身份和本部署full API原件。files冻结payload_manifest、payloads、tokenizer_audit、model_manifest、父任务及快照、完整API清单，以及executor_source、whole_run_auditor_source、request_auditor_source、resource_router_source、resource_auditor_source、drain_source、observer_source和resource_contract。

parent_binding使用实际父状态字段路径；Best保留原search_selection。父任务的platform_config显式指向当前配置并进入assets；模型侧及外部入口的准入、running/waiting都要进入drain_policy。资源合同冻结当前完整进程树、GPU UUID及计算PID、原生进展、健康入口、采样间隔和释放范围。单次NVML快照或采集器passed不能证明完整窗口。

```bash
PYTHONPATH="$VALIDATOR_ROOT/src" python3 -m kseo.serving_business_load \
  --config "$TASK_ROOT/contracts/standard.json" --out "$TASK_ROOT/runs/standard"
PYTHONPATH="$VALIDATOR_ROOT/src" python3 -m kseo.serving_standard_audit \
  --config "$TASK_ROOT/contracts/standard.json" --run "$TASK_ROOT/runs/standard" \
  --out "$TASK_ROOT/reports/standard-independent"
```

原payload准备后、实际HTTP调用前重新核对截止时间，并保存client_call_monotonic。到点不新增请求；保留未发送意图及原始原因，在途自然排空后观察所有准入和原生计数连续空闲。独立审计不信采集器的成功标签；按原SSE和后端usage重算Mean/P50/P90/P99、成功率、真实并发、缓存命中及固定输出。发送超时、普通HTTP400、5xx和流式错误不会被抹去。

可在首次请求前声明payload_reuse=cycle_original_pool_with_unique_ids_v1，使有限pool在固定时长内循环，所有实际HTTP使用唯一transport ID并记录原source ID、pool索引和序号。输入内容、max_tokens与thinking预算均保持原件。循环可能增加缓存命中，必须披露实际复用策略和原生缓存计量；不声称这些循环是互异新样本或冷缓存测试。不声明时保持一次性pool，耗尽会如实记录不完整，禁止虚构持续900秒。

此标准测试的均值门槛和Best最终曲线的P90门槛分别判断。正式曲线继续逐点全层冷缓存1200秒、大步长到4网格、每个并发一轮。

## 指定用户的Claude运行环境

切换到合同指定用户时，sudo等工具可能清除PYTHONPATH。随发行包交付的serving_capture_claude.py及serving_audit_claude.py会优先加载自身冻结包的src，并关闭字节码落盘，防止误用另一套已安装KSEO。采集与独立审计均须绑定该包的SHA、实际用户和Claude副本SHA。单纯导入检查只证明运行环境，必须继续真实文本、图文、工具、缓存和流式任务；导入成功不能当作客户端验收。

完整 API 证据清单保留原始 HTTP/SSE、调用与执行记录、配置合同、指标和独立审计。仅排除 `clients/<case>/<phase>/config/` 与 `tmp/` 中的客户端私有配置和临时材料；其他文件必须完整覆盖并逐文件核对 SHA。无法读取协议材料、目录中出现符号链接或原始响应发生变动均拒绝验收。私有配置的排除不代表任何协议或模型测试通过。
