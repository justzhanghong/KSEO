# 最终测试逐case报告发布

最终full部署可将`observe_start`和`observe_stop`接入冻结的外部报告桥接。每个性能点或1200样本轮结束后，独立复算原始请求、冷缓存、GPU窗口和进程身份；报告端再次复核，发布Markdown、HTML、PDF及对应数据后返回确认，执行端再继续下一点。历史完整矩阵与本次代表复验分别记录。

## 外部工具与注册

将`examples/adapters`中的三个文件复制到候选不可写的外部Validator目录，并由父合同`assets`冻结其路径和SHA256：

- `serving_final_evidence.py`：独立读取本次最终部署原件。
- `serving_final_report_bridge.py`：包装既有observe生命周期，采集只读进程证明并等待报告。
- `serving_final_report_consumer.py`：报告端复核请求和原件，限制每次只新增一个case，生成发布确认。

注册JSON固定`schema=serving_final_report_registration_v1`、`workflow=best`、`mode=measured`。以下字段均由父合同冻结，注册本身也必须列入父`assets`：

| 字段 | 内容 |
| --- | --- |
| `task_path`、`run_directory` | 新full父合同与独占的新运行目录 |
| `source_manifest` | 实际运行源码manifest的`{path, sha256}`，整体SHA须等于本轮`inputs.source_sha256` |
| `bridge_source`、`auditor_source`、`consumer_source` | 三个外部工具的`{path, sha256}` |
| `inbox_directory` | 报告端接收request、写入ack的目录，正式运行前创建并激活消费者 |
| `observation_policy` | 下表门槛，须在本轮首次请求之前冻结 |

| 监控门槛字段 | 含义 |
| --- | --- |
| `max_gpu_sample_gap_seconds` | 相邻GPU采样允许的最大间隔 |
| `max_gpu_boundary_gap_seconds` | 请求区间两端允许的采样边界间隔 |
| `max_abs_host_clock_offset_seconds` | 独立健康响应给出的远端时钟偏差区间，整个区间须在范围内；NFS状态回传等待不计为时钟不确定度 |
| `max_host_clock_offset_change_seconds` | 点前后健康响应偏差区间中点的最大变化 |
| `max_controller_clock_shift_seconds` | 控制端及GPU采样wall/monotonic偏移变化范围 |

这些字段不提供隐式放宽值。先在实际就绪节点观察采样和时钟，再冻结本轮政策；旧运行若未满足其原政策，保留原不通过结论。

## 父workflow接入

桥接配置指定注册资产、原生命周期命令及远端只读探针：

```json
{
  "registration": {"path": "/external/final-report-registration.json", "sha256": "<sha256>"},
  "lifecycle_command": ["python3", "-m", "kseo.serving_search", "--config", "/external/final-dispatch.json"],
  "process_probe_source": {"path": "/external/frozen-source/src/kseo/serving_process_probe.py", "sha256": "<sha256>"},
  "remote_python": "/external/runtime/bin/python3",
  "report_observation_seconds": 1800
}
```

配置和process probe也须加入父`assets`。将两个observe adapter指向桥接，保持`PYTHONPATH`为父合同冻结的实际源码，其他生命周期继续使用原adapter：

```bash
python3 "$TASK_ROOT/validator/serving_final_report_bridge.py" \
  --config "$TASK_ROOT/contracts/final-report-bridge.json"
```

Runner原有环境提供运行目录、阶段、身份和`benchmark-<case_id>`或`stability`。桥接重新读取最新平台登记，使用清KV后的实际`model_command`。点前后只读探针检查全部GPU上的计算进程属于本后端，关键进程PID/start ticks/argv保持一致。使用合同中对外模型服务健康地址采集原始HTTP Date及本地请求时序，独立解析时钟偏差；进程完成证明和NFS文件可见性等待单独记录。GPU采样、监控阶段、控制端请求时序和时钟范围须完整对应本点；只存在一行GPU采样不能作为完整窗口通过。

性能case重新读取实际usage、HTTP/SSE和metrics，并与固定负载逐条比对。每点的冷缓存epoch和模型进程必须独立；1200样本另核对唯一请求数。核心API必须来自本次部署的full范围。单case审计通过仍不代替真实Claude五类、三小时回放、最终冷曲线、平台能力或上线批准。

## 报告端与确认

交付报告平台调用consumer的`snapshot(registration_asset, published_keys, audit_directory)`，从FIFO队列取至多一个新case，在独立解释器重跑相同冻结Validator，再渲染报告。保留每点的`case_kind`、`case_id`、`identity`、`runtime`、`statistics`和`case_audit_sha256`；将完整snapshot写入报告数据的`final_deployment_evidence`。Markdown和HTML列出case ID及审计SHA前16位，速度表使用约定原列。

### 后续请求追加辅助访问日志

最后一个性能点结束后，同一后端可能继续执行1200样本测试，并向模型服务访问日志追加内容。消费者对该点的统计、API、冷缓存、GPU／进程和逐请求原件继续逐项核对；只对该点冷启动目录内以`model_service_requests.jsonl`结尾的辅助访问日志允许精确前缀核验。

原审计与独立复算的所有非日志字段必须完全相同，其余原件仍须匹配整文件SHA。原审计和独立复算各自记录的日志SHA，必须分别对应当前日志中逐字节相同的前缀；消费者在独立审计目录保存不可变前缀副本，并返回`auxiliary_access_log_prefixes`。任一原字节改写、其它原件改变、错误case目录或稳定性日志均不能使用该例外。

报告保留该字段及其适用范围，说明已测点原件的只读复核。日志、原合同、原统计与已有发布确认均不改写；该复核不增加请求数，也不作为新模型测量。已运行的旧协议保持冻结，不能通过升级分支重标原速度来源。

三个格式及数据均成功生成、发布索引已指向同一代文件后，调用`acknowledge`写入不可变确认。执行端复核三个文件SHA、注册SHA及该点的统计和运行身份，不能仅凭“报告完成”标志继续。发布确认不代替最终PDF目录/书签、页面及视觉QA。

等待报告时可修复消费者并继续原等待。需要单独恢复报告发布时，保留原运行环境后执行：

```bash
python3 "$TASK_ROOT/validator/serving_final_report_bridge.py" \
  --config "$TASK_ROOT/contracts/final-report-bridge.json" --report-only
```

`report-only`复用已采集的原件，不调用模型、重启后端或再次启动监控；报告恢复和父workflow的状态恢复分别记账。CPU检查只证明桥接与拒绝逻辑，最终实际部署的逐点验证另留实测证据。
