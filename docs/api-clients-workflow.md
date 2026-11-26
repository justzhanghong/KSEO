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
