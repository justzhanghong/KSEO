# 最终饱和点连续扫描

仅用于最佳配置选定并完成稳定性补验之后。扫描器和Platform回调已有CPU资格；只读进程回调单独核验归属，不代表已完成实机20分钟曲线。正式结果必须附完整原HTTP/SSE、冷启动和全部GPU证据。

执行顺序：冻结选择与合同 → 粗步长选C → 全层冷启动 → 全GPU采样及原生零计数 → 1200秒真实Agent DAG → 自然排空 → 原生空闲及同组进程核验 → 独立点审计 → 更新Best同名报告并确认 → 下一C。

## 冻结与启动

1. 保留选中配置的实际镜像、源码、原生模型、配置与GPU身份；完成最终full API、真实Claude五类、1200样本和3小时补验，并分别记录业务SLO及技术稳定性结论。外部选择证明必须为measured、role=evaluator，绑定本部署完整identity与final_configuration_stable；不能借用其他部署的通过标记。
2. 将Validator、控制器和适配器导出到候选外的不可变目录。使用[点审计合同](agentx-point-auditor.md)冻结完整evaluator manifest、审计策略、DAG/ID配方及运行资产。服务源码和Validator源码分别标识。使用v2点策略预先冻结所属后端HTTP Date的偏移／漂移／不确定度门槛，point_assets.service_platform_config必须与binding.assets.platform_config完全相同，并与runtime.platform_config_sha256一致。
3. 填写examples/agentx-platform-binding.json与examples/agentx-scan.json的绝对路径/SHA；占位模板不能执行。scan中point_assets、identity、selection_evidence须与binding一致。service_run_directory指向拥有唯一存活部署的Platform registry，task冻结完整后端组；remote_python位于所属Pod内。实例、PD及共享池全部启用层须由原冷启动adapter覆盖；未知持久缓存不能假定已清空。
4. 按实际模型预设并冻结initial_step，例如64。先64、128、192粗扫；找到达标/超限区间后细化32/16/8/4。若首点超限向下细化到4，最小步长4。每个C一轮1200秒，已核验的有效点不重测。全部通过则继续粗扫；非单调或技术错误停下保留证据，不能把错误当正常饱和边界。
5. 预先连接报告写入方：它读取report_inbox中的*.request.json，独立核验point_audit，更新同名Best的MD/HTML/PDF，并生成同名*.ack.json。ack包含point_audit_sha256、三份不可变生成文件的path/SHA，以及report_data资产；该源JSON的final_curve_evidence.points必须包含本点audit SHA与精确statistics。返回旧报告或只touch完成文件不会解锁下一并发。模板的报告邮箱必须有真实消费者。

```bash
PYTHONPATH="$EVALUATOR_ROOT/src" python3 -m kseo.serving_agentx_scan \
  --config "$TASK_ROOT/contracts/agentx-scan.json" \
  --out "$TASK_ROOT/runs/final-agentx-scan"
```

prepare通过Platform完整重启自有易失后端，启动observer并保存native-before、后端/proc与GPU进程原件；不会修改网关源码或调度策略。collect只在正式1200秒内发新请求，之后自然排空。finish重新读取registry中的新model_command，等待原生running/waiting归零、保存after原件并等GPU采样覆盖排空后再停observer。审计器重建原HTTP、源预算与DAG依赖，并独立复算物理证据。点前后独立保存所属后端健康接口Date原件；GPU窗口按时差区间保守校正，进程探针用独立RPC提交／完成范围核验。NFS终态可见性延迟不会被当作时钟漂移，不能用无关网关时钟代替；不改系统时钟。

横轴=1/Q90(完整E2E秒/实际输出token)，不是1/P90(TPOT)；纵轴只计1200秒内完成请求的实际输入（含缓存）+输出（含思考），除以全部实际GPU数及1200秒。迟完成请求进入延迟统计，不进入窗口吞吐。P90 TTFT≤10秒、P90 TPOT≤50毫秒分别判断；Mean与P90都保留。点内自然积累缓存允许，点间继承或预热禁止。

## 失败恢复

每个adapter保存实际PID、start ticks和wait取得的退出码。扫描目录排他加锁；不同时运行第二个控制器。

- 仅报告失败：先修复报告消费者，再使用--resume-report仅补报告；或--resume补报告后继续扫描。两者都不重发该C模型请求。
- 报告已确认后控制器退出：--resume重新核对冻结合同、所有已接受点原件和报告SHA后继续下一C。
- 冷准备、采集、收尾或独立审计失败：停下人工核对；控制器禁止自动重测，也不接受未完成物理步骤的恢复。finish在失败路径仍停止该点自有observer。保留原件，不改门槛。
- 更换模型/服务配置、GPU或负载：另开有明确身份的实验，不把不同配置的点连成同一曲线。

```bash
PYTHONPATH="$EVALUATOR_ROOT/src" python3 -m kseo.serving_agentx_scan \
  --config "$TASK_ROOT/contracts/agentx-scan.json" \
  --out "$TASK_ROOT/runs/final-agentx-scan" --resume
```

上述自动化不会将采集器COLLECTED改成通过；独立审计单独出具measurement_verified。报告逐点确认也不等于业务上线审批。最终实机曲线、容量结论及上线结论以各自真实证据为准。

正常模型服务准入限流可在首个正式请求前选择[严格的过载识别策略](agentx-admission-overload.md)：独立原HTTP核对的准入429仍算失败点，可作为上界细化；其余错误或证据不全仍停测。缺省策略仍为遇到任何错误即停止，不允许事后改判已测点。
