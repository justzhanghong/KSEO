# 源画像Messages回放采集入口

本入口已接入到达调度、完整数据证明、当前父部署及API原始验收绑定，输出完整计划/尝试/未发送/raw SSE。已接入独立整轮raw/时序/逐小时/原生计数与资源审计。完整三小时实机尚未执行，不能将工具和短时资格检查当作三小时通过。单请求独立解析器和本地合成HTTP回归不能替代该收据。

```bash
PYTHONPATH=src python3 -m kseo.serving_replay_load --config /absolute/task_root/replay_task.json --out /absolute/task_root/replay_run_v1
```

## 固定阶段和数据

合同schema为`service_replay_load_v1`，`mode`明确measured或synthetic。真实回放固定`concurrency=351`、`duration_seconds=10800`，冻结request_timeout_seconds、gpu_count和当前部署的/v1/messages。Day0在上线结论阶段执行；Best只接受full最终合同，并核对父runtime的candidate_id、platform_config_sha256与已选search_selection一致。optimization合同不能进入此入口。

按[完整数据流程](replay-data-integrity.md)生成并独立审计全部payload。files用绝对路径与SHA256冻结identity、business_contract、dataset_manifest、source_manifest、source_selection、index、index_receipt、dataset_audit、per_request_audit。索引字段与独立逐请求证明逐条吻合；假数据证书不能进入measured。目标tokenizer四文件SHA须属于实际model_manifest及父模型revision；审计的Messages转换代码SHA必须与当前转换一致。源manifest中的pending字段不手动改写，外部独立证书单独绑定。

[完整小时排名](../data/business-replay-v3/selected_hours.json)保留353个小时、846959条源请求计数及冻结cutoff。入口从排名重选8峰时，核对最近15个周一至周五、时区、每小时计数和全部46848个到达偏移；8自然小时拼接后按3/8压缩到3小时。不把不连续的日历间隔放进回放时长。该画像是合成payload的依据，不是原始业务正文/HTTP重放。

## 父部署与源码身份

files还冻结parent_task、parent_state_snapshot、parent_process_snapshot、parent_api_result、api_evidence_manifest、model_manifest；Best另冻结search_selection。parent_process给当前pid/start_ticks，与快照和真实/proc一致。identity包含父model_revision、source_sha256、image、deployment_id、gpu_uuids、effective_config_sha256及parent_run_id。API result必须属于同一父任务版本及run_id，API目录所有原始文件SHA与独立manifest一致，并重新调用独立HTTP raw审计；必须full scope、reject_without_clipping_v1且上下文与业务合同一致。

parent_binding明确JSON字段路径，适应标准父状态和独立部署控制器，不猜字段：

```json
{
  "task_hash_method": "canonical_sha256",
  "task_hash_path": ["contract_sha256"],
  "runtime_path": ["results", "deploy", "runtime"],
  "run_id_path": ["run_id"]
}
```

原始文件SHA使用file_sha256；标准父合同规范JSON摘要使用canonical_sha256。自定义父控制器可冻结它自己的实际字段路径，必须与真实证据匹配。模型运行源码和本次采集器源码分别记录，不能把新collector commit冒充已部署源码。

files还绑定实际executor_source、scheduler_source、collector_source、request_auditor_source、data_auditor_source、messages_conversion_source。运行入口逐项核对正在执行文件SHA；运行后再检查冻结文件。密钥只从外部注入，不写入公共配置。

## 调度和证据

新 Day0 业务合同在 `replay.completion_policy` 冻结 `all_requests_or_deadline_v1`，入口按约定总并发上限 351 和源计划调度。当前快照的全部 46,848 条请求有终态时即可结束，实际负载时长可以少于 10,800 秒。到 10,800 秒仍有未发送请求时停止派发，排空在途并记录覆盖率。服务正常且独立审计通过时，这两种结束条件均可通过稳定性测试。旧合同按其冻结的规则审计。

351个客户端按冻结源偏移到达，每session串行；忙session不会阻塞其它已就绪session。SQLite只按需解压当前请求，内存不持有全部大payload或全部SSE。每个源ID只尝试一轮，实际transport ID加唯一run前缀，保留source ID/session映射；按原指定网关分发，不声称实现了未经证明的sticky路由。

Day0按实际负载窗口内发出的请求出成绩，保留排空期间结束的结果并注明完成时刻。记录计划数、实际发出数、完成与成功数、未发送清单、覆盖率及逐小时结果，满足 `planned = attempted + unsent`。到期仍未发送的请求保留在未发送清单中。只要阶段完成且证据齐全，即可汇报本轮结果并继续其他测试，窗口和上线判定各按冻结合同执行。

输出plan.jsonl、events.jsonl、terminal.jsonl、raw、raw_not_sent、unsent.jsonl、schedule.json、进度及result.json。保留完整SSE、真实backend usage、HTTP错误体base64/SHA，不把事件数当token，不把未知cache补0，不缩短原输出或thinking预算。原生/前端/双入口metrics前后快照以及独立observer同步采集；不可修改任务分发网关或官方Attention/MoE。

`execution_completed` 表示达到约定的结束条件且采集完成。`coverage_complete` 表示全计划是否发送。`completion_reason` 记录全量完成或到三小时截止，提前结束须从原始终态证明所有计划请求已完成。退出码0不表示请求成功率或稳定性通过，result保持production_verdict=证据不足，等待独立whole-run审计。单请求审计器从原SSE重算完整E2E、首个生成事件和TPOT=(E2E-TTFT)/(actual_output-1)，output<2不补零；上下文豁免按真实typed错误与完整原预算判定。最终业务收据还须落实[逐小时门禁](business-acceptance.md#回放逐小时成功率和上下文拒绝)、原生计数与资源证据。

mode=synthetic仅用于本地HTTP手写fixture，不提供模型/GPU测试信用。当前已做短窗口CPU回归，未声称完成真实351并发/10800秒、全量数据正式回放或最终BSEO曲线。

## 独立整轮验收

```bash
PYTHONPATH=src python3 -m kseo.serving_replay_audit --config /absolute/task_root/replay_task.json --run /absolute/task_root/replay_run_v1 --out /absolute/task_root/replay_independent_v1
```

审计器重新读取完整索引、落盘plan/events/terminal/unsent及每条HTTP/SSE原件，不读取采集器的passed、统计或production_verdict作结论。核对一次尝试、计划=实际HTTP终态+未发送、源到达时间、会话串行、真实并发及固定窗口，保留迟完成者。坏SSE／未知usage算失败并保留分母；只有真实typed上下文错误和完整原预算确超上限才豁免。超时按实际异常类（含URLError底层原因类型）单列，不靠字符串猜测或把504默认为客户端超时。整轮入口退出0仅表示审计执行完成，必须读status/replay_verdict；production_verdict仍为证据不足，整体结论由完整业务bundle与平台审批决定。

真实合同新增冻结whole_run_auditor_source、drain_source、resource_auditor_source、observer_source、resource_contract、parent_platform。parent_platform必须是父任务已冻结的实际平台文件。实际cache_profile也必须明确。当前内置资源收据覆盖单节点全部归属GPU；多机需逐节点聚合实现，不能用一个节点冒充全局覆盖，未具备聚合证明时在发送前拒绝。

observer argv使用examples/adapters/serving_observe_replay.py并传--process-contract外部绝对路径，Mailbox追加本次out/stop/devices/model-log。外部scope schema为replay_resource_scope_v1：冻结host/owner、当前部署六字段、每个长期模型进程PID/start_ticks/PGID/cmdline SHA、全部GPU UUID与计算进程PID、模型日志、健康检查入口、采样间隔上限和连续健康故障门槛（至少60秒）。采集kernel stat、RSS/FD、NVML原文、健康状态和日志，独立重算进程身份、OOM、观察到的健康故障及覆盖窗口；ready=True不能代替首个实际样本检查。

停止业务发送并自然排空后，按drain_policy只读观测至少连续60秒空闲，采样间隔至多5秒。schema为replay_drain_policy_v1，冻结quiet_seconds、max_wait_seconds、sample_interval_seconds和targets；type可为admission或prometheus。必须含当前对外/admission、父平台所有模型服务/admission以及与metrics_urls完全相同的原生/双入口。保留每次HTTP原件，独立确认active_requests/reserved_tokens为0、acquired_total=released_total、native running/waiting为0，不能凭一个瞬时读数声称释放。

泄漏门禁范围预冻结为request_admission_and_running_waiting_only，leaks表示上述请求资源释放异常；通用内存泄漏不据此填0，generic_memory_leaks保持未知，并分别报告真实RSS/FD/显存首尾与峰值。健康检查故障、进程替换、OOM和未知观测维度分开呈现。该口径不声明保留的KV池内存是泄漏，也不声明采样可以穷尽证明所有内存问题。

源码、完整官方tokenizer证明、当前父部署/full API及全部原件仍必须绑定。没有完整数据、监控覆盖或逐小时证据时保持证据不足；已观测到实际失败则如实不通过。完整payload交付不等于已完成真实351并发/10800秒或最终Best曲线。

资源scope另冻结progress_endpoints（每个原生服务的/metrics）和max_no_native_progress_seconds（至少180秒）。保留压缩原文并独立跟踪prompt_tokens_total、generation_tokens_total和running/waiting：健康200不能掩盖在途请求持续无原生进展；空闲不算卡死，计数重置不能当作进展。健康故障与原生无进展分别计区间，无法确认独立事件数量时不编造OOM／卡死次数；没有相应证据不补0。

## 2026-12-01运营负载更新

后续回放入口总并发351，标准稳态总并发261。旧源画像／索引中若记录replay_concurrency=52，不就地改写原件；保留源数据、偏移和会话映射，派生新manifest／索引收据并冻结SHA，再按新业务合同预检。旧21／52结果按原负载保存，不作为新并发验收；源工作日与截止仍按本次交付重新冻结。
