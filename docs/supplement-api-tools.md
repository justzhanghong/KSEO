# 补充API验收工具

Day0与Best均提供独立HTTP采集、语义审计和schema审计工具。三者只通过实际接口和保存的原始响应验证服务，不修改网关、Attention或MoE。

```bash
python3 examples/adapters/serving_capture_api_supplement.py --config <supplement_contract.json> --out <new_capture_directory>
python3 examples/adapters/serving_audit_api_supplement.py --config <supplement_contract.json> --out <new_capture_directory> --report <semantic_report.json>
python3 examples/adapters/serving_audit_api_schema.py --config <supplement_contract.json> --out <new_capture_directory> --report <schema_report.json>
```

合同包含base_url、model、short_payload_file、load_probe_prefix_ids和identity。采集目录必须是新目录。检查包括真实工具选择/返回、思考与文本、非流式/流式，以及空闲、负载、排空三个阶段的双metrics。缺失文件或接口错误必须保留失败证据，不能据此否定已经独立核验的速度、稳定性或Claude任务结果。

干净分支离线构建、安装与实际补验已完成，完整报告分别列出核心API、补充语义/schema及Claude五类结果。

统一API adapter在同一部署先执行核心11项API与真实Claude五类任务，然后补充采集并分别独立审计语义和schema。首次HTTP路由请求会惰性产生Prometheus标签，先完成核心请求，再开始空闲/负载/排空三个阶段的双metrics比较。干净包复验还包含代表case。不能通过删除原始差异或放宽schema条件取得通过。
