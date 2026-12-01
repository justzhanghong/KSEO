# Kimi-K3.1-Pro：B300 六点复现参考

这是 Day0 的可选参数参考，**不要求执行六点复现，也不是上线前置或完成门槛**；**目前只准备脚本和配置，六个点均未执行**。后续 B300 到位后，根据用户届时要求部署；不自动申请机器、下载权重/镜像、启动服务或压测。DSEO 流程继续适用于任意模型。

取自 [InferenceX 图表](https://inferencex.semianalysis.com/infx/inference?g_model=Kimi-K3.1-Pro)中 Agentic Traces、B300、best 曲线；2026-11-30 的[图表接口](https://inferencex.semianalysis.com/api/v1/views/inference?model=Kimi-K3.1-Pro&scenario=agentic-traces&gpus=b300&metric=tpPerGpu&allPoints=true&best=true)恰有下列六点，均为 Dynamo + vLLM。不是从全部 B300 原始点任意挑六种组合。

| 入口脚本 | 原始点 ID | P/D 配比 | 八卡 B300 台数 | 总 GPU | 原始并发 | 当前5台可用资源 |
| --- | --- | --- | --- | --- | --- | --- |
| [01_1p1d_c1.sh](01_1p1d_c1.sh) | [448203](https://inferencex.semianalysis.com/api/v1/reproduce?id=448203) | 1P1D | 2 | 16 | 1 | 可容纳 |
| [02_1p2d_c64.sh](02_1p2d_c64.sh) | [448204](https://inferencex.semianalysis.com/api/v1/reproduce?id=448204) | 1P2D | 3 | 24 | 64 | 可容纳 |
| [03_1p3d_c20.sh](03_1p3d_c20.sh) | [448205](https://inferencex.semianalysis.com/api/v1/reproduce?id=448205) | 1P3D | 4 | 32 | 20 | 可容纳 |
| [04_1p3d_c48.sh](04_1p3d_c48.sh) | [448206](https://inferencex.semianalysis.com/api/v1/reproduce?id=448206) | 1P3D | 4 | 32 | 48 | 可容纳 |
| [05_2p3d_c264.sh](05_2p3d_c264.sh) | [448207](https://inferencex.semianalysis.com/api/v1/reproduce?id=448207) | 2P3D | 5 | 40 | 264 | 可容纳 |
| [06_4p5d_c660.sh](06_4p5d_c660.sh) | [448208](https://inferencex.semianalysis.com/api/v1/reproduce?id=448208) | 4P5D | 9 | 72 | 660 | 不足，仍保留完整参考 |

448205/448206 共用配比和部署 fingerprint，但原始并发分别20/48，保留两个入口。六点不是推荐先后顺序，也不是实测资源最优结论。超出当前资源的参考点不可压缩到5台后仍标为原点。

已收到单台目标机的[硬件规格与核验项](../single-node-kv/hardware/b300-hardware.md)：2×Intel 6767P、4TB内存、8 GPU、4×7.68T NVMe、8×800Gbps CX8。它是用户报告，尚未实测；原始六点的EFA、host DRAM和网络参数保持来源身份，实际CX8/RDMA映射及容量在机器到位后重新冻结。

总预算为5台，当前可用恢复为5台，准备入口默认`--available-nodes 5`。实际生产伸缩按[五台昼夜联动策略](../single-node-kv/elastic/README.md)执行；历史六个参考点的原始台数、并发和测量条件保持原身份，不自动视为昼夜服务副本配置。

## 现在可以执行：离线检查和准备

Python 3.10+ 标准库即可，无需安装 KSEO、PyYAML、Dynamo 或 AgentX。以下命令只读本地来源或写入任务目录，不联网、不发推理请求。

```bash
# 默认和 inspect 等价：只显示来源、配比、版本与资源
bash examples/kimi-k31-b300/02_1p2d_c64.sh

# TASK_ROOT 使用本任务固定绝对目录；每次生成 日期_秒级时间_UUID 隔离包
bash examples/kimi-k31-b300/02_1p2d_c64.sh prepare \
  --task-root "$TASK_ROOT" --available-nodes 5

# 可选：离线备齐六点；超过5台的点标注资源不足，不会执行
for script in examples/kimi-k31-b300/0*.sh; do
  bash "$script" prepare --task-root "$TASK_ROOT" --available-nodes 5
done

# 真实解码候选：去除合成接受率，产生新的候选身份
bash examples/kimi-k31-b300/02_1p2d_c64.sh prepare \
  --task-root "$TASK_ROOT" --profile real-decoding-candidate
```

每个包位于 `$TASK_ROOT/inferencex-b300/<点ID>/<日期_时间_UUID>/`，包含 `manifest.json`、`selected.recipe.yaml`、`runtime.example.json` 和 `run-benchmark.sh`。JSON 格式的 recipe 可由 YAML 1.2 解析；原始 YAML 文本另见 `reference/<ID>/source.recipe.yaml`，摘要在 [catalog.json](catalog.json)。所有生成物均不应提交到公共分支。

## 两种参数身份

- `published-synthetic`：保留公开原始 recipe。448203使用DSpark **7 speculative tokens / synthetic_acceptance_length=4.16**；448204–448208使用 **4 speculative tokens / 3.46**，逐角色值另见catalog。这是合成接受率的性能参考，不是实际解码正确性、精度或生产服务能力证明。
- `real-decoding-candidate`：只移除各 P/D role 的 `rejection_sample_method=synthetic` 与 `synthetic_acceptance_length`，保留 draft、并行及官方 connector，记录改动和新配置摘要。其兼容性、真实接受率及答案均待实机验证，结果不能直接对照为公开原点的精确复现。

源 recipe 使用 `language-model-only`，不覆盖图文；它只保留在原始参考和独立参考测试包，不得作为Day0上线配置。部署不修改官方 Attention/MoE 核心算子。另行启用视觉、协议转换或变更网络/并行参数必须冻结为新候选，并回到通用 Day0 验收。

## 已冻结的公开条件

- 原始运行日期2026-11-17；[生产者 run](https://github.com/SemiAnalysisAI/InferenceX/actions/runs/44024134778/attempts/1)、源码 revision 与各原点响应/recipe SHA256 见 catalog。原始响应含机器地址，仅在任务私有材料中保留，公共仓库只收录配置及来源。
- 八卡 B300 SXM/NVSwitch 节点，每个 P 或 D 使用整台8卡。P：TP8/EP8/DCP8；D：TP8/EP1/DCP8。PP1/PCP1，KV fp8、indexer mxfp4、Mamba cache float32。详细 flags 以逐点源 recipe 为准。
- 镜像固定 `vllm/vllm-openai:kimi-k31-mc-dbbc9e3@sha256:0507dd0ba274bdb5bb8223f3248c0772db2a9517cfd1c06f132ec2989713635e`；vLLM `0.1.dev25356+gdbbc9e310`。
- Dynamo `229be5cff1156859b0e3e43b598ee800b2f81ccc`，源 recipe 的 `dynamo.install=true` 会走官方源码安装；镜像本身不等于已安装这版 Dynamo。
- DSpark `Inferact/Kimi-K3.1-Pro-DSpark` revision `e4e6e6261e9f8b6d5f249f9627eb6b109d762d5f`。
- NIXL 的 LIBFABRIC P/D 通信 + Mooncake Store KV 共享；源配置含 EFA 专用参数、NIC 名称及190GB全局segment。实际服务器的互联、内存、网卡及存储尚未到位，不能假设原配置可直接用于 IB/RoCE。
- 原始主模型 revision 和 AgentX wheel 版本未从原点证明完整冻结，在 catalog 中保留 `null`。后续必须采集实际模型 revision、文件清单、AgentX版本/可执行文件摘要；不能假称原始身份已完整验证。

## 仅在另行要求公开参考测试时执行（本次不执行）

1. 按用户新要求选点，核对实际台数、GPU、互联和内存。先冻结模型文件、draft 和网络身份；保留原配置及所有改动。当前5台时，第6点因资源不足仅作参考。Day0上线直接使用满足业务能力的服务候选与通用验收，不先执行此处流程。
2. 使用[固定版本 InferenceX 生产者](https://github.com/SemiAnalysisAI/InferenceX/tree/e8a5d3ad815e96c34ee21355617687b0cde00a5b/inferencex-e2e)及其 srt-slurm 子模块 `2d9079c678e059c41d9186bbb7b14a16c414b8bc`。原生路径是 Slurm + Pyxis/enroot；Dynamo源码安装、etcd/NATS、Mooncake master、worker、configs挂载、telemetry均由官方 recipe 生命周期负责。原生产者还应用自身 `runners/srt-slurm/patches/`，复制 recipes/configs 并执行 `make setup`，不可只复制一条 worker 命令。
3. 按[官方安装说明](https://github.com/NVIDIA/srt-slurm/blob/2d9079c678e059c41d9186bbb7b14a16c414b8bc/docs/installation.md)填写外部 `srtslurm.yaml`：account、partition、8卡、模型路径、镜像和输出目录。全部安装/cache/输出在任务目录下，固定实例日期_秒_UUID目录。使用 `srtctl dry-run -f <recipe>`核对渲染，尤其确认配置未因未知字段被忽略。**本次没有执行这些命令。**
4. 若走原生生产者完整复现，`srtctl apply -f <recipe>`会提交任务并运行 recipe 自带 benchmark/post_eval；这是部署及压测动作，只在后续用户要求下执行。若使用本站六个独立 AgentX 入口，则对已按同一配置部署的服务测试，避免再执行一次 recipe 自带 benchmark。AIHub/Docker 环境须届时按机器落实官方等价启动，不能把 Slurm recipe 当作已完成的 AIHub adapter。
5. 本例原生Dynamo frontend可以管理多个P/D worker节点；六点独立参考入口继续绑定19181。**按用户最新要求，Kimi新部署的客户端直接访问原生Dynamo Frontend 19180，不接自研Gateway**；[单机部署脚本](../single-node-kv/README.md)提供相应配置。端口/路径与本地tokenizer映射显式记账；网络、算子等变化须另记候选，不能冒充完全一致的公开复现。
6. 每点从新的服务部署开始，清空所有 worker/共享 KV 层，保留冷启动证明；不能沿用上一点缓存。再按 runtime 模板冻结真实身份和原始文件 SHA256。当前参考 runner 要求 effective recipe 与准备包一致；硬件绑定需要改 recipe 时，届时先更新并冻结新候选入口，不跳过该检查。
7. 按下面的独立测试入口实际发送 AgentX 请求。测试后从原始结果独立核算、逐case更新报告。进程退出0仅表示驱动结束，不自动判复现吻合、性能通过或生产上线通过。
8. Kimi候选服务经原生Dynamo Frontend交付，直接完成通用Day0的完整业务、API、Claude和稳定性验收，不接自研Gateway；不能用本例参考点替代。

未来独立测试的形式如下；`runtime.json` 由模板按实际部署填写，空模板会被拒绝。此处没有提供机器地址或凭据。

```bash
# 此命令会真实压测；仅在机器到位并按后续要求部署后执行
bash "$PREPARED_RUN/run-benchmark.sh" --runtime "$TASK_ROOT/contracts/runtime.json"
```

原点使用公开 AgentX 数据集 `semianalysis_cc_traces_weka_062126`，每点固定3600秒、保持原并发。独立入口保留原始 AgentX argv 的模型/负载/并发/时长/metrics条件，本地冻结 tokenizer 与端口/输出路径作显式绑定；保留原 recipe benchmark env，将 cache/临时路径改到隔离任务目录。首次执行会按 AgentX 的公开 preset 拉取数据，需届时联网；[官方 standalone 文档](https://github.com/SemiAnalysisAI/InferenceX/blob/e8a5d3ad815e96c34ee21355617687b0cde00a5b/inferencex-e2e/docs/agentx-standalone.md)说明每lane十条warmup、seed42以及每点新部署协议。warmup与正式阶段分别记账。原生生产者与独立驱动是两种执行路径，结果须注明，不能把换驱动称为字节级复现。

未来独立 AgentX 环境使用官方文档的 `agentx-harness==1.0.14`、Python 3.11–3.13，并冻结实际依赖清单；这个建议不补写为原点已证明的wheel版本。Runner显式固定seed42和`/v1/chat/completions`，清除调用者遗留的`AIPERF_*`/`AGENTX_*`覆盖值，再应用源recipe的显式测试env，避免其他实验改变warmup或负载。每点冷启动后，公开preset自身warmup及点内自然KV复用如实保留；这不是Best“全程禁止热缓存测试”协议的替代。

Runner 记录 argv、env的显式设置、模型/镜像/源码/负载身份、AgentX摘要、stdout/stderr、退出状态与输出目录。首次调用锁定准备包和部署ID，不覆盖或自动重跑；失败保留原件。它不安装依赖、不改/停服务、不清理其他资源，也不把自填runtime声明当作独立GPU审计。

## 与正式 Day0 / Best 的关系

| 测试 | 入口/范围 | 参数和验收 |
| --- | --- | --- |
| 本例六个公开参考点 | 逻辑 Instance：内部 Dynamo + P/D worker + KV Store | 原并发、3600秒、AgentX公开多轮preset；不是固定shape、不是3×并发有限单轮 |
| Day0业务交付 | 实际整体入口19180；Kimi为原生Dynamo Frontend，管理全部worker | 100000/768，0%/80%/95%，总C261/351、每档783/1053样本；C261≥900秒、C351三小时等仍按冻结合同 |
| Day0 API/真实客户端 | 实际交付入口，Kimi 直连原生 Dynamo Frontend 并核对全体 worker | 原生 `/metrics`、`/v1/messages`，真实缓存／TTFT／ITL，Claude 文本／图文／工具／缓存／流式。只提供 `/metrics` 的原生入口按该路径验收。 |
| Best最终曲线 | 最终稳定的交付拓扑 | 每点1200秒、全层冷启动、粗到细最小步长4、每并发一轮；P90 TTFT≤10s、P90 TPOT≤50ms；横轴1/Q90(E2E/实际输出) |

InferenceX图表默认轴和本例原始1小时preset均不改写成用户的20分钟冷缓存TPGS–Interactivity曲线。模型最大上下文及图文能力按官方身份与实际测试重新冻结；本例不沿用Qwen的256K结论。

所有真实结果仍按[通用逐case报告要求](../../docs/continuous-reports.md)写入任务报告，速度表列保持交付模板。准备状态、CPU验证、外部参考数值与新实测分别记录，未测结果留空。

## 使用示例 Prompt

```text
请使用 DSEO 的 examples/kimi-k31-b300 六点参考，根据我给出的实际 B300
机器资源和网络部署 Kimi-K3.1-Pro。先核对公开原点ID、台数与版本，说明
synthetic 接受率的限制，并按我的选择冻结公开参考或真实解码候选。
只有收到本次部署要求后才执行部署；Kimi使用原生Dynamo Frontend，
不接自研Gateway，不修改官方Attention/MoE。无需执行原始六点或新部署复现，直接完成正式交付入口的业务验收；
冲突的参考参数（如language-model-only）丢弃，记录原因并冻结实际配置。
日志/缓存/中间结果全部写入我指定的 TASK_ROOT，逐实例日期_秒_UUID隔离。
先完成上线结论依赖测试，100000/768 的0%/80%/95%缓存速度不得遗漏。
每完成一个case更新报告，每次Workflow更新同步GitLab和GitHub day0_deploy。
```
