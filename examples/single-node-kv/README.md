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
| `kimi-b300-dynamo-vllm.json` | Kimi默认参考：TP8；A/B复用同一组8卡，串行切换 | 原生Dynamo Frontend 19180 |
| `kimi-b300-vllm.json` | 同一CPU池方案的原生vLLM对照 | 当前活动实例原生vLLM 19181 |
| `two-instance-dynamo-vllm.json` | 小模型双TP1 worker、独占不同GPU，可同时运行 | 同一个原生Dynamo Frontend 19180 |
| `two-instance-vllm.json` | 小模型双TP1原生服务，可同时运行 | 不同bind IP各自19181 |

Kimi的TP8副本占用一组8卡，不会把它自动改成两份TP4。单机8卡通过 **A停止、CPU池保留、B用同一组GPU重新启动** 验证跨进程/实例复用；不把串行切换称为双副本并发。并行示例使用Qwen2.5-0.5B等小模型，正式模型能否并发由实际显存和资源合同决定。

## 负载感知配置与验收范围

两份Dynamo模板均显式配置：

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
| 业务性能与API | Frontend整体及全部worker | 按Day0合同逐项验收，包括总C21/52、100000/768三档缓存、真实Claude Code和稳定性 |

负载分发不要求各worker请求数严格相等；若只运行单个TP8 worker，只能完成入口和复用检查，多worker分发仍记未测。并行小模型启动步骤见下文第5步；真实负载分发case为有限单轮时，样本数固定3×入口并发，原始响应、Frontend/全部worker的前后metrics及日志均写入任务目录。不能以容器健康或总请求成功数替代路由策略的实际证据。

## 复用的官方内容

- [官方Dynamo单机聚合示例](https://github.com/ai-dynamo/dynamo/blob/229be5cff1156859b0e3e43b598ee800b2f81ccc/examples/backends/vllm/launch/agg.sh)、公共helpers及[etcd/NATS配置](https://github.com/ai-dynamo/dynamo/blob/229be5cff1156859b0e3e43b598ee800b2f81ccc/dev/docker-compose.yml)以原字节保存在`vendor/dynamo/`；来源、SHA256和许可证见[sources.json](sources.json)、[NOTICE](NOTICE)。不安装或调用上游skill。
- 使用[官方Kimi专用Dynamo镜像](https://github.com/ai-dynamo/dynamo/releases/tag/v1.7.0-kimi-k3.1-pro-dev.1)：`nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.7.0-kimi-k3.1-pro-dev.1`，Dynamo源码`229be5cff1156859b0e3e43b598ee800b2f81ccc`。它是官方预发布快照，未做生产QA；版本选择不代表生产验收通过。
- [Dockerfile](Dockerfile)仅在官方base上安装固定`mooncake-transfer-engine==0.3.14`，用`--no-deps`保留原vLLM/Dynamo依赖栈。构建先解析base RepoDigest，部署再记录最终Image ID、实际包版本和connector源码摘要，所有容器按Image ID运行。兼容性预检不通过就停止，不自动换版本或改源码。
- 生成的`agg_worker.sh`复用官方启动逻辑，只做两项受校验的launch改动：去除小模型演示专用的约1.1GB GPU KV固定上限；将原生Frontend独立启动，以便一个Frontend管理多个worker。`MAX_MODEL_LEN`取冻结的完整模型上下文，`MAX_CONCURRENT_SEQS`取任务参数。保留官方`--enforce-eager`作为功能基线，后续性能优化另行冻结配置。
- Kimi的Dynamo模板使用官方worker的`--dyn-tool-call-parser kimi_k3`、`--dyn-reasoning-parser kimi_k3`以及多模态/Frontend decoding选项；原生vLLM对照保留其自身API解析参数。解析选择由官方worker发布给原生Frontend；CPU检查不代表真实工具、图文或思考输出已经通过。
- 原生vLLM参数基于[官方B300 KV Store recipe](https://recipes.vllm.ai/moonshotai/Kimi-K3.1-Pro?hardware=b300&kv_offload=kv_store_distributed_mooncake)。本例将其`embedded`改成官方支持的`standalone-store`，由独立SDK provider承担CPU内存，避免实例退出时其贡献内存随之丢失。provider使用[官方SDK setup/put/get接口](https://github.com/kvcache-ai/Mooncake/blob/main/docs/source/getting_started/quick-start.md)，进程持续存活；Master仅管理元数据。

## 现在可运行：离线准备

Linux、Python3.10+标准库即可。下面`prepare`不会运行Docker、联网或读取模型权重，空占位信息不产生部署通过结论。

```bash
EXAMPLE=examples/single-node-kv
bash "$EXAMPLE/deploy.sh" prepare \
  --config "$EXAMPLE/kimi-b300-dynamo-vllm.json" --task-root "$TASK_ROOT"
```

输出`$TASK_ROOT/single-node-kv/日期_秒_UUID/`。内含冻结源码、模型/运行配置、JSON格式的Compose文件及独立的`pool/`、`infra/`、`instances/<name>/日期_秒_UUID/`。每次启动实例再新建日志、状态、cache和临时目录，保留上一轮原件。模型、Frontend及CPU池容器使用准备时执行用户的UID/GID，在各自挂载的`/run`中工作，避免共享盘root映射引起写入权限冲突。公共脚本不含地址/凭据；实际配置复制到任务目录后填写，不提交公共分支。

## 后续机器到位后的部署步骤

以下是未来实际操作入口，**本次不执行**。实际启动需要本机Docker Compose v2、NVIDIA Container Toolkit、足够GPU/CPU内存、完整本地模型及平台权限。

1. 固定任务根目录，下载并物化模型snapshot，核对官方revision。所有配置、日志、清单、缓存和中间结果放在`TASK_ROOT`；不自动下载模型。生成完整权重/tokenizer/config SHA256清单：

   ```bash
   bash "$EXAMPLE/deploy.sh" freeze-model --model-dir "$MODEL_DIR" \
     --out "$TASK_ROOT/contracts/model-files.json"
   ```

2. 生成含Mooncake SDK的模型运行镜像；这一步会下载官方base。原生vLLM和Dynamo两种模式可共用这份镜像，API入口由配置选择。Dynamo模式另需提前拉取官方示例的`bitnamilegacy/etcd:3.6.1`与`nats:2.11.4`，实际Image ID也在预检冻结。

   ```bash
   bash "$EXAMPLE/deploy.sh" build-image --task-root "$TASK_ROOT"
   # 仅Dynamo模式需要；将命令输出保存到TASK_ROOT日志
   docker pull bitnamilegacy/etcd:3.6.1 > "$TASK_ROOT/etcd-pull.log" 2>&1
   docker pull nats:2.11.4 > "$TASK_ROOT/nats-pull.log" 2>&1
   ```

3. 复制所选JSON到`$TASK_ROOT/contracts/`，填写`model.path`、真实`revision`和`manifest`，按实际RAM调整池大小及每卡缓冲。`native_context_length`必须与实际`config.json`一致，不裁剪到4096以迁就示例；Kimi示例1048576仍须实际核对。选择GPU归属和串行/并行策略，然后重新`prepare`。记录输出目录为`RUN`；预填占位的演示包不能直接启动。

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

正式交付以Kimi的**原生Dynamo Frontend整体**为业务验收对象，按既有合同补100000/768的0%/80%/95%、总C21/52、长上下文、API、真实Claude Code五类任务和稳定性，逐case更新正式报告。`/metrics`、`/v1/metrics`、`/v1/messages`、缓存及计时逐项验收；原生接口未验证的项目如实留待验，不能为补接口再加自研Gateway，也不能将worker metrics当成入口协议通过。

历史Qwen自研Gateway实测、原始InferenceX六点复现和本单机候选分别保留身份。新模型流程仍通用，本例的Kimi参数不是其他模型的默认值。
