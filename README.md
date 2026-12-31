# KSEO Workflow v1

这是从 [main 的 cbe26f3](https://github.com/justzhanghong/KSEO/commit/cbe26f31d184e5803ebb3e2e1828f5a850b10768) 建立的推理优化基线。每轮用 **AgentX 测速度**，用 **GSM8K 验收精度**。保留 KSEO 的配置搜索、诊断、调度提案、可回退集成、独立重跑和原始结果审计。分支的专用入口为 `kseo workflow-v1`。

| 验收 | 数据与范围 | 选优规则 |
| --- | --- | --- |
| 速度 | 四张卡组成一组，AgentX 从集群统一入口回放 15 分钟 | 从逐请求结果计算每卡吞吐 TPGS，列出完成量、失败、首词和总时延 |
| 精度 | 本地冻结的 GSM8K main test 全部 1,319 题，每题单次生成 | 从原始回答重判，传输完整且准确率达到任务指定下限 |

每个候选限时一小时，包含部署、验收、清理和计量。优化器按通过两项门槛的候选排序。最后重新部署最佳候选，独立重跑两项。局部试验由优化器自行组织。历史通用合同、模型经验和其他评测器仍可在原入口使用，Workflow v1 生成的任务中只有表中的两项业务验收。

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

准备带有部署与清理命令的现有 measured 任务和已核准的私有 AgentX 回放清单。生成器保留部署、优化器、搜索空间和资源锁。用户显式指定 GSM8K 最低准确率、思考开关与服务上下文长度。参数示例和回放文件规范见 [实测与验收](docs/workflow-v1.md)。

```bash
kseo workflow-v1 --base ./deployment/base.json --agentx ./private/agentx-15m.json \
  --min-accuracy 0.80 --thinking no_think --context-limit 131072 \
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
