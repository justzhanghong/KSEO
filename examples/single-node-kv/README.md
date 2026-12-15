# 负载感知Dynamo → vLLM → Mooncake跨实例共享KV

提供 **原生vLLM** 和 **原生Dynamo＋vLLM** 两套配置。当前仅准备并做CPU检查，未拉取/构建镜像、下载模型或启动GPU服务。后续机器到位后按用户要求执行。

**Day0默认路径：负载与GPU缓存感知Dynamo → vLLM → Mooncake跨实例共享KV。** Kimi-K3.1使用原生Dynamo Frontend，不接自研Gateway。客户端直接访问19180入口，Dynamo用原生`kv`模式综合负载和GPU前缀缓存选择worker；vLLM负责推理及KV读写，独立Mooncake Store provider持有共享CPU KV。Frontend、workers、Master、provider及etcd/NATS均为原生组件，本工具只编排生命周期、参数和证据，不实现HTTP网关或修改Attention/MoE。

```text
客户端 → 原生Dynamo Frontend :19180 ─┬→ vLLM worker A ─┐
          kv模式：负载＋GPU缓存     └→ vLLM worker B ─┴↔ Mooncake CPU共享KV池
                                     系统/metrics :19181   独立provider持有内存
```

![Kimi-K3.1多实例目标架构：Dynamo负载与GPU缓存感知、任务分发、Mooncake跨实例KV共享](../../assets/kimi-k31-dynamo-mooncake.png)

[SVG矢量原图](../../assets/kimi-k31-dynamo-mooncake.svg)

图中是多个Kimi逻辑实例的目标拓扑，每实例独占一组8卡B300，实际实例数按资源合同冻结。当前脚本范围为单机：单机8卡Kimi A/B串行切换，小模型可双实例并行；图不表示已经完成多机部署。

| 配置 | 用途 | 接收模型请求的入口 |
| --- | --- | --- |
| `kimi-b300-4tb-dynamo-vllm.json` | 已收到4TB规格的B300候选：同一C64引擎，整池2TiB、host预留768GiB，A/B串行 | 原生Dynamo Frontend 19180 |
| `kimi-b300-4tb-vllm.json` | 相同4TB资源候选的原生vLLM对照 | 当前活动实例原生vLLM 19181 |
| `kimi-b300-dynamo-vllm.json` | 通用流程模板（64GiB池）：单机InferenceX C64的TP8/DCP8/EP8、原生DSpark；A/B复用同一组8卡，串行切换 | 原生Dynamo Frontend 19180 |
| `kimi-b300-vllm.json` | 同一CPU池及DSpark方案的原生vLLM对照 | 当前活动实例原生vLLM 19181 |
| `two-instance-dynamo-vllm.json` | 小模型双TP1 worker、独占不同GPU，可同时运行 | 同一个原生Dynamo Frontend 19180 |
| `two-instance-vllm.json` | 小模型双TP1原生服务，可同时运行 | 不同bind IP各自19181 |

Kimi的TP8副本占用一组8卡，不会把它自动改成两份TP4。单机8卡通过 **A停止、CPU池保留、B用同一组GPU重新启动** 验证跨进程/实例复用；不把串行切换称为双副本并发。并行示例使用Qwen2.5-0.5B等小模型，正式模型能否并发由实际显存和资源合同决定。

## Day0上线优先，参考配置按验收取舍

**Day0不要求做公开基准复现或另起新部署复现。** InferenceX六点、AgentX trace和recipe参数用于选择上线候选，不是前置测试、完成条件或必须达到的速度。默认部署流程不会调用六点benchmark；只有用户另行明确要求时才独立执行。

先完成报告第0章“上线结论”所需的当前服务测试：原生Frontend整体及全部worker的API、真实Claude Code文本/图文/工具/缓存/流式，业务100000/768在总C261/351下的0%/80%/95%缓存速度、C261稳态、C351三小时、能力和边界；再按通用流程补剩余性能及1200稳定性，保留独立raw重算和逐case报告。

部署与各主要测试按[Day0阶段计时](../../docs/day0-stage-timing.md)记录到任务内：包括模型下载、下载完成→全部worker及原生Frontend真实推理成功、API／Claude、业务、图片、速度和稳定性。日志边界用统一工具保存，按分钟汇总到报告1.4节；只执行prepare／start或看到health不结束“部署成功”计时。已存在模型注明复用，未知历史下载时长留空。

按[Kimi Day0 图文与上下文合同](../../docs/day0-kimi-image-admission.md)及[约束 JSON](../day0-kimi-image-limits.json)验收单帧图片、多帧拒绝、实测请求体边界与超限 JSON 413。总 C261／351 分别验收实际张数，有限用例各 783／1053 样本，颜色准确率只作诊断。Kimi 原生运行时保留完整输入，输出上限取客户端请求值与剩余上下文的较小值。保留请求原件和最终 usage。图文准入的生效状态按实际入口实测填写。

### Kimi Coding 接入层

以 `Nginx → 模型 HTTP 准入 → 原生 Dynamo → vLLM → Mooncake` 接入。模型准入进程监听本机 `127.0.0.1:19081`，在完整请求体解析前检查 64,000,000 字节上限，并在原始图像解码前核对单帧。合法请求的 JSON 原字节、SSE 和原生 `/metrics` 透传。模型准入不持有 GPU，也不进行实例选择。配套 [Nginx 私有示例](kimi-coding-nginx.conf) 监听 `127.0.0.1:19082`，用于发布前联调。

在同一固定推理镜像内运行 [模型 HTTP 准入](kimi_model_http_admission.py)，沿用该镜像的 aiohttp 和 Pillow。将 `NATIVE_FRONTEND` 指向实际的原生 Dynamo 地址，按节点配置同时保存启动参数、镜像摘要和这份模型准入代码摘要。

```bash
python3 kimi_model_http_admission.py --port 19081 --upstream "$NATIVE_FRONTEND"
```

正式 Coding 端口为 `19080`。在发布前验证两种请求传输方式的精确字节边界、HTTP 413 JSON 与请求 ID、两种响应模式的单帧正常生成及多帧明确拒绝。随后核对指标、流式、工具调用、缓存 usage 和原生输出预算。依据当次上线结论开放 Coding 入口。

配置优先级是**上线总结/业务合同 → 当前模型与官方运行时实际能力 → 公开性能参考**。冲突的参考项丢弃或调整，保存原始来源、冲突原因、实际参数和新摘要后继续验收，不能为了对齐公开数字降低业务要求。例如：

- `language-model-only`会禁用图文，正式配置不使用；`prepare`会拒绝该开关。原始参考文件中的同名字段保留作来源记录，不进入服务命令。
- synthetic接受率不用于真实服务；原生支持时开启真实DSpark，并验收输出正确性。
- 显存占比0.97、CUDA Graph、stream interval 10等仅为候选。若影响图文、完整上下文、启动稳定性或真实流式计时，应调整/移除冲突项并重新冻结，不能反向删减验收范围。

“可重新部署的交付包”指保留实际版本、配置及证据，不要求为交付包额外跑一轮复现。对当前部署的独立审计、完整API及业务测试仍须完成；历史有效结果保留原身份。

## 生产资源策略：当前五台昼夜联动

总预算**5台**，当前可用恢复为**5台**，按北京时间每天执行：**07:00–22:00目标5台；22:00–次日07:00目标1台**。每台的vLLM与本机Mooncake CPU provider同步生命周期，退役4台同时释放GPU和CPU池，核验后交还其他用户。控制面和Master驻留夜间保留节点。当前每机2TiB候选对应名义CPU池10TiB↔2TiB；允许退役缓存失效，缺失前缀回退重算。

完整顺序、资源交还条件、时间口径及离线入口见[五台昼夜策略](elastic/README.md)。跨机联动执行器和实机验收仍待完成；下面单机A/B保留池是缓存复用诊断，不是生产退役流程。日间固定5台，夜间保留1台。

## 已收到的B300单机硬件规格

用户提供：**2×Intel 6767P、4TB内存、8×B300、4×7.68T NVMe SSD、8×800Gbps CX8**。这是已收到的单机规格，实机尚未到位验证；见[硬件记录与资源预算](hardware/b300-hardware.md)及[结构化原始记录](hardware/b300-reported.json)。内存TB/TiB口径、单卡显存、NUMA、GPU互联、磁盘可用量、CX8端口拓扑均待实机核验；用户已补充RDMA采用RoCEv2。

面向这批规格，优先从`kimi-b300-4tb-dynamo-vllm.json`准备Kimi候选；独立vLLM对照选择`kimi-b300-4tb-vllm.json`。两者保持同一C64引擎参数和完整上下文，独立CPU共享池初始**2048GiB（2TiB，整池一次分配）**、每GPU requester缓冲1GiB、host预留768GiB。按当前8卡串行策略，预检预算为`2048 + 8×1 + 768 = 2824GiB`，实际仍以本机`MemAvailable`和模型加载峰值核定；这是资源候选，不代表已经证实内存够用或配置最优。通用64GiB池模板保留作流程对照。

8×800Gbps为标称链路规格，不能直接作为Mooncake实测带宽；当前单机脚本仍为TCP隔离网络。跨机RDMA按用户确认的RoCEv2设计，NUMA绑定和共享池需按实测NIC/GPU/GID映射另行冻结，详见硬件文档。当前不自动启用NVMe KV层。

## 负载感知配置与验收范围

所有Dynamo模板均显式配置：

```json
"routing": {"mode": "kv"}
```

生成的原生Frontend启动命令为：

```bash
python3 -m dynamo.frontend --http-port 19180 --router-mode kv
```

按[官方路由定义](https://docs.nvidia.com/dynamo/dev/knowledge-base/modular-components/router/routing-concepts)，`kv`模式综合候选worker的缓存前缀重合、预估prefill/decode负载选择实例。worker启用`--kv-events-config`，ZMQ事件由官方Dynamo vLLM桥接到原生事件平面；每实例使用独立事件端口与网络空间，`PYTHONHASHSEED=0`保持哈希一致。复用冻结版本的[官方双worker KV路由示例](https://github.com/ai-dynamo/dynamo/blob/229be5cff1156859b0e3e43b598ee800b2f81ccc/examples/backends/vllm/launch/agg_router.sh)所用配置，参考原件保存在`vendor/dynamo/`。

这里的路由缓存感知范围为**worker的GPU缓存**。Mooncake在实例执行请求时查找和加载共享CPU KV，Frontend不查询Mooncake共享池；当前[官方支持矩阵](https://docs.nvidia.com/dynamo/dev/knowledge-base/modular-components/router/offloading-support-matrix)仍将vLLM共享池索引列为待完成，不将SGLang的HiCache参数套用到这里。此处文档描述核对于2026-11-30；Kimi hybrid/Mamba事件、恢复与性能仍须实机验证。

`prepare`将路由模式、负载信号、缓存感知范围、实例清单、串行/并行策略和待验状态写入`manifest.json.routing`；`status`同时返回这些信息。后续`preflight`在CPU侧检查原生Frontend路由CLI、worker的KV事件参数与官方事件桥接源码，保存完整help和源码摘要，缺失即停止。禁止静默退化到纯负载或轮询。CLI和源码支持只证明能力入口存在，不证明事件生效或实际分发通过。需做对照时，复制配置、改为`least-loaded`（活动连接数量）或`round-robin`并重新prepare；不修改现有冻结包或通过worker额外参数覆盖路由/事件。对照不发布KV事件，避免将其称为缓存感知。

| 检查 | 对象 | 真实执行后所需证据 |
| --- | --- | --- |
| 原生路由与事件能力预检 | Frontend/worker镜像 | `preflight.capability.routing`中的选项、两份完整help及事件桥接源码摘要；无模型验收信用 |
| GPU缓存事件生效 | Frontend与全部worker | 用独立nonce前缀真实请求后，Frontend原生KV事件应用计数增加；结合worker缓存/驱逐记录核对。缺事件或hybrid能力不符即记失败或证据不足，禁止称为已完成缓存感知 |
| 多worker负载与缓存分发 | Frontend与全部worker | 至少两个独立GPU worker同时注册可用；并发请求及逐worker请求/活动负载原件相互核对；验证空载且缓存不同时的前缀倾向，再核对缓存丰富实例忙时仍综合负载选择，保存实际选中worker证据 |
| 跨实例共享KV | vLLM与Mooncake | A退出后新B恢复同前缀，真实cached usage、B的Store GET字节和池连续性证据；使用下文`check_reuse.py` |
| 业务性能与API | Frontend整体及全部worker | 按Day0合同逐项验收，包括总C261/351、100000/768三档缓存、真实Claude Code和稳定性 |

负载分发不要求各worker请求数严格相等；若只运行单个TP8 worker，只能完成入口和复用检查，多worker分发仍记未测。并行小模型启动步骤见下文第5步；真实负载分发case为有限单轮时，样本数固定3×入口并发，原始响应、Frontend/全部worker的前后metrics及日志均写入任务目录。不能以容器健康或总请求成功数替代路由策略的实际证据。

## 复用的官方内容

- [官方Dynamo单机聚合示例](https://github.com/ai-dynamo/dynamo/blob/229be5cff1156859b0e3e43b598ee800b2f81ccc/examples/backends/vllm/launch/agg.sh)、公共helpers及[etcd/NATS配置](https://github.com/ai-dynamo/dynamo/blob/229be5cff1156859b0e3e43b598ee800b2f81ccc/dev/docker-compose.yml)以原字节保存在`vendor/dynamo/`；来源、SHA256和许可证见[sources.json](sources.json)、[NOTICE](NOTICE)。不安装或调用上游skill。
- 使用[官方Kimi专用Dynamo镜像](https://github.com/ai-dynamo/dynamo/releases/tag/v1.7.0-kimi-k3.1-pro-dev.1)：`nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.7.0-kimi-k3.1-pro-dev.1`，Dynamo源码`229be5cff1156859b0e3e43b598ee800b2f81ccc`。它是官方预发布快照，未做生产QA；版本选择不代表生产验收通过。
- [Dockerfile](Dockerfile)仅在官方base上安装固定`mooncake-transfer-engine==0.3.14`，用`--no-deps`保留原vLLM/Dynamo依赖栈。构建先解析base RepoDigest，部署再记录最终Image ID、实际包版本和connector源码摘要，所有容器按Image ID运行。兼容性预检不通过就停止，不自动换版本或改源码。
- 生成的`agg_worker.sh`复用官方启动逻辑，做三项受校验的launch改动：去除小模型演示约1.1GB GPU KV固定上限；将原生Frontend独立启动；将固定`--enforce-eager`移交`engine.enforce_eager`控制。原始官方文件不改。Kimi当前候选参考单机参数关闭eager、保留CUDA Graph；小模型配置未指定时仍默认eager。`MAX_MODEL_LEN`取完整原生上下文，`MAX_CONCURRENT_SEQS`取冻结参数。
- Kimi的Dynamo模板使用官方worker的`--dyn-tool-call-parser kimi_k3`、`--dyn-reasoning-parser kimi_k3`以及多模态/Frontend decoding选项；原生vLLM对照保留其自身API解析参数。解析选择由官方worker发布给原生Frontend；CPU检查不代表真实工具、图文或思考输出已经通过。
- 原生vLLM参数基于[官方B300 KV Store recipe](https://recipes.vllm.ai/moonshotai/Kimi-K3.1-Pro?hardware=b300&kv_offload=kv_store_distributed_mooncake)。本例将其`embedded`改成官方支持的`standalone-store`，由独立SDK provider承担CPU内存，避免实例退出时其贡献内存随之丢失。provider使用[官方SDK setup/put/get接口](https://github.com/kvcache-ai/Mooncake/blob/main/docs/source/getting_started/quick-start.md)，进程持续存活；Master仅管理元数据。

Kimi-K3.1-Pro 的上线配置沿用原生默认思考档位 `max`。Workflow 生成的默认档请求省略 `reasoning_effort`、`thinking_effort` 等档位覆盖字段，保留原输出与思考预算。验收时用实际交付入口的请求与运行时参数解析或模板证据核对生效档位，并在报告中记录镜像版本和证据。[Kimi 官方档位说明](https://platform.kimi.ai/docs/guide/use-reasoning-effort)

## 单实例参数的重要参考：InferenceX B300 vLLM

仅将用户指定[模型页](https://inferencex.semianalysis.com/infx/inference/kimi-k31-pro)中 **B300 (vLLM)** 的复现配置作为参数参考，不要求重跑公开测试；与`examples/kimi-k31-b300`中已有的 **B300 (Dynamo vLLM)** 多机PD六点分别保存。单实例原始配置、结构化JSON及SHA256见[独立目录](reference/inferencex-b300-vllm/README.md)，来源于2026-11-12、InferenceX commit `75b1a3c7b745ddf77f79d00fc3a4c939bbcf8774`。

| 原始点ID | 基准并发 | TP / DCP / EP | max-num-seqs | GPU占比 | DSpark tokens | CUDA Graph |
| --- | --- | --- | --- | --- | --- | --- |
| 448041 | 1 | 8 / 8 / 1 | 2 | 0.90 | 4 | FULL_DECODE_ONLY，5/10 |
| 448045 | 6 | 8 / 8 / 1 | 6 | 0.90 | 4 | FULL_DECODE_ONLY，5到30、步长5 |
| 448040 | 12 | 8 / 8 / 1 | 96 | 0.95 | 3 | mixed，原始capture列表最大4096 |
| 448042 | 24 | 8 / 8 / 1 | 96 | 0.95 | 3 | 同上 |
| 448043 | 48 | 8 / 8 / 8 | 48 | 0.97 | 4 | FULL_DECODE_ONLY，5到240、步长5 |
| 448044 | 64 | 8 / 8 / 8 | 64 | 0.97 | 4 | FULL_DECODE_ONLY，5到320、步长5 |

Kimi服务模板先采用 **448044 / C64** 的单实例引擎参数作为待实测候选，面向业务入口总C261/351，实例数量与整体调度容量仍须实测核定；C64是参考负载，`max-num-seqs=64`是实例调度上限，两者均不代表本地已经达到业务容量，也不把入口并发平均除以实例数。选择最佳配置仍需业务负载下真实测试。

当前候选暂取TP8＋DCP8（A2A、interleave=1）＋EP8、`deep_gemm_mega_moe`、FP8 MLA KV、MXFP4 indexer（`tokenspeed_mla_min_split_kv=16`）、FP32 KDA/RecoverSSM、`latency_specialized` decode、16384批token、prefill调度间隔8、stream interval 10、GPU占比0.97和完整decode图capture列表。原始性能环境变量通过受限`engine.environment`注入，仅作用于worker；图参数不会被演示脚本的eager覆盖。所有开关及来源身份进入manifest与缓存身份。stream interval 10会合并流式token，实际ITL/TPOT按交付文档口径验收，不能用客户端chunk间隔冒充逐token ITL。

| 项目 | 原始单机复现 | 本服务候选及原因 |
| --- | --- | --- |
| 镜像 | `vllm/vllm-openai:kimi-k31-mc@sha256:f81998764e8594d71b40788c5285ae112acf9230129d5d0d238b5df83da5acf6`；原始指纹`0.1.dev24218+g78e9a0c28` | 独立vLLM对照以该digest构建；Dynamo继续使用官方Kimi专用runtime，属于另一个待验版本组合，不能声称与原始benchmark等价 |
| KV offload | SimpleCPUOffloadConnector；C64每rank 374875000000 bytes，共约2.999TB，实例独占 | 原生MooncakeStoreConnector＋独立CPU provider；通用池64GiB为流程占位，4TB候选整池2048GiB；实机按RAM/加载峰值冻结，不能沿用原始容量或命中速度 |
| DSpark | preview草稿`6a2ef20a05efe88aabbf9ecaa12d020c3b0edf94`，synthetic接受长度3.19（3-token点为2.88，以原始JSON为准） | 官方K3.1草稿固定`e4e6e6261e9f8b6d5f249f9627eb6b109d762d5f`，4 tokens、真实standard rejection；接受率和输出重新测，不能沿用synthetic速度 |
| API/图文 | language-model-only、原生vLLM frontend | 保留图文模型；Dynamo用官方Frontend/worker parser、KV事件。保留vision会改变显存余量，0.97能否成立需验收，不自动缩短上下文 |
| 哈希 | PYTHONHASHSEED=42 | 所有worker统一为0，沿用官方Dynamo KV事件示例；缓存命名空间独立冻结 |
| 负载/状态 | AgentX公开trace，3600秒，历史外部测量 | 业务入口261/351、完整100000/768三档缓存及其余Day0验收；目前仅脚本候选，无本地实测信用 |

官方[单机EP AgentX preset](https://recipes.vllm.ai/moonshotai/Kimi-K3.1-Pro?hardware=b300&strategy=single_node_tep&preset=b300_agentx_ep)可交叉参考，但原始复现还含`tokenspeed_mla_min_split_kv=16`等差异，仅用于核对参考来源；实际上线以业务合同和所选官方运行时为准。官方recipe自然采样示例使用block rejection；本服务候选明确使用standard，属于记录在案的采样差异。

Dynamo专用runtime是否支持上述优化开关、DSpark＋RecoverSSM＋图与Mooncake恢复的完整组合，尚未做镜像/实机验证。机器到位后先核对原生CLI、source及镜像版本，再做正确性、长上下文和冷缓存测试；若只是参考性能开关不受支持或挤占图文/长上下文资源，记录原因后丢弃或调整冲突项，采用官方支持的配置新建冻结候选继续上线；不要求保留原点参数或达到其速度。业务必需能力缺失则如实记未通过，不改核心算子、不静默关闭原生投机或裁剪上下文/输出预算。实际镜像、参数与证据独立冻结，不能覆盖当前身份。

## 原生投机解码：Kimi默认开启

所有Kimi模板默认启用官方vLLM原生DSpark。按上文单机B300 vLLM参考C64点，默认`num_speculative_tokens=4`、`draft_sample_method=probabilistic`、草稿`attention_backend=TOKENSPEED_MLA`；标准拒绝采样显式设置为`standard`。草稿模型使用[Inferact/Kimi-K3.1-Pro-DSpark](https://huggingface.co/Inferact/Kimi-K3.1-Pro-DSpark/tree/e4e6e6261e9f8b6d5f249f9627eb6b109d762d5f)，冻结revision为`e4e6e6261e9f8b6d5f249f9627eb6b109d762d5f`。当前官方Dynamo镜像的[发布说明](https://github.com/ai-dynamo/dynamo/releases/tag/v1.7.0-kimi-k3.1-pro-dev.1)也提供原生DSpark部署示例。

`engine.speculative`为独立配置项，草稿权重通过只读`/draft-model`挂载；控制器生成原生`--speculative-config`，不使用自研算子。目标模型与草稿模型均需完整文件清单，镜像、两份权重身份、投机参数及实际版本共同进入部署和缓存身份。调整草稿或投机参数须重新prepare；修改模型目录后再次启动会重新校验，不复用旧证明。

预检检查实际镜像的原生DSpark配置和实现源码，并保存摘要。缺能力、草稿文件或身份不符时停止，禁止静默关闭投机解码。镜像CPU检查只证明入口存在；Kimi hybrid/Mamba、GPU缓存路由、Mooncake共享KV与DSpark的组合仍须实机验收。原生源码不做适配；出现组合问题时记录失败及版本，不以降级冒充当前配置通过。

正式测试记录实际draft/accepted/verification计数和接受率、正确输出、TTFT/TPOT与吞吐，验证长上下文、工具/思考输出和新实例恢复共享前缀。缺失计数记证据不足；启用参数不等于获得加速或通过正确性。推理服务使用真实标准采样，历史InferenceX的synthetic acceptance仅保留在原始参考，不进入本配置。

## 现在可运行：离线准备

Linux、Python3.10+标准库即可。下面`prepare`不会运行Docker、联网或读取模型权重，空占位信息不产生部署通过结论。

```bash
EXAMPLE=examples/single-node-kv
bash "$EXAMPLE/deploy.sh" prepare \
  --config "$EXAMPLE/kimi-b300-4tb-dynamo-vllm.json" --task-root "$TASK_ROOT"
```

输出`$TASK_ROOT/single-node-kv/日期_秒_UUID/`。内含冻结源码、模型/运行配置、JSON格式的Compose文件及独立的`pool/`、`infra/`、`instances/<name>/日期_秒_UUID/`。每次启动实例再新建日志、状态、cache和临时目录，保留上一轮原件。模型、Frontend及CPU池容器使用准备时执行用户的UID/GID，在各自挂载的`/run`中工作，避免共享盘root映射引起写入权限冲突。公共脚本不含地址/凭据；实际配置复制到任务目录后填写，不提交公共分支。

## 下载与分发模型

1. 核对部署清单和各机的 `<B300_PATH>`。按硬件文档实查磁盘可用量、GPU、内存及网络拓扑。本机任务根目录和各 B300 的任务根目录分别在外部任务配置中设定，运行日志、配置和清单写入对应目录，实例目录用日期、秒级时间和 UUID 隔离。通过外部授权文件或环境变量读取凭据。
2. 选定一台 B300 负责下载主模型和 DSpark 草稿。可用 ModelScope，Hugging Face 下载更快时可切换。分别记录实际使用的仓库、revision 和下载耗时，物化完整 snapshot 到 `<B300_PATH>/models/` 下的两个独立目录。草稿使用候选 JSON 指定的版本，镜像站的 revision 标识不同时核对权重和配置与候选版本相符。 [ModelScope 主模型](https://modelscope.cn/models/moonshotai/Kimi-K3.1-Pro) · [ModelScope 草稿](https://modelscope.cn/models/Inferact/Kimi-K3.1-Pro-DSpark) · [Hugging Face 主模型](https://huggingface.co/moonshotai/Kimi-K3.1-Pro) · [Hugging Face 草稿](https://huggingface.co/Inferact/Kimi-K3.1-Pro-DSpark)
3. 用下方 `freeze-model` 生成两套文件清单，再从下载节点同步两套权重和清单。每台目标 B300 的模型文件放入该机 `<B300_PATH>/models/`，清单放入该机任务目录。启动前用同一清单核对文件路径、字节数和 SHA256，并把该机实际路径填入部署合同。下载和跨机分发分别留下计时证据。

## 后续机器到位后的部署步骤

以下是未来实际操作入口，**本次不执行**。实际启动需要本机Docker Compose v2、NVIDIA Container Toolkit、足够GPU/CPU内存、完整本地模型及平台权限。

1. 在下载节点使用以下命令生成主模型与草稿的完整文件清单。其他节点使用同步得到的同一份清单。

   ```bash
   bash "$EXAMPLE/deploy.sh" freeze-model --model-dir "$MODEL_DIR" \
     --out "$TASK_ROOT/contracts/model-files.json"
   # Kimi默认启用DSpark，草稿模型也需完整清单
   bash "$EXAMPLE/deploy.sh" freeze-model --model-dir "$DRAFT_MODEL_DIR" \
     --out "$TASK_ROOT/contracts/draft-model-files.json"
   ```

2. 生成含Mooncake SDK的模型运行镜像；这一步会下载官方base。Dynamo候选使用官方Kimi Dynamo base；独立vLLM对照使用下文冻结的InferenceX镜像，分别构建，不能把二者版本视为相同。Dynamo模式另需提前拉取官方示例的`bitnamilegacy/etcd:3.6.1`与`nats:2.11.4`，实际Image ID也在预检冻结。

   ```bash
   bash "$EXAMPLE/deploy.sh" build-image --task-root "$TASK_ROOT"
   # 独立vLLM参考镜像另行构建；不带Dynamo frontend
   bash "$EXAMPLE/deploy.sh" build-image --task-root "$TASK_ROOT" \
     --base-image vllm/vllm-openai:kimi-k31-mc@sha256:f81998764e8594d71b40788c5285ae112acf9230129d5d0d238b5df83da5acf6 \
     --tag kseo-kimi-inferencex-mooncake:f819987-mc0314
   # 仅Dynamo模式需要；将命令输出保存到TASK_ROOT日志
   docker pull bitnamilegacy/etcd:3.6.1 > "$TASK_ROOT/etcd-pull.log" 2>&1
   docker pull nats:2.11.4 > "$TASK_ROOT/nats-pull.log" 2>&1
   ```

3. 对用户已提供的4TB B300，选择`kimi-b300-4tb-dynamo-vllm.json`（或对应独立vLLM对照）；先按[硬件文档](hardware/b300-hardware.md)采集实际容量和拓扑。复制所选JSON到`$TASK_ROOT/contracts/`，填写`model.path`、真实`revision`和`manifest`。Kimi另填`engine.speculative.draft_model.path`和`manifest`，保留冻结的草稿revision；小模型双实例示例未配置DSpark。按实际RAM调整池大小及每卡缓冲。`native_context_length`必须与实际`config.json`一致，不裁剪到4096以迁就示例；Kimi示例1048576仍须实际核对。选择GPU归属和串行/并行策略，然后重新`prepare`。记录输出目录为`RUN`；预填占位的演示包不能直接启动。

4. 使用该准备包的冻结控制器执行预检，再启动独立池和实例A：

   ```bash
   bash "$RUN/assets/deploy.sh" preflight --run-dir "$RUN"
   bash "$RUN/assets/deploy.sh" start-pool --run-dir "$RUN"
   bash "$RUN/assets/deploy.sh" start-instance --run-dir "$RUN" --instance a
   bash "$RUN/assets/deploy.sh" status --run-dir "$RUN"
   ```

   预检验证模型全部文件、上下文、可用RAM、镜像、原生connector及所选路由/事件能力；不以CPU预检替代GPU验证。缺镜像时明确失败，不隐式pull。`start-pool`在Dynamo模式同时启动etcd/NATS和一个`kv`原生Frontend；`start-instance`启动官方worker及KV事件发布，自动发现无需自研Gateway。启动前核对已登记GPU占用和本机计算进程，不终止其他任务。Compose readiness只表示进程健康，状态始终保留`production_acceptance=not_tested`。

5. 串行更换实例并保留共享池：

   ```bash
   bash "$RUN/assets/deploy.sh" stop-instance --run-dir "$RUN" --instance a
   bash "$RUN/assets/deploy.sh" start-instance --run-dir "$RUN" --instance b
   ```

   原模型进程和其GPU KV已释放，独立provider不停止。并行配置允许对不相交GPU启动A/B；每个容器独立网络命名空间，19181通过不同bind IP访问。Dynamo模式19181是worker系统/原生引擎metrics端口，推理请求统一走19180；不把worker metrics当作模型推理API。

   使用`two-instance-dynamo-vllm.json`准备的并行小模型包时，在A仍运行的情况下执行以下命令即可同时启动B，然后通过19180验收原生负载分发。Kimi串行配置会拒绝这个操作：

   ```bash
   bash "$RUN/assets/deploy.sh" start-instance --run-dir "$RUN" --instance b
   bash "$RUN/assets/deploy.sh" status --run-dir "$RUN"
   ```

   两个worker使用同一模型身份、cache prefix和CPU池，GPU及日志独立。准备做下文串行复用诊断前先停止B，确保只有A运行。并行任务收尾需分别停止A和B，再停止池。

6. 最后按归属停止。停止池前强制检查全部worker已停止；不执行全局`pkill`、Docker prune或清理其他项目。

   ```bash
   bash "$RUN/assets/deploy.sh" stop-instance --run-dir "$RUN" --instance b
   bash "$RUN/assets/deploy.sh" stop-pool --run-dir "$RUN"
   ```

## CPU池、缓存身份和性能边界

本例默认TCP及项目独立Docker bridge，先验证单机功能；它不代表B300最优传输性能。RDMA需要按实际NIC/网络命名空间另行冻结，不能将原始EFA/RDMA参数直接套用。CPU provider不加载模型、不占用一组GPU；NVIDIA runtime仍为其提供SDK所需的驱动库。

池`size_gib`是**整池一次分配**。各vLLM rank使用`global_segment_size=0`的requester配置，只保留正的`client_buffer_gib_per_gpu`。CPU预算为池大小＋最大同时运行GPU数×每卡缓冲＋host预留，启动前仍应结合实际模型进程、pinned memory及NUMA观察。不要将原recipe的“100GB每GPU”当作整机100GB。本例仅做CPU KV offloading，未启用权重offload或SSD层。

每实例用`MooncakeStoreConnector/kv_both`读写，启用decode KV保存。`cache_prefix`由相同权重清单、revision、实际镜像ID及缓存/并行配置生成，不含实例名、UUID或物理GPU编号；A/B共享同一prefix和`PYTHONHASHSEED=0`。先保持TP/DCP、KV dtype、block布局和tokenizer一致；Kimi使用原生hybrid/Mamba all缓存支持，实际需同时核对KDA状态与Attention缓存恢复。错误恢复采用原生recompute，但重算成功不能算共享池命中。

## 跨实例复用验收入口

先只运行A，B必须停止。下面命令会真实发送请求，并自动停止A、重建B；原生Dynamo Frontend和CPU池保持运行。它不接自研Gateway，不依赖亲和路由，将请求只发送到当时唯一存活worker。

```bash
python3 "$RUN/assets/check_reuse.py" --run-dir "$RUN" \
  --a a --b b --expected-regex KSEO_KV_OK --max-tokens 768
```

按C1每case三样本执行：A预热三个互异且足够长的nonce前缀，等待Store写入；停止A并启动全新B；B先做三个不同nonce的阴性请求，再做三个A相同前缀请求。前缀身份首次出现于A，B本地不会有对应GPU KV。检查：

- Master/provider的容器ID、启动时间和restart count保持一致。
- 阴性`cached_tokens=0`；共享请求实际`cached_tokens>0`；B的原生`load_get`字节计数增加。缺失指标或usage记证据不足，不补0。
- 三组请求均正常结束，答案匹配冻结的expected-regex；原始请求、完整SSE、usage、实际TTFT、输出和metrics全部保留。

结果保存在`$RUN/reuse-checks/日期_秒_UUID/`；失败与中断保留原件，不自动重跑覆盖。它验证基础复用及给定答案标记，不代替完整精度。SSE时间按chunk记录，不能冒充逐token ITL；本诊断不宣称已完成100000/768速度矩阵、1200或3小时稳定性。

正式交付以 Kimi 的 **原生 Dynamo Frontend 整体**为业务验收对象，按合同执行 100000/768 的 0%／80%／95%、总 C261／351、长上下文、API、真实 Claude Code 五类任务和稳定性，逐 case 更新正式报告。指标路径验收以入口原生 `/metrics` 为准，入口原生提供 `/v1/metrics` 时也验证该路径。`/v1/messages`、缓存及计时逐项验收，分别记录入口指标与各 worker 的系统指标。

历史Qwen自研Gateway实测、原始InferenceX六点参考和本单机候选分别保留身份。原始六点测试不是Day0必做项。新模型流程仍通用，本例的Kimi参数不是其他模型的默认值。

DeepSeek-V4.1-Flash-1214 的双 TP4、2 TiB RDMA 共享池、图片准入、Thinking 与指标子路由见[独立部署和验收示例](deepseek-v41-flash-1214/README.md)。
