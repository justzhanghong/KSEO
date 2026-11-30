# DSEO 交付身份说明

DSEO（Day-zero Serving Enablement Orchestrator）提供单机上线、API验收、性能与稳定性测量、独立原始记录审计及恢复入口。真实环境通过外部任务合同接入；凭据、平台地址、GPU身份和原始运维日志不随代码提交。

当前Day0以第0章上线结论为先，不要求公开基准或新部署复现。参考项与业务能力冲突时丢弃冲突项并冻结实际候选，图文不能被`language-model-only`禁用。控制器不要求Day0提供`reproduce` adapter，也不会自动执行该阶段；Best原有合同不受此修改影响。

本目录保留正式Day0轮的历史身份。`day0-source-identity.json`保存当时合同声明的源码身份及逐文件SHA256；历史声明值与文件清单文件本身的SHA是两个不同字段，不将未知摘要算法假定为已重算通过。README中的组织环境示例在交付时替换为占位符，执行代码未因此改变。

`examples/adapters/serving_gateway_8th.py`是实际8th网关适配源码的等字节副本。网关可选依赖为httpx与PyYAML；KSEO核心仍只依赖Python标准库。部署合同通过argv和外部配置接入该可选服务，平台部署位置可自行选择。

CPU合同测试与README示例仅证明控制流程，不能充当GPU性能或完整上线验收。正式报告必须分别记录合法矩阵覆盖、1200互异稳定样本、API原始响应、独立raw审计及资源清理证据。精度尚未评测时明确标记`not_evaluated`。

## 历史Qwen补充API验收（不作为新Day0复现门槛）

以下描述保留历史Qwen已执行的补充API路径；新Day0直接在当前交付服务补齐API与真实客户端验收，不要求为该脚本重新部署或跑代表性能复现。原有11项检查没有直接覆盖实际模型的命名工具往返和负载中两条metrics别名，不能单凭11个flag宣布这些要求通过。`examples/adapters/serving_validate_final_api.py`等待正式轮完成后取得同一资源锁，按父合同的冻结源码／平台配置创建新部署，重新验收原有API和一个合法case，再执行真实tool_use／tool_result、reasoning／content、双metrics在空闲／负载／排空三阶段的检查；语义和HTTP标签／类型／单位分别从raw独立审计。完成后清理自有部署，父运行证据不变。

```bash
cp examples/serving_api_supplement_requirements.json \
  "$TASK_ROOT/contracts/api-supplementary-requirements.json"
python3 examples/adapters/serving_validate_final_api.py \
  --task-root "$TASK_ROOT" --parent-run "$TASK_ROOT/runs/day0" \
  --platform "$TASK_ROOT/contracts/day0/platform.json" \
  --requirements "$TASK_ROOT/contracts/api-supplementary-requirements.json" \
  --name day0-final-api
```

`--platform`必须是父合同中的冻结资产。BSEO使用`search_selection.json`选中的平台配置和自己的父运行，不能沿用Day0的API地址。可选`--controller-receipt`绑定父CLI的PID与start_ticks；外部调度也应确保父CLI退出后再运行。结果在独立运行的`report.json`，历史该轮的完整验收同时核对正式轮COMPLETED、独立raw审计／复现和补充API COMPLETED；新Day0不沿用复现要求。失败保留原记录，修复后新建名称，不覆盖旧运行。

补充协议的输入为既有API合同中的model、短payload文件和与正式性能输入互斥的load_probe_prefix_ids。工具schema、生成负载和实际请求均进入原始证据；完整模型精度仍未评测。三个采集／审计脚本只用Python标准库，可单独用于重算已有raw。


## Messages兼容性修复

对于实际生成完整工具调用但后端以自然stop结束的响应，兼容层依据真实tool block返回`tool_use`；达到输出上限仍返回`max_tokens`。补充思考测试提供4096 token预算，独立检查实际thinking与正文，不能将截断思考当作通过。接口或打包修正后保留用户认可的有效速度，按新服务实际身份补验API、必要代表case和稳定性；历史失败保留，结果以最终报告为准。


本模型已完成技术验收、干净安装包复验和逐页报告检查，报告与分版本范围见[上线报告](reports/day0/report.html)。实际Claude客户端五类全部通过。新增API要求不作废已有速度，不跨版本混合均值。
