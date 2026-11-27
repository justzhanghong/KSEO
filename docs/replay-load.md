# 源画像Messages回放采集入口

本入口已接入到达调度、完整数据证明、当前父部署及API原始验收绑定，输出完整计划/尝试/未发送/raw SSE。完整三小时实机尚未执行；独立whole-run收据（全量raw、实际并发/覆盖、原生计数及资源/OOM/重启/挂起/泄漏）仍需接入。单请求独立解析器和本地合成HTTP回归不能替代该收据。

```bash
PYTHONPATH=src python3 -m kseo.serving_replay_load --config /absolute/task_root/replay_task.json --out /absolute/task_root/replay_run_v1
```

## 固定阶段和数据

合同schema为`service_replay_load_v1`，`mode`明确measured或synthetic。真实回放固定`concurrency=52`、`duration_seconds=10800`，冻结request_timeout_seconds、gpu_count和当前部署的/v1/messages。Day0在上线结论阶段执行；Best只接受full最终合同，并核对父runtime的candidate_id、platform_config_sha256与已选search_selection一致。optimization合同不能进入此入口。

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

52个客户端按冻结源偏移到达，每session串行；忙session不会阻塞其它已就绪session。SQLite只按需解压当前请求，内存不持有全部大payload或全部SSE。每个源ID只尝试一轮，实际transport ID加唯一run前缀，保留source ID/session映射；按原指定网关分发，不声称实现了未经证明的sticky路由。

到10800秒停止新HTTP尝试，在途自然排空。记录dispatch intent、HTTP尝试、终态和完整unsent清单；若序列化/日志写入后已经到期限，采集器在HTTP操作前再次检查，未发送材料单独保留。planned=attempted+unsent，背压不能被隐藏为已完成全量回放。不重复请求来补满窗口，不将超过窗口的晚完成删除。

输出plan.jsonl、events.jsonl、terminal.jsonl、raw、raw_not_sent、unsent.jsonl、schedule.json、进度及result.json。保留完整SSE、真实backend usage、HTTP错误体base64/SHA，不把事件数当token，不把未知cache补0，不缩短原输出或thinking预算。原生/前端/双入口metrics前后快照以及独立observer同步采集；不可修改任务分发网关或官方Attention/MoE。

execution_completed仅说明固定窗口和原始材料采集是否完成；coverage_complete另说明全计划是否尝试。退出码0不表示请求成功率或稳定性通过，result保持production_verdict=证据不足，等待独立whole-run审计。单请求审计器从原SSE重算完整E2E、首个生成事件和TPOT=(E2E-TTFT)/(actual_output-1)，output<2不补零；上下文豁免按真实typed错误与完整原预算判定。最终业务收据还须落实[逐小时门禁](business-acceptance.md#回放逐小时成功率和上下文拒绝)、原生计数与资源证据。

mode=synthetic仅用于本地HTTP手写fixture，不提供模型/GPU测试信用。当前已做短窗口CPU回归，未声称完成真实52并发/10800秒、全量数据正式回放或最终BSEO曲线。
