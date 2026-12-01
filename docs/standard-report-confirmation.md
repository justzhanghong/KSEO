# 标准负载报告确认

每个标准C261 case在独立原件审计后更新同名报告。报告端使用examples/adapters/serving_standard_report.py再次执行冻结的serving_standard_audit，重建原HTTP/SSE、实际调用截止、原生计数及进程／GPU窗口，确认真实Markdown、HTML、PDF及发布数据后才写确认。测试端随后进入下一阶段；负结果同样保留并发布，不会被改成业务通过。

## 注册

首次标准请求前在候选源码之外冻结注册JSON及工具SHA。schema为serving_standard_report_registration_v1，workflow为day0或best。注册字段如下：

| 字段 | 内容 |
| --- | --- |
| consumer_source | 本工具文件的path／sha256，独立于候选目录 |
| parent_task、parent_run | 完整父合同资产与所属运行目录 |
| operator_contract、operator_state | 已冻结的标准执行者合同资产、其动态状态文件路径 |
| validator_manifest | 独立采集／审计发行包的完整源码manifest资产 |
| standard_directory | 父步骤下delivery/standard-load，Best位于business_acceptance，Day0还可位于launch_conclusion_tests |
| report_columns | 从交付参考HTML冻结的原三组速度表列资产，保持列名／顺序／单位 |

执行者合同使用selected_standard_operator_v1或standard_operator_v1，冻结parent_run、files.parent_task、files.external_manifest、files.operator及collector_source_sha256。状态文件提供真实standard_contract资产和identity；采集与独立审计各有wait取得的actual_returncode。未完成case、无真实终态或不同父部署不会被当作已核验点。

```bash
PYTHONPATH="$VALIDATOR_ROOT/src" python3 "$REPORT_TOOLS/serving_standard_report.py" \
  --registration "$TASK_ROOT/contracts/standard-report.json" \
  --audit-directory "$TASK_ROOT/reports/standard-report-audits" \
  --out "$TASK_ROOT/reports/standard-report-snapshot.json"
```

snapshot的points为空时只表示尚未就绪。真实点会在独立解释器再次复算，保留原audit SHA、身份、统计、原生计数、资源结论和窗口吞吐。新报告审计不能覆盖原始测试目录；缓存的已完成审计仍检查原件SHA，报告恢复不重新发送模型请求。

## 生成报告与确认

报告平台将该点写入报告数据business_current_standard_evidence，并使用case_anchor与speed_tables提供的原列和数值生成Markdown、HTML。三组速度表之后可以补充分桶、错误、资源与来源解释；少于100个成功样本的桶保持分位数空白。延迟覆盖自然排空的成功请求，窗口吞吐只计固定窗口内完成请求，全部实际GPU计入分母。固定256数按真实输出统计；标准请求预算768及长度不符另行说明。

完成三格式渲染、实际发布并更新同一代索引后，调用acknowledge(snapshot, report_data_asset, files, ack_path)。files必须有md／html／pdf的真实path和SHA。确认器会核对发布数据与独立点完全一致，并逐表核对Markdown、HTML可见列和数值；仅保留证据编号、返回旧报告或错列错数都不能继续。PDF文件SHA和基本格式也进入确认，目录、书签和视觉质量仍需正式QA。

确认schema为standard_business_report_ack_v1，包含原audit资产、report_data资产及三格式资产。执行端必须再次验证这些资产和本点统计。若仅报告失败，恢复报告消费／渲染／确认，保持原模型请求及原审计目录；禁止自动重复此case。标准负载报告确认不代签生产上线或平台能力审批。

后续报告生成仍保留同一case的第一份回执，重新核对初始文档的SHA、证据和可见表格后复用，不用新生成目录改写旧回执。新旧文档任一侧变动或证据不同均不确认。
