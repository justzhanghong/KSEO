# Day0主要阶段耗时

后续每次Day0任务必须记录主要阶段的实际开始、结束及耗时，并随每个完成case更新报告。使用[统一记录工具](../tools/day0_stage_timing.py)，原始事件追加到`$TASK_ROOT/timing/day0-stage-events.jsonl`，汇总为同目录JSON／MD。报告第1.4节展示分钟，第0章引用阶段汇总。时间记录只用于进度与交付效率，不替代部署就绪、性能或稳定性验收。

## 计时边界

| 阶段ID | 开始 | 结束 |
| --- | --- | --- |
| model-download | 实际发起本轮模型下载 | 本轮所有所需模型文件传输完成，保留下载工具终态／文件清单；后续完整校验另计预检 |
| preflight | 开始环境／镜像准备、文件校验和资源预检 | 实际候选具备启动条件；排队、拉镜像、安装／构建等可另记子阶段 |
| deployment | 开始启动本次模型服务 | 目标版本和全部预定成员就绪，真实交付入口的简单推理请求成功且输出可核对，原件已保存；不能以命令返回、进程存在、权重加载完成或仅health通过代替 |
| download-to-ready（派生） | model-download成功完成 | 本轮第一次deployment成功的真实就绪时刻；包括中间校验、环境准备、资源等待、失败尝试和模型加载，是“下载完模型到真正成功部署”的墙钟耗时 |
| api | 开始完整API／真实Claude客户端验收 | 本轮原始记录、五类客户端与独立核对结束 |
| launch-tests | 开始第0章上线结论依赖测试 | 本轮依赖测试完成；下面的业务、图片等子阶段仍分别记录 |
| standard-cache-speed | 开始100000／768、C261／351、0%／80%／95%六档测试 | 本轮六档及独立核对完成；每个case可用自定义ID另记 |
| steady-load／replay | 实际开始C261稳态／C351三小时回放 | 包括自然排空、监控收尾及独立核对；同时保留原始900／10800秒负载窗口，不能用本阶段耗时代替负载窗口 |
| image-admission | 开始图片能力／限流测试 | 本轮各档、失败恢复及独立核对完成 |
| speed-matrix／stability-1200 | 开始剩余速度矩阵／1200互异样本稳定性 | 本轮请求、排空和独立检查结束 |
| audit／report-delivery | 开始独立审核／报告交付 | 审核收据完成／MD、HTML、PDF及部署包已生成并完成核对与分支同步 |

时间原件保存带时区的ISO8601和秒级差值；统一以UTC记账，展示耗时四舍五入到整数分钟，**不足一分钟写`<1`**。等待和暂停计入墙钟，必要时另列原因。并行阶段、父子阶段及download-to-ready跨度可能重叠，**不能相加当作总耗时**；总墙钟须用任务开始／交付完成两点另算。

每次失败或中断保留原轮次，以`failed`／`interrupted`结束；修复后用新的`--attempt`，不覆盖失败。进行中或缺少结束原件的耗时留空。模型已存在时用`reuse`，说明复用并提供本次可用性校验原件；历史下载耗时未知则留空，不能写0，不能用文件mtime或本次校验时间冒充历史下载完成。没有真实下载完成时间时不生成download-to-ready数值，可另记“本次可用性确认→就绪”。

## 执行方法

在实际工作开始／结束边界调用；以下为操作示例，命令本身不会下载或部署模型。结束证据必须是任务内已关闭、不会继续追加的日志或收据，工具保存其SHA256，后续改变会拒绝汇总。补录`--at`必须来自原始日志并带时区，不能凭记忆估计。

```bash
python3 tools/day0_stage_timing.py start --task-root "$TASK_ROOT" --stage model-download
# 执行实际模型下载，保存下载日志和传输终态到TASK_ROOT
python3 tools/day0_stage_timing.py finish --task-root "$TASK_ROOT" --stage model-download \
  --evidence logs/model-download-final.json

python3 tools/day0_stage_timing.py start --task-root "$TASK_ROOT" --stage deployment
# 实际部署并验证交付入口、全部成员及真实简单推理；保存就绪收据
python3 tools/day0_stage_timing.py finish --task-root "$TASK_ROOT" --stage deployment \
  --evidence deployment/ready.json

# API、业务六档、稳态、三小时、图片、速度矩阵、1200等阶段同样start／finish
# 失败例：finish ... --status failed；新的尝试使用start／finish ... --attempt 2
# 复用例：reuse --task-root ... --stage model-download --evidence preflight/existing-model.json

python3 tools/day0_stage_timing.py report --task-root "$TASK_ROOT" \
  --report-md "$TASK_ROOT/report_by_zh/day0-test-report.md"
python3 tools/report_template.py render --task-root "$TASK_ROOT" \
  --md "$TASK_ROOT/report_by_zh/day0-test-report.md" \
  --chrome /usr/bin/google-chrome --ipc-dir "$TASK_ROOT/tmp"
```

`report`只更新正式MD中唯一的“1.4 主要阶段耗时”小节，不触碰速度列或其他章节；再用原渲染器同步HTML／PDF。旧报告没有该小节时先从新版模板补齐，工具不会猜测插入位置。已使用自动持续报告生成器的任务，将同一汇总表接入现有`analysis_file`的测试说明／过程段，不与MD模板路径同时写同名报告。

外部下载、AIHub排队、原生Dynamo／vLLM脚本及分开的测试adapter同样纳入时间记录，不能只记录控制器存活时间。现有`events.jsonl`的stage_start／stage_finish、case_start／case_finish与下载／就绪原件可交叉核对；没有结束事件不能推断成功。每个Instance仍使用独立日期_秒_UUID目录，整体Frontend部署成功取全部预定成员就绪并完成入口探测的时刻。

此更新只提供记录工具、执行要求和空白模板；不补造历史任务时间，不发模型请求。
