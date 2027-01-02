# KSEO-RSI v2.2

本版从 [workflow-v2 的冻结提交](https://github.com/justzhanghong/KSEO/commit/1fc4541c9208d4826165e12feba46da7ad67fc02) 建立。选案器根据参数相对父服务的变化方向和幅度，判断哪些历史结果可用于调整预期收益和耗时。每次执行从空历史开始。参见[候选设计与复现说明](docs/rsi-v2.2/candidate.md)和[公共任务书](docs/rsi-v2.md)。

[选案器](tools/rsi_v2_policy.py)与[签收和回放程序](tools/rsi_v2_traces.py)记录规则更新前、更新后和固定初始规则各自的选择。[核查程序](tools/rsi_v2_audit.py)区分实际改选与停止派发。下方的 CPU 示例用于验证共同工程的原有命令和接口。正式优化需要独立评测器和新的空实验目录。

## 共同工程与 Workflow 入口

这是从 [main 的 cbe26f3](https://github.com/justzhanghong/KSEO/commit/cbe26f31d184e5803ebb3e2e1828f5a850b10768) 建立的推理优化基线。每轮用 **AgentX 测速度**，用 **GSM8K 验收精度**。保留 KSEO 的配置搜索、诊断、调度提案、可回退集成、独立回执校验和证据复算。分支的专用入口为 `kseo workflow-v1`。

| 验收 | 数据与范围 | 选优规则 |
| --- | --- | --- |
| 速度 | 固定活跃客户端并发，四卡单入口，900 秒 | 独立端复算完整窗口的 TPGS，跨窗排空单列 |
| 精度 | 1,319 题均取首答，关闭思考。每题限 32,768 个输出词元，到上限未答计错 | 首个拓扑的 vLLM 全量实测准确率上下 2 个百分点，完整性与语义另验 |

Workflow v1 从首次开钟连续计时 43,200 秒，候选计时包含清理。按原生流程生成提案和排序。初态、恢复和最终复验使用独立端已登记的速度证据。

## 快速验证

Linux、Python 3.10+、Git。运行时使用 Python 标准库。在仓库根目录执行，建议使用独立的虚拟环境。

```bash
python3 -m pip install -e .
kseo workflow-v1 --demo --out ./runs/v1-input/task.json
kseo validate ./runs/v1-input/task.json
kseo run ./runs/v1-input/task.json --run-dir ./runs/v1
kseo status ./runs/v1
kseo validate ./runs/v1-input/task.json --trial-dir ./runs/v1/trials/t0002
```

示例在 CPU 上用模拟时间和构造的回答验证全流程，约数秒完成。查看 `runs/v1/report.md`、候选的 `trial.json` 和 `steps` 目录，可追溯基线、候选与复验。示例中的分数只用于检查流程是否正常。

## 实测

准备带部署、幂等清理与公共评测命令的 measured 合同。将公共冻结点摘要传给 --agentx。字段和复验协议见 [实测与验收](docs/workflow-v1.md)。

```bash
kseo workflow-v1 --base ./deployment/base.json --agentx ./private/frozen.json \
  --thinking no_think --context-limit 131072 \
  --out ./deployment/workflow.json
kseo validate ./deployment/workflow.json
```

确认评测入口、硬件及预算后，用 `kseo run ./deployment/workflow.json --run-dir ./runs/measured-v1` 启动。实际 GPU 时间由部署、服务吞吐、生成长度和失败决定。CPU 示例只模拟 900 秒窗口。

## 开发验证

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
kseo demo --run-dir ./runs/demo-grid
kseo demo --agent --run-dir ./runs/demo-agent
kseo demo --pipeline --run-dir ./runs/demo-pipeline
```

最后三条命令演示继承的通用搜索、外部提案和分层流水线。按顺序运行，每条使用独立的新目录。历史完整流程可参考 [main 的使用说明](https://github.com/justzhanghong/KSEO/blob/cbe26f31d184e5803ebb3e2e1828f5a850b10768/README.md)。
