# 补充API验收工具

Day0与Best均提供独立HTTP采集、语义审计和schema审计工具。三者只通过实际接口和保存的原始响应验证服务，不修改网关、Attention或MoE。

```bash
python3 examples/adapters/serving_capture_api_supplement.py --config <supplement_contract.json> --out <new_capture_directory>
python3 examples/adapters/serving_audit_api_supplement.py --config <supplement_contract.json> --out <new_capture_directory> --report <semantic_report.json>
python3 examples/adapters/serving_audit_api_schema.py --config <supplement_contract.json> --out <new_capture_directory> --report <schema_report.json>
```

合同包含base_url、model、short_payload_file、load_probe_prefix_ids和identity。采集目录必须是新目录。检查包括真实工具选择/返回、思考与文本、非流式/流式，以及空闲、负载、排空三个阶段的双metrics。缺失文件或接口错误必须保留失败证据，不能据此否定已经独立核验的速度、稳定性或Claude任务结果。

当前补齐工具的打包缺项，等待干净分支构建与实际补验；尚未通过最终发布验收。
