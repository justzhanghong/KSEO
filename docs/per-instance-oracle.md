# 多实例局部正确性检查

`examples/adapters/serving_pair_oracle.py`供Best搜索的局部oracle使用。多实例独立缓存时，经网关发送的cold/warm可能落到不同实例，因此一次warm未命中不能作为同实例缓存状态复用的有效对照。本adapter在冻结合同中指定每个原始样本对的实际模型服务实例，cold/warm固定到该目标；原网关的策略、代码和正式API／速度路径保持原样。

## 保留的验证范围

原校准dataset、control、分布容差、首token功能检查、输入／输出usage、长warm真实缓存复用和独立HTTP复算全部沿用。每个原样本只执行一对cold/warm，不把同一份共享池输入在另一个实例重复当作cold。样本分配必须覆盖全部原始ID和全部登记实例，每种输入长度在各实例的样本数相差不超过1且至少各有一项。

例如原校准有1K、64K、128K各10项，双实例各分配每个长度5项，共15个样本对／30个响应；两实例合计仍为原30个样本对／60个响应。原始payload和ID不改变，独立Validator仍对原完整dataset与control重算，不降低原门禁。局部检查完成后，正常workflow重新部署同配置，再通过原样网关进行候选API及性能计时，局部检查的缓存状态不带入正式计时。

这只是局部上下文／状态复用和next-token分布检查，不是完整模型精度、跨实例共享收益、网关路由性能或最终部署验收。

## 外部合同接入

执行Agent从当前候选冻结平台的`frontend.gateway_config.backends.backends`读取实际实例ID，依据原oracle dataset生成完整、均衡且确定的分配，填写任务根内JSON：

```json
{
  "policy": "frozen_sample_pair_assignment_v1",
  "platform_config": "<task_root>/contracts/profile/platform.json",
  "platform_sha256": "<实际平台文件SHA256>",
  "oracle_contract": "<task_root>/contracts/original-oracle.json",
  "oracle_contract_sha256": "<原校准合同SHA256>",
  "assignments": {
    "<原样本ID-0>": "<实际实例ID-0>",
    "<原样本ID-1>": "<实际实例ID-1>"
  }
}
```

上例只显示结构，实际`assignments`必须包含原dataset的全部样本，不能直接使用占位符。把adapter、分配配置、原oracle合同、dataset、control、搜索合同和平台文件及其实际SHA256加入任务`assets`，候选的`oracle_contract`继续指向原校准合同。adapter和独立Validator应使用已冻结执行源码，禁止候选改动门禁。

候选`oracle.command`使用以下argv，其他cwd／env沿用本任务冻结执行环境；`{endpoint}`由workflow注入当前统一服务入口，用于核对本次部署，实际局部请求只发给该平台登记的模型服务实例：

```text
python3 <frozen_adapter_path>/serving_pair_oracle.py --config <pair_config_path> --endpoint {endpoint}
```

运行要求`KSEO_TASK_ROOT`、`KSEO_RUN_DIR`、`KSEO_RESULT_PATH`、`KSEO_IDENTITY_PATH`由当前workflow提供。adapter只接受`measured`、`best`、`formal`、`serving_v1`，并核对run／合同／trial／部署、镜像、GPU、有效配置、候选平台和全部输入摘要；不从缺失字段猜测目标。

## 原始证据与失败

每个样本在`oracle/pairs/<序号>/`保存不改payload的派生输入、显式采集目标和原oracle产生的响应／metadata；聚合`result.json`使用原60响应结构及原ID，增加分配配置、部署凭据和每对目标摘要。独立`pair_independent.json`同时报告原HTTP／logprob／缓存复算及分配覆盖结果。

单个请求失败时停止本轮，保留已写原始材料；不自动换实例、不重试、不覆盖旧运行。缓存、数值或功能门禁失败仍然失败，不用target记录或HTTP 200代替正确性。原搜索器继续独立读取聚合中的全部HTTP材料。

可在原部署清理后只读复核：保持该轮上述环境变量，调用相同命令并加`--audit-only`；它核对初始部署凭据和trial中的原validation deployment，不发送模型请求。派生审计输出与模型采集分别保存。完整报告仍按实际源码、负载、协议、资源和部署分别记账。
