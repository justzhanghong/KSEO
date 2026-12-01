# 三小时回放结果的独立报告确认

C351 回放全量完成或达到三小时截止后，先保存全部原始 HTTP/SSE、计划、调度、终态、未发送、原生指标、进程与 GPU 监控和在途排空材料，再运行冻结的独立整轮审计。采集器退出 0 只表示执行结束，不能直接写“稳定性通过”。

`examples/adapters/serving_replay_report.py` 提供外部报告消费入口：

```bash
python3 examples/adapters/serving_replay_report.py \
  --registration <frozen_replay_report_registration.json> \
  --audit-directory <task_dir>/report_rechecks \
  --out <task_dir>/report_snapshot.json \
  --markdown-out <task_dir>/report_by_zh/_process/replay-section.md
```

注册合同为 `serving_replay_report_registration_v1`，冻结当前父任务、运行目录、执行器合同、独立审计源码 manifest、报告消费脚本和参考速度表列。执行器合同为 `selected_replay_operator_v1`，在 `files` 内冻结 `parent_task`、`external_manifest`、`operator`、`report_consumer`，并固定 `parent_run`、`collector_source_sha256`、`replay_directory`。回放目录采用父任务 `steps/business_acceptance/delivery/replay`，Day0 也允许 `steps/launch_conclusion_tests/delivery/replay`；其中保存 `contract/task.json`、`raw-run/` 与 `independent/audit.json`。

报告执行以下关键步骤：

1. 核对冻结的当前父部署身份、模型源码、镜像、有效配置和 GPU 分母；原始采集与独立审计进程都必须有真实退出码 0。
2. 在冻结的 evaluator 包内另起进程，从完整原件重新执行整轮审计。统计、源计划、原生计数和资源结论必须与初次独立审计逐项一致；不能只读取 producer 的通过标记。
3. 生成同一内容源的 Markdown／HTML／PDF，并在数据文件写入 `business_current_replay_evidence`。正文使用 `case_anchor(point)` 和 `expected_tables(point)`，保留实际发送、未发送、发送覆盖、最差小时成功率、原生与资源维度。未知值保持空白。
4. `acknowledge` 验证三格式 SHA、PDF 文件头，以及 Markdown／HTML 中实际可见表格的全部列和值，才生成 `replay_business_report_ack_v1`。执行器收到确认后才能继续下一个业务负载或最终验证；完整 PDF 视觉与导航验收仍单独完成。

输入分桶和总体性能均使用冻结参考的三组 9／8／10 列，不自定义速度列。每桶成功样本不足 100 时不展示分位数。吞吐只计实际负载窗口内完成的成功请求，以实际秒数为分母，延迟保留在途自然排空；各桶共用同一个混合流量并发 351 和整个窗口，不能解释为各桶分别运行 351 并发。“固定256数”按实际输出计数，变长输出不能据此判为失败。超限拒绝及未发送分别保留，不冒充完整源计划已经发送。

## 回放实测分布与缓存命中率

回放结束并排空后，以独立核对通过的服务端最终 usage 统计实际输入、输出和缓存读取 token。核对完整 HTTP/SSE、停止事件、实际缓存分项、原始输出预算和原生上下文。保留离线分词计数及其与最终 usage 的差异以便对账，实测长度和实际缓存命中率使用核对后的服务端用量。最终 usage 缺失或内部不一致的请求列为异常。计入负载窗口内发出、排空期间完成的成功请求。表中同时列出实际发送数、纳入统计数、未纳入的失败或拒绝数，以及窗口后完成数。未发出的源样本留在覆盖率统计中。

- 输入、输出各自按 16K（16,384 token）等宽分桶。区间左闭右开，例如 `[0, 16384)`、`[16384, 32768)`。展示每桶请求数及占该指标有效样本的比例。
- TTFT 按 `100 / 250 / 500 / 1000 / 2000 / 5000 / 10000 / 20000 / 30000 / 60000 ms` 划分区间。TPOT 按 `5 / 10 / 20 / 30 / 40 / 50 / 75 / 100 / 150 / 200 ms/token` 划分，均展示请求数及占比。末桶覆盖最后一条边界及以上。TPOT 用 `(E2E−TTFT)/(实际输出 token−1)`，输出少于 2 token 的计入单列样本数。保留原速度表中的分位数。
- 实际缓存命中率为最终 usage 中实际缓存读 token 总数除以实际总输入 token。理论命中率以同一分母计算。同会话相邻两条成功请求的理论命中量为经目标 tokenizer 验证的最长公共输入前缀，且最多计入任一请求的实际输入 token 数。首条及前一条未成功的请求在这一口径下记 0。计算假设这些前缀可完整复用，未折扣块对齐、路由或淘汰。理论值只覆盖这个复用范围，所需前缀证据缺失时留空并列出可核对请求数。

`--markdown-out` 在审计就绪后产出包含证据编号和全部回放表格的 Markdown 片段。将片段填入主报告第 5.2 节的实测区域，以同一份 Markdown 渲染 HTML 和 PDF。新增分布表独立于固定速度表，报告确认时逐列核对 Markdown 与 HTML。

报告重试只重新读取原件和生成文档。已经独立复核并缓存的证明仍会逐文件检查原始 SHA；原始材料变化、审计失败或可见表格不一致时不确认，也不自动重发模型请求。该报告只证明回放这一项，不代替能力回归、整体验收或平台上线审批。

同一case在后续报告生成时保留初次真实回执及其不可变生成目录，不用新文档路径覆盖旧回执。确认函数会同时核对新旧文档中的同一点证据和可见表格；后续case或曲线更新不会使已完成case的回执失效。


## 失败列中的上下文豁免

原速度表的列名和列数保持不变。只有原始HTTP400错误体SHA、Anthropic类型／code、独立tokenizer输入和原输出预算共同证明超过该模型原生上下文的拒绝，才既不计成功、也不计“失败/未完成”。表前单列豁免数量，因此完成数＋失败数可以小于请求总数；429、5xx、超时、取消和其他错误仍计失败。缺少上下文、错误体或预算证明不得默认豁免，普通400不能冒充预期拒绝。各输入桶用同一口径，成功率的全部请求和合规分母同时保留。

当前点必须携带源业务合同冻结的`native_context_tokens`，不可根据模型名称猜测。已有冻结报告或外部消费者使用旧格式时，保留其原件与来源，通过另行冻结的报告复核步骤修正呈现；不改旧合同／原测量，也不重新发送有效性能或三小时请求。
