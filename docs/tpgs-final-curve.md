# Best最终配置：TPGS–Interactivity与饱和边界

此步骤在最佳配置选定并稳定后执行，不在每个优化候选上提前跑完整曲线。冻结所选配置、模型/权重/tokenizer/镜像/源码、实际GPU数、网关、数据集与独立evaluator身份。每个并发测**一轮、固定1200秒**，无需重复轮次；中断/失败证据保留，不自动重试。

## 数据与调度

本次使用任务书指定`deploy_v8_agentx/datasets`外部目录中的数据，具体路径由外部合同注入。冻结文件/数据集版本和SHA256、选取规则、会话/主子Agent关联、顺序、输出预算及目标tokenizer验证；原始模型usage不能直接作为Qwen token计数。超出本模型256K上下文的请求显式记为超限，不能截断后冒充原数据；若采用可支持子集，报告范围、排除数量及依据，不声称完整数据集覆盖。数据准备与manifest随workflow更新，不公开未授权正文。

按模型及实际资源预先冻结`initial_step`（最大步长），例如64，允许4、8、16、32、64、128等。先用最大步长粗扫，例如C64、128、192；找到最后达标与首个超限区间后，依次按32/16/8/4细化，**不得小于4**。若首档已超限，则向下细化；C4仍不通过时如实报告。每个并发只测一轮，细化复用已测点，不重复测；不设未经约定的总时间上限。全部已测点通过则继续粗扫，不声称找到饱和点。资源不足以探到超限时报告尚未找到。非单调点全部保留并解释，不能强制拟合为单一拐点。

每点正式POST从T0开始，到T1=T0+1200秒停止新增，之后自然排空，完整保存逐请求时序、实际usage、错误与资源监控。客户端会话槽/在途并发和后端running分开记录；模型加载、重启/清KV、编译和健康检查均在窗口外。每点开始前重启或经独立验证的等价方式，清空全部自有GPU KVCache、PD两侧、实例缓存及启用的LMCache/Mooncake池，核对新epoch、进程、原生空闲/零缓存证据。**禁止热缓存起跑、业务预热、继承上一并发缓存**；点内正常积累和自然复用照实记录，不要求整轮命中率始终0。原任务分发网关源码和配置保持冻结。

## 指标与判定

- SLO：窗口内POST的全部有效请求（包括窗口后自然完成者）**P90 TTFT≤10秒且P90 TPOT≤50毫秒**；错误、超时、取消、429、5xx分别计数，技术错误不能当作正常容量拐点。TPOT逐请求=(E2E−TTFT)/(实际输出token−1)，输出不足2个单列，不补0。
- 横轴固定为`P90 interactivity (tokens/s/user)`：每条有效请求先算`(finish_monotonic-start_monotonic)/actual_output_tokens`，以位置`(n-1)*0.9`线性插值得P90，再求倒数。包含TTFT和请求结束；不是P90 TPOT倒数，也不是逐请求速度的P90。
- 纵轴总TPGS=`sum(窗口内完成请求的实际输入token+实际输出token)/(实际GPU数*1200)`；输入已含缓存，不再次加cache_read；输出含thinking时不重复累计。迟完成请求的token不进入窗口吞吐，但延迟进入横轴/SLO。另报output tokens/s、output TPGS、实际命中率、窗口内/迟完成/错误样本数。
- 先列每点原始值、完整SLO和技术有效性，再给最后通过/首个超限并发的区间、最小4步长结果，以及已测达标点中TPGS最高的一点。区间是SLO容量边界，不把单个局部吞吐峰值称为全局最优。没有超限点就写“尚未找到饱和点”。

曲线按并发顺序连线，不按横轴重排，不平滑/外推，不把未测位置当数据。每点完成即更新Best同名报告；保留速度表原列，曲线统计另表呈现。独立从raw复算完整时序、token计数、固定窗口、SSE语义、部署/数据/缓存epoch、所有缓存层和资源窗口，再形成正式结论。

`kseo.serving_curve.point_statistics`提供数值复算，`next_concurrency`提供先粗后细调度，最小步长4且不重复并发；只有外部独立审计已确认`measurement_verified=true`的点才能驱动下一点。该数值模块默认返回`measurement_verified=false`，CPU通过不等于GPU曲线已测，不能手改字段绕过独立审计。实际最终运行仍须另冻负载adapter及独立validator，不能把旧短case改称20分钟点。

数值CLI示例（输入为冻结的逐请求JSON和同一单调时钟窗口）：

```bash
PYTHONPATH=src python3 -m kseo.serving_curve --input "$TASK_ROOT/contracts/curve-point-numeric.json" --out "$TASK_ROOT/reports/curve-point-numeric.json"
```

参考口径来自本次指定的KV缓存报告，复用统计方法，不借用其模型、16GPU、数据子集、结果或冷缓存信用。

完整源数据归档、逐请求画像、独立字节核验和恢复示例见[data/final-curve-source-frozen-v1](../data/final-curve-source-frozen-v1/README.md)。全部393条源trace保留，目标Qwen payload与拓扑／预算证明尚待生成；215条整trace的初步预算候选标签不是最终选取结论。

目标[显式Qwen ID配方与完整请求描述](../data/final-curve-target-recipe-v1/README.md)已完成全源几何、普通ID域及可逆块身份的独立CPU核验，附全部98827请求索引及精确复现示例。源长度用作合成ID长度，未称为原正文的Qwen分词结果；原输出预算不裁剪。29832条原输入加输出超过原生上下文、41条零输出仅作标记（有重叠），不是已采用的过滤政策。完整Agent／子Agent DAG、原生预算／零输出执行政策、所选配置端点资格及1200秒adapter仍须冻结；CPU数据通过不表示正式曲线可运行或已实测。
