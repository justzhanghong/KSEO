# 优化归档交接与最终部署

优化期只测完整输入≤100000的case。选定配置后，用新的full合同部署并完成长输入、真实Claude、1200样本、3小时和最终冷缓存曲线。`final_handoff_asset`提供两个阶段之间的正式入口，接续已完成的三组优化测量，不再发起一轮搜索。

## 关闭原优化运行

等待原搜索子进程真实退出、全部trial完成并清理；保留原wait记录、合同、源码、API、oracle、逐点冷启动、GPU窗口、原HTTP和统计。使用原运行所属的公开`serving-cleanup`入口释放服务和资源锁。原parent即使停在复盘边界，也保留其真实`PAUSED_CLEANED`状态，不改成`COMPLETED`。

执行Agent在原运行目录之外生成归档摘要、数据后复盘和选择材料。复盘绑定原identity及`digest({identity, config_sha256, candidates})`，明确`decision=accept_cohort`、已解决方向和理由。摘要candidate/trial须与原`search_state.json`逐项相同。三组指标、API/oracle、冷启动和GPU证明仍由独立Validator读取原件重算。选择须属于原Pareto集合，符合原冻结的单场景规则；单批接受不等于最终全局最优。

随后冻结原运行全部文件的相对路径和SHA清单。清单生成后，原目录不得新增、删除或改写文件；外部复盘不写回原目录。未知、缺失或技术失败不能用手填PASS取代。

## 冻结新父合同

新合同保留`acceptance_profile=serving_v1`、`workflow=best`、`mode=measured`，显式`execution_phase=full`。常规基线、资源锁、模型/运行时全量预检、生命周期、业务验收及独立复现要求继续生效。

| 字段 | 冻结内容 |
| --- | --- |
| `final_handoff_asset` | 父合同`assets`内的交接JSON，绝对路径及SHA256 |
| `search_contract` | 新调度JSON，`execution_phase=final_validation`，只含一个`id=baseline`的已选配置；用于生命周期，不执行搜索 |
| 新平台配置 | 原所选候选等价的官方参数、模型、运行时、完整KV组件及清理策略；API改为full范围 |
| 新源码manifest | 实际新运行源码的完整文件SHA及整体身份，与原优化源码分别记录 |

交接JSON固定`schema=serving_final_handoff_v1`、`kind=preserved_measured`、`source_run`及`selected_original_candidate`，`assets`必须恰好包含以下十二项，每项为`{path, sha256}`：

| 资产 | 原件及用途 |
| --- | --- |
| `source_task`、`source_identity`、`source_registry`、`source_state` | 原运行`task.json`、`steps/search/identity.json`、`search_state.json`、`state.json` |
| `source_search_process` | 原`steps/search/process.json`真实wait退出0证明 |
| `source_cleanup` | 原运行归属清理result，含原身份及全资源池GPU空闲原件 |
| `source_manifest`、`final_source_manifest` | 原优化、新最终验证源码的独立manifest，原模型版本不重标 |
| `source_inventory` | `{root, files}`，原运行全部文件相对路径到SHA256的清单 |
| `archive_result` | `evidence_mode=preserved_original_measurements`，原identity、candidate/trial、聚合、selected及终止复盘绑定 |
| `review`、`selection` | 原目录之外的冻结复盘、`{candidate_id, pareto}`，不能替代测量原件 |

父合同另行冻结新平台配置及组配置、组件配置和模型/运行时manifest。Validator只允许源码/配置根路径及服务地址迁移；TP/DP/EP、调度、模型、KV层或原生参数改变不能冒用旧选择，应先完成新的比较。

## 执行与验收

可先只读预审，不部署模型、不清KV、不占GPU。退出0仅说明交接证据可用：

```bash
python3 -m kseo.serving_handoff \
  --task "$TASK_ROOT/contracts/best-final.json" \
  --out "$TASK_ROOT/audits/final-handoff.json"
```

然后执行新的正式workflow：

```bash
kseo best "$TASK_ROOT/contracts/best-final.json" \
  --run-dir "$TASK_ROOT/runs/best-final"
```

Runner在独立子进程内复算归档，将结果写入`results.search_import`，原candidate ID和source identity单列。新`search_selection.json`仅调度已选配置，不产生假搜索结果，不向当前`case_results`注入历史速度。

新部署重新完成full API、Claude Code文本/图文/工具/缓存/流式、冻结性能复验、1200样本、C21标准100000/768、C52三小时、原生长度边界、新部署独立复现和最终曲线。能力项未测留空；生产性能不通过如实报告，交接审计不代签上线通过。

默认执行全部合法矩阵。仅当用户已接受完整历史速度且新父合同冻结`final_benchmark_scope_asset`时，按[速度保留合同](measured-performance-policy.md#显式最终速度合同)保留原矩阵并另测当前代表case。历史GPU数、镜像、协议、源码和吞吐保持原来源，当前SLO容量以本次实际测量为准。

最终审计再次读取原件重算归档及保留矩阵，与本轮子进程证明逐项比较。原件变化、来源不完整或新配置漂移即失败，不能靠缓存的PASS交付。
