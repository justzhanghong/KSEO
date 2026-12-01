# DSEO 交付身份说明

DSEO（Day-zero Serving Enablement Orchestrator）提供单机上线、API验收、性能与稳定性测量、独立原始记录审计及恢复入口。真实环境通过外部任务合同接入；凭据、平台地址、GPU身份和原始运维日志不随代码提交。

当前Day0以第0章上线结论为先，不要求公开基准或新部署复现。参考项与业务能力冲突时丢弃冲突项并冻结实际候选，图文不能被`language-model-only`禁用。控制器不要求Day0提供`reproduce` adapter，也不会自动执行该阶段；Best原有合同不受此修改影响。

本目录保留正式Day0轮的历史身份。`day0-source-identity.json`保存当时合同声明的源码身份及逐文件SHA256；历史声明值与文件清单文件本身的SHA是两个不同字段，不将未知摘要算法假定为已重算通过。README中的组织环境示例在交付时替换为占位符，执行代码未因此改变。

`examples/adapters/serving_gateway_8th.py`是实际8th网关适配源码的等字节副本。网关可选依赖为httpx与PyYAML；KSEO核心仍只依赖Python标准库。部署合同通过argv和外部配置接入该可选服务，平台部署位置可自行选择。

CPU合同测试与README示例仅证明控制流程，不能充当GPU性能或完整上线验收。正式报告必须分别记录合法矩阵覆盖、1200互异稳定样本、API原始响应、独立raw审计及资源清理证据。精度尚未评测时明确标记`not_evaluated`。
