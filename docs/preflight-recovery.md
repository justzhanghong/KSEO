# 预检观测超时后的恢复

模型或运行环境有大量文件时，一次控制器等待窗口可能先到期，而原 worker 命令仍在执行。先读取原 command status，并通过该 worker 的新只读观测核对原 PID 与 start_ticks、实际读取进展。保留原失败和清理记录；原命令仍存活时继续观察同一 handle，不重新发起重复校验。

本分支提供标准库外部适配器 `examples/adapters/serving_reuse_preflight.py`。它供执行 Agent 在**新冻结恢复合同**中显式接入，不改变 `kseo day0/best` 的原预检行为，不把观测超时自动改为成功。

## 允许复用的范围

仅允许复用部署前观测超时的完整文件校验。原任务必须是相同 measured Workflow、相同模型／源码／镜像／负载／资源与平台配置，原控制器记录观测超时、未产生部署或测试case且已清理。原 worker 命令必须真实 `COMPLETED`、exit_code=0，owner、host、PID/start_ticks、时间、完整 argv 与环境匹配。

模型、运行时补丁和完整环境 inventory 的检查结果必须逐文件齐全、无重复且全部通过。原独立文件校验器须在原合同冻结，原任务、平台、失败报告、命令请求／终态、结果和全部manifest须在新合同 `assets` 固定实际 SHA256。RUNNING、部分结果、别的模型、少查文件或只给通过布尔值均拒绝。

`previous_platform` 必须是原任务 `platform_config` 声明的文件，并与新合同平台配置一致；不能提供另一份未声明的平台文件来代替原证据。

## 外部 adapter 接入

恢复配置包含这些任务内文件引用：

```json
{
  "previous_task": "<previous_task_json>",
  "previous_platform": "<previous_platform_json>",
  "previous_report": "<previous_terminal_report_json>",
  "command_request": "<original_command_json>",
  "command_status": "<original_completed_status_json>",
  "verification_output": "<original_full_verification_json>"
}
```

执行 Agent 先冻结这些文件的实际摘要，再在持有原资源锁、初始化本次 Platform 的外部 adapter 中调用：

```python
from serving_reuse_preflight import validate_certificate, preflight_with_completed_verification

certificate = validate_certificate(recovery_config, task, task_root)
preflight_with_completed_verification(platform, certificate)
```

将本分支 `examples/adapters` 加入该 adapter 的模块路径，并将 helper 本身的 SHA256 加入新合同；恢复配置的路径应解析到固定任务根内。证据验证只读原记录，不改旧合同、命令、raw 或失败结论。

文件SHA检查明确记为**复用原成功命令**；恢复时仍重新查询 AIHub 归属、镜像／运行状态、集群库存、GPU身份和模型文件元数据。正式部署前再以当前 worker 检查节点及GPU空闲情况，取得新的部署ID。后续 API、真实客户端、性能及稳定性仍按当前任务分别完成，不继承先前模型服务的通过结论。新报告保留 `reused_verification` 的原命令PID、终态、文件计数和摘要。

该入口不适用于模型文件损坏、运行环境改变、数值失败、已经产生测试结果的中断或未知资源归属；按相应故障保留证据并制定新任务。API取消／冷却后的正常恢复见[API阶段隔离](api-recovery.md)。
