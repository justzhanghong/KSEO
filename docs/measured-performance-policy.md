# 已有速度结果的使用规则

本轮用户已明确确认：已经测过的速度为有效结果，继续推进任务。已有完整合法矩阵126个case、19,980条请求继续用于报告和基线资料；后续已完成的补测也保留有效。

- 每条记录保留实际模型、引擎、GPU布局、源码、入口、负载、统计口径和原始测量来源。
- 重复case可展示最新已完成实测；保留原记录，不跨不同版本平均，也不把历史速度称为新版本测量。
- 新增API、Claude客户端、网关或多模态要求不触发完整速度矩阵重跑；最终服务变更后做必要代表性复验。
- 既有速度有效不代表最终API已通过。两阶段分别补齐纯文本、图文、实际工具往返、缓存复用、流式五类Claude Code真实验收。
- 不同GPU规模、引擎版本或入口的结果按完整部署解释；单项技术收益仍需同资源对照。

任务分发网关源码保持原样。HTTP协议转换只在vLLM模型服务侧完成；前置准入层透传Messages，指标由独立服务采集。

当前仍处于真实验证阶段，最终上线、最佳部署选择、完整交付验收尚未完成。

## 显式最终速度合同

Best默认执行全部合法矩阵。使用已接受结果时，新full合同必须同时提供`final_handoff_asset`和`final_benchmark_scope_asset`，不能通过删除dataset case静默缩减。后者指向父`assets`冻结的JSON：

| 字段 | 要求 |
| --- | --- |
| `schema` | `serving_final_benchmark_scope_v1` |
| `evidence_mode` | `historical_matrix_with_current_revalidation` |
| `workload_sha256` | 完整147行设计的原SHA，含126个合法case及21个越界case |
| `historical_root` | 原`raw_directory`的绝对解析根目录 |
| `historical_bundle` | 已接受完整矩阵的`{path, sha256}`，逐行保留原任务、源码、GPU数及原件SHA |
| `source_tasks` | bundle全部`source_run`到原始`task.json`的`{path, sha256}`映射 |
| `fresh_case_ids` | 唯一合法case，至少覆盖64K/128K×0%/80%/95%前缀，按实际变更增加并发或长度 |

独立Validator重新读取每条旧记录的原始HTTP、真实usage及metrics，核对原任务身份、完整负载SHA、case规格和原件SHA，重算延迟、吞吐及原GPU分母。任一记录不完整则拒绝复用，不向模型发请求。

Runner把旧矩阵审计写入`preserved_performance`，新部署代表case另写`case_results.benchmark`；报告分别给出历史完整覆盖和当前实测范围。不跨版本合并吞吐，不把旧两卡结果重标为新八卡容量。full API、真实Claude五类、1200、3小时和最终冷曲线仍由本次实际部署验证。

只读预审：

```bash
python3 -m kseo.serving_preserved_performance \
  --task "$TASK_ROOT/contracts/best-final.json" \
  --out "$TASK_ROOT/audits/preserved-performance.json"
```
