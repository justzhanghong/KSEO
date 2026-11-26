# Workflow的统一API与真实客户端验收

`examples/adapters/serving_api_with_clients.py`是可配置的API adapter。它在服务保持运行时依次执行核心11项HTTP验收、真实Claude Code五类任务、独立客户端raw重算、补充工具/思考/三阶段双metrics及schema检查；任一失败使整个adapter失败。无需改动任务分发网关或vLLM核心算子。

把任务合同的`adapters.api.command`指向：

```json
["python3", "<repository>/examples/adapters/serving_api_with_clients.py", "--config", "<api_clients_config.json>"]
```

`cwd`、`PYTHONPATH`和任务临时目录由外部adapter合同提供。控制器传入`KSEO_RUN_DIR`、`KSEO_STAGE_DIR`、`KSEO_IDENTITY_PATH`、`KSEO_RESULT_PATH`；验收读取当前实际deploy身份，拒绝继承另一部署的通过记录。核心API原始证据仍位于API阶段根目录，兼容既有独立重算和恢复机制。

配置包含：

| 字段 | 内容 |
| --- | --- |
| platform_config | 被测部署的冻结平台JSON；从中读取api_acceptance_config |
| client_contract | 明确冻结五类任务、已授权执行用户/UID、客户端副本SHA/版本、图像、工具文件及缓存基础数据的JSON |
| client_capture / client_auditor | 仓库提供的serving_capture_claude.py / serving_audit_claude.py绝对路径 |
| client_command | 以授权用户执行capture的argv数组；支持{client_capture}、{client_contract}、{client_out}占位符 |
| supplement_capture | serving_capture_api_supplement.py绝对路径 |
| supplement_semantic_auditor / supplement_schema_auditor | 两个独立补充审计脚本绝对路径 |
| tool_assets | 上述五个工具的path/sha256列表，运行前验真 |
| selection_file | Best最终部署可填{run_dir}/search_selection.json，绑定实际选中candidate和platform SHA |

`client_command`的权限切换由部署环境已授权的执行器提供，不在工具里存储口令或硬编码用户。采集器对副本和原可执行文件核SHA，以合同指定用户运行，使用任务内隔离配置。任务合同还必须冻结此adapter及独立审计工具，优化候选不得改写。

核心API先于补充采集，使HTTP首次路由的惰性Prometheus标签在三阶段采样前建立。三次顺序采样仍严格比较标签、类型和单位，不删除差异以求通过。原始证据和失败不覆盖，新部署重新运行，最终报告区分当前服务、历史性能与CPU合同测试。

## PD部署的指标计数

本分支`serving_pd`桥接服务在`/metrics`和`/v1/metrics`保留`kseo_phase="prefill"`与`kseo_phase="decode"`，外层原样网关另有`kseo_backend`标签。核对原生计数时按后端、engine和phase区分series，保留两阶段的原始增量；客户端输出对应的计数使用Decode阶段。

例如，四个响应各实际输出32 token时，本分支桥接实现的计数如下。Prefill每请求产生一个交接token，Decode返回完整输出；示例用于说明计数关系，实际验收仍从响应usage与原始metrics复算。

| 原生计数增量 | Prefill | Decode | 客户端口径 |
| --- | --- | --- | --- |
| TTFT观测次数 | 4 | 4 | 4个响应 |
| ITL观测次数 | 0 | 124 | 128个输出减去4个首token |
| 生成token数 | 4 | 128 | 实际返回128个输出 |

两阶段求和会得到8次TTFT和132个生成token，不能作为上述客户端响应数和输出数。使用`kseo_phase="decode"`筛选对应原生series；多后端时继续保留并核对各`kseo_backend`，缺失或不明标签应保留为失败或未确认。

客户端TTFT按请求提交至首个有效生成输出计时，包含路由、排队、Prefill、传输和首次Decode等实际等待；后端单阶段TTFT分别解释。TPOT由每条响应的实际输出和首尾生成时间计算，再统计Mean/P90。原生ITL按真实token间隔另列；只有直方图时注明P90的桶内估计与桶界，SSE事件间隔不能当作token ITL。

该说明不改变验收器或指标数据。核心API、真实Claude五类、补充语义/schema及最终部署身份仍分别验收；HTTP成功或计数吻合不代替其余门禁。
