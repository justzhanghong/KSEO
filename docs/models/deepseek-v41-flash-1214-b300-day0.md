# DeepSeek-V4.1-Flash-1214 单机八卡 B300 Day0 Workflow

沿用 [KSEO Workflow](../../README.md#workflow关键步骤) 的冻结、预检、部署、API 验收、上线结论依赖测试、独立复核和交付顺序。本模型使用 [1214 简版业务合同](../../examples/single-node-kv/deepseek-v41-flash-1214/contracts/business-contract.json) 和[单机复现资产](../../examples/single-node-kv/deepseek-v41-flash-1214/README.md)。一个原生 Dynamo Frontend 以 KV 模式路由到两个并行 TP4 vLLM 聚合实例，两实例共用独立的 2 TiB Mooncake CPU 池。每个实例自行完成 Prefill 和 Decode。

| 阶段 | 完成条件 | 主要证据 |
| --- | --- | --- |
| 冻结与准备 | 确认节点归属、八卡及双 NUMA、镜像、权重、报告模板和回放画像 | 资源交接，模型 revision 与清单，镜像 ID，任务合同 SHA-256 |
| 部署 | A、B 均真实推理，DSpark 生效，RDMA 共享池可用，A 写 B 读通过 | 容器与 worker ID，逐实例真实请求，原生事件和缓存指标 |
| API 与回归 | 两种 API、真实 Claude Code、三项历史故障、原生长上下文、图片与 Thinking 档位逐项通过 | 原始终帧与 usage、CPU 分片、工具轨迹、原生模板预算 |
| 性能与三小时稳定性 | 整入口 C104、C140 通过指定形状，另完成 C140 闭环三小时 | 900 秒逐点日志、回放全窗口审计、逐小时及资源指标 |
| 生产发布 | 确认旧流排空方式，公网及内网 18080 使用正式策略，三个指标路由可访问 | 两侧探针、版本、Nginx 和 worker 身份、回切配置 |
| 交付 | 独立复算、签署上线结论、同步 Markdown／HTML／PDF 和部署包 | 验收状态、报告、配置及原件 SHA-256 索引 |

## 1. 冻结、下载与拓扑

- 先由一台 B300 从 [ModelScope](https://modelscope.cn/models/deepseek-ai/DeepSeek-V4.1-Flash-1214) 下载并核对 55 个文件；若 [Hugging Face](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214) 更快，使用冻结 revision 和同一文件 SHA-256。将验过的副本同步至指定节点，收端逐文件重验。2026-12-15 本次覆盖 002、003、004、005，部署使用交接后的 002。DSpark 草稿内置，权重索引和配置一并核对。
- 冻结源码、镜像完整 ID、解析器、模型清单、tokenizer／模板、A/B 的 GPU／NUMA／HCA、端口、KV 事件、Mooncake 配置、HTTP 策略、负载形状和源画像 SHA-256。每次候选使用带时间戳及随机后缀的独立运行目录。凭据、实际监听地址与原件均由运行环境提供。
- 公开基准只用于选候选和并发起点。按 B300、FP4、场景及聚合／多机 PD 拓扑对比。其他 GPU 和多机 PD 数据不能代替单机实测。C104 和 C140 由单实例参考并发 52、70 推算，均经整入口实测。TP2、PD 分离和饱和点未在同节点同负载下验证。 [InferenceX 模型参考](https://inferencex.semianalysis.com/infx/inference/deepseek-v41-flash) · [NVIDIA Dynamo 配方](https://docs.nvidia.com/dynamo/latest/recipes/deepseek-v4-1-flash#measured-performance)

### 1.1 复用已上线 Kimi 的机器

1. 盘点 Kimi-K3.1-Pro 2P2D 的所有现网入口、旧 Prefill 容器、在途请求、NIXL 与 Mooncake，留存配置和回切条件。先验证留守 Prefill 与两个 Decode 可处理真实请求。
2. 平滑切换新请求到留守 Prefill。保持旧 P、缓存段和传输服务在线，观测跨切换 SSE 的终帧和最终 usage。旧入口世代、Running/Waiting、请求计数、NIXL 交接和关键 KV 读取排空或持平后才撤注册。接收异常时恢复原路由。
3. 正常停止目标 P 的自有容器。核对留守 1P2D 的两台 D 均有真实请求，生产入口和共享池健康。确认目标节点八卡、主机内存、RDMA 及端口释放，再移交资源。 [Kimi 平滑摘流参考](https://github.com/justzhanghong/KSEO/tree/best_deploy_kimi_k31_1p1p)

## 2. 候选部署

| 组件 | 冻结配置 |
| --- | --- |
| vLLM A／B | GPU 0–3／4–7，各 TP4。vLLM 0.33.0，Dynamo 1.7.1 引擎运行时。max_num_seqs=192，max_num_batched_tokens=16384，显存比例 0.90，FP8 KV、MXFP4 索引缓存 |
| DSpark | 内置草稿、5 个草稿 token、probabilistic 草拟、standard 拒绝采样，关闭 adaptive verification。A/B 分别记录草拟和接受量 |
| Dynamo | NVIDIA 1.8.0 预览运行时、解析器 0.10.14、原生 KV 路由、deepseek_v41 tokenizer／Thinking／DSML，使用原生 KV 事件及 ZMQ 桥接 |
| Mooncake | CUDA 13 SDK 0.3.14、独立 Master/provider，注册 2,199,023,255,552 字节。A/B 按 NUMA 走对应的 RDMA HCA。本次同机共享内存写入探针失败后选定 RDMA |
| 上下文 | 1,048,576 token。完整输入加原输出预算超限返回明确 400。容量元数据适配校验锁定镜像中的原始模块哈希 |
| 端口 | Nginx 18080，图片准入 19180，原生 Frontend 19182，Worker A/B 系统口 19181／19183，Mooncake 指标 19184，隔离图文入口 19185 |

按[复现步骤](../../examples/single-node-kv/deepseek-v41-flash-1214/README.md)生成 Compose 并启动。分别让 A、B 真实出 token。用随机长前缀做冷负控，A 写入，B 初次读同一前缀，核对 B 的缓存 usage、Mooncake GET、请求归属和输出。Dynamo 对 GPU 前缀缓存的感知与 vLLM 连接器读共享池分别取证。19181 和 19183 是系统及指标端口。

## 3. 上线依赖测试

### 3.1 API、回归与长上下文

| 用例 | 覆盖与判定 |
| --- | --- |
| API、SSE 与真实客户端 | 模型列表、健康检查、OpenAI Chat Completions、Anthropic Messages、count_tokens、指标。A/B 分别核验纯文本、图文、非流式／流式、终帧、实际 usage、缓存及真实 Claude Code |
| 工具与取消 | 自动、指定、必需、严格、并行、往返和多轮。核对 schema、工具 ID 与结果，验证截断、缺失字段、协议错误及断连释放 |
| Decode 卡顿 | A/B 各做正常采样的文本、自动工具和严格工具对照。观察出 token 进度、Running/Waiting、引擎 ITL 与客户端相邻内容事件。性能及三小时轮持续观测，30 秒无进展作本次冻结判定，超过 1 秒的集中停顿另记。两种间隔分列 |
| Thinking 解析与自动压缩 | CPU fixture 覆盖 token／分片、引号、反引号及代码围栏。OpenAI 与 Anthropic 分别检查思考和正文。真实 Claude Code 触发自动压缩后，验证可见摘要、续接及回读预埋内容 |
| 残缺工具造成空输出 | 覆盖截断参数 JSON、未闭合工具包装、工具分片后的合法正文和正常终帧。残缺调用不得执行，有合法正文须完整返回，截断应有协议终止原因。HTTP 200 成功终止但无正文且无完整工具判失败 |
| 工具结果含控制字符 | 对照实际 NUL、字面量转义和其他二进制控制字符。核对前端投影、是否送到 worker、两种 API 和 SSE 终帧 |
| 1M 上下文 | 实际输入 1,048,448 加预算 128 通过并保留终帧。相同输入加预算 129 及实际输入 1,048,608 均按协议拒绝。用目标 tokenizer 和服务侧计数核实长度 |

回归思路参考 [KSEO Thinking／工具修复](https://github.com/justzhanghong/KSEO/commit/90f316e727d6aac55c8bc4c057f044a84f1703b1) 和 [Dynamo DeepSeek 分片问题](https://github.com/ai-dynamo/dynamo/issues/19328)。修复后按新候选身份复验受影响的用例并保留失败原件。

#### DSML 工具解析故障

Claude Code 出现原始 `< | DSML | calls >` 和 XML 参数，或服务以 `end_turn` 结束却没有可见正文和工具块时，先记录请求 ID、协议、是否流式、终态和生效的解析器。该拓扑中 vLLM worker 生成 token，`--dyn-chat-processor dynamo` 路径由 Dynamo 原生 `deepseek_v41` 转换为 Messages 的 `tool_use` 或 Chat Completions 的 `tool_calls`。vLLM 自带的解析器也有类似案例，修复生效层以实际部署链路为准。 [Dynamo frontend-crates #315](https://github.com/ai-dynamo/frontend-crates/issues/315) · [vLLM #62051](https://github.com/vllm-project/vllm/issues/62051)

固定生产前端镜像、扩展 SHA-256、tokenizer 和解析器版本。用隔离 CPU 网络里的伪 worker 回放标准 DSML、ASCII 外层混普通 XML、标准外层缺有效 invoke、标准 invoke 混普通 XML。旧版在没有 GPU worker 的情况下即复现原样显示和空回复，因此将协议转换故障定位到 Dynamo 前端。历史截图对应的原始模型输出未取得，归因范围为隔离复现。

修复只对已识别的畸形工具帧发出解析错误，并由协议层返回 HTTP 错误或 SSE `error`。缺少有效工具结构时停止该次调用，避免推断工具名或参数。保留正常工具调用、Markdown 围栏及空行里的字面标签、正常工具参数中的 XML 文本，以及预算耗尽的终止原因。补丁与可执行回放见 [DSML 修复与 CPU 验证](../../examples/single-node-kv/deepseek-v41-flash-1214/README.md#dsml-修复与-cpu-验证)。

| 回归组 | 通过条件 | 2026-12-16 隔离回放 |
| --- | --- | ---: |
| 四种畸形工具帧 | 两协议均返回错误，正文无标记残片，无工具调用，无成功终止 | 3,728 |
| 标准工具帧及 XML 字符串参数 | 结构化工具调用包含工具名、参数和正确的工具终止原因 | 2,984 |
| 普通文本和代码块 | 字面标签、完整 XML 示例和空行按原文返回 | 3,408 |
| 输出预算耗尽 | 无残缺工具调用，保留 Messages `max_tokens` 或 Chat Completions `length` | 944 |

两种 HTTP API 均覆盖流式、非流式、Thinking 开关和不同字符／token 分片。该轮 11,064 项隔离回放全部通过。随后按第 4 节验证实际模型、切换途中的 SSE、图片准入、Thinking 档位和公网路由。隔离结果和现网抽验各自记录版本及证据。

#### 工具结果控制字符故障

本地 Bash 成功后，Claude Code 在下一次模型请求中携带工具结果。把二进制当文本读取时，该结果可能含实际 NUL。以失败请求的 ID、时间、前端版本为线索，按 JSON 解码后的 `tool_result` 文本计数。JSON 中的 `"\u0000"` 解码后是一个 NUL，`"\\u0000"` 解码后才是六个普通字符。清理源文件只影响后续读取，会话历史中的旧结果仍可能随恢复请求重发。 [JSON 字符串规则](https://www.rfc-editor.org/rfc/rfc8259#section-7)

用相同工具调用和历史，只替换工具结果文本。隔离 CPU 复现中，旧版对普通文本和字面量 `\u0000` 返回 200。仅加入一个实际 NUL 或复现历史的 460 个 NUL 即返回 `400 Invalid request`，对应请求未到伪 worker。实际拒绝点是 Dynamo Rust Frontend 的 `apply_template_inner`，发生在聊天模板渲染之后、分词和 vLLM worker 调度之前。 [Dynamo #20421](https://github.com/ai-dynamo/dynamo/pull/20421)

在现用 Dynamo 基线上回移结构化工具文本重渲染，并扩展到 C0、DEL 和 C1 控制字符。保留 LF、CR、TAB 和普通 Unicode。含控制字符的字符串会将其写作可打印的 `\uXXXX`，并转义该字符串已有的反斜杠，保留实际字符与原有字面量的区别。正常纯文本与字面量对照的 prompt token 应和基线一致。普通用户消息里的实际 NUL 保留原有 400 判定。

按[补丁与可执行回放](../../examples/single-node-kv/deepseek-v41-flash-1214/README.md#工具结果控制字符修复与-cpu-验证)核对实际到达伪 worker 的文本。复验工具结果的字符串和文本块形式、Chat Completions、Messages、count_tokens 和 SSE 终帧，再跑现有 DSML 和 Thinking 回归。上线沿用第 4 节的旁路与排空顺序。原件留在任务目录，Workflow 只保存合成用例、版本和验收摘要。

### 3.2 官方图片限流

在 Nginx 和原生 Frontend 之间应用[图文准入](../../examples/single-node-kv/deepseek-v41-flash-1214/image-admission/policy.json)。Messages 和 OpenAI 共用单请求规则，图片跨消息累计，文件格式取决于内容，assistant 消息带图按协议返回 400。图片沿用模型服务的常规调度，不设额外图文并发或 QPS 上限。

| 项目 | 验收值 |
| --- | --- |
| 数量及尺寸 | 最多 600 张。1–14 张每图单边最多 8192 像素，15–600 张最多 4096 像素 |
| 格式 | JPEG、PNG、GIF、WebP |
| 字节 | 内联或外链单图最多 32 MiB，实际图片合计最多 64 MiB，完整 HTTP 正文最多 48 MiB |
| 外链 | 公网 HTTP／HTTPS，最长 8192 字符，单图下载最多 60 秒 |
| 回归 | A/B 各测 1、16、64、150、300、600 张和 601 张拒绝，核对 14／15 张尺寸边界、字节越界、两协议公网图 URL 和至少 24 路图文同时进入后端 |

网关覆盖内联与公网 URL。Files API 使用独立接口，文件引用单图 64 MiB、含文件引用的请求图片合计 200 MiB。公网准入与原生内部传输分别冻结。实测内部 Frontend HTTP 正文 144 MiB、TCP 请求帧 160 MiB、单个 data URL 48 MiB。 [DeepSeek 官方视觉限制](https://api-docs.deepseek.com/zh-cn/guides/vision/#限制)

### 3.3 Thinking 等级映射

Anthropic `POST /v1/messages` 读取 `output_config.effort`。明确 `thinking.type=disabled` 时关闭思考，保留协议的输出预算与工具结构。

| Claude Code 输入 | 1214 原生档 | 模板预算 |
| --- | --- | ---: |
| `low`、`medium` | `low` | 50 |
| `high` | `high` | 75 |
| `xhigh`、`max`、其他值、缺省、`null` | `max` | 100 |

先用[原生映射补丁](../../examples/single-node-kv/deepseek-v41-flash-1214/deployment/frontend-effort-mapping.patch)构建并保存扩展身份。CPU fixture 核对实际到模板的 token 和关闭语义。真实候选及 18080 检查终帧、usage 及缓存分组，low 与 medium 复用，高档独立，max 组复用。仅有 HTTP 200 无法证明档位生效。

### 3.4 两个指定性能点

- 每请求完整 **100,000 输入 token、768 实际输出 token、95% 目标 token 加权缓存命中率**。独立预热约 95,000 token 前缀，按缓存块对齐，预热容差 512 token。用最终 usage 复算 `Σ缓存读 token / Σ完整输入 token`。
- 整入口依次实测 **C104（52 × 2）和 C140（70 × 2）**，每档 900 秒，截止后停止派发再排空。通过原生 KV 路由，保留两 worker 参与证据。热身、正式采样及探针分别计账。指定点之外不扫饱和点。
- 门槛为平均 TTFT ≤ 10 秒、平均 TPOT ≤ 50 毫秒、成功率 ≥ 99.90%。报告 P50／P90／P99、整入口吞吐、每卡输出 TPGS、Total TPGS 和实际在途。TPOT 逐请求按 `(E2E − TTFT)/(实际输出 token − 1)` 求值。P90 交互为逐请求 `E2E/实际输出 token` 的 P90 倒数。吞吐分母用实际窗口和 8 张 GPU。
- 已发请求须有唯一 ID 和终态。错误、提前结束、超时与取消保留在对应分母。客户端按 SSE 换行字节拆帧，保留 JSON 中的 Unicode 行分隔符。独立复算 throughput 时分开窗口内完成与排空量。

### 3.5 三小时稳定性

从授权数据源按时间顺序冻结 46,848 条匿名请求画像，含唯一请求 ID、匿名会话与可用的长度、预算、Thinking 元数据，正文由目标 tokenizer 合成。C140 闭环按源顺序选取可发请求并保留会话内顺序，完成一条补一条。轮转时加入前缀轮次标记。连续派发 10,800 秒后停止并排空，报告总耗时、源样本覆盖、未发清单和已发终态。回放与独立生产探针分别计数。

已发有效请求成功率至少 99.90%。逐小时核对成功率、TTFT、TPOT、失败分类，同时保存两 worker 原生延迟直方图、Running/Waiting、资源峰值、OOM、重启、容器 ID、Mooncake 写入失败、淘汰和真实 GET。独立复算 16K token 输入／输出分布、缓存命中、真实在途与全窗口进度。稳定性运行期间持续更新已完成 case，排空并通过全窗口审核后再更新稳定性结论。

## 4. 18080 发布、子路由与回切

| 外部路由 | 本机真实来源 |
| --- | --- |
| `POST /v1/messages`、`POST /v1/messages/count_tokens`、`POST /v1/chat/completions` | Nginx → 图文准入 19180 → 原生 Frontend 19182 |
| `GET /metrics` | 同一上游的 Dynamo Frontend 指标 |
| `GET /metrics/nodeA` | `127.0.0.1:19181/metrics` |
| `GET /metrics/nodeB` | `127.0.0.1:19183/metrics` |

应用[Nginx 路由模板](../../examples/single-node-kv/deepseek-v41-flash-1214/nginx/server.conf.template)，由环境提供监听地址、内网路由及公网映射。SSE 请求和响应保持无缓冲，后端未接入时明确返回 503。提前将 18080 和标准路径给网关维护方。分别从内网另一节点和公网观测机发真实 Messages 请求，验证终帧、usage 和三个 metrics URL。子路由逐一核对 Worker ID、Running／Waiting 和生成增量。

1. 前端热发布先核验原 Frontend 镜像 ID、补丁和扩展 SHA-256。在同节点另起 Frontend 19186 和相同图文准入 19187，连接同一服务发现与现有 A/B。先完成隔离回放，再直连 19187 验证真实模型的流式、非流式、工具结果往返、图片和 Thinking。
2. 备份配置，记录 Nginx master、原 worker 世代及 A/B 和 Mooncake 容器 ID。先在 18080 发起 SSE，等到首个正文增量后将新连接的准入上游由 19180 改为 19187。用 `nginx -t` 检查后平滑 reload，确认原连接在 reload 后继续输出并完整终止。新请求复验 Messages、档位、图文与指标。
3. 原 Nginx worker 世代退出且旧 19180 上游连接排空后才更新常驻 Frontend 19182。A/B 与共享池保持服务。实际验证常驻前端后，启动新的跨切换 SSE 探针，将新连接切回 19180。等旁路对应的 Nginx worker 和 19187 上游连接排空，再释放临时容器。持久化扩展标记并复验内外网。
4. 第一次切换异常时平滑恢复原配置，继续保留处理中连接的上游。恢复常驻端口时遇到异常，平滑切回已验证的旁路。回执记录两次切换的请求 ID、首个增量与终帧、各代进程与连接排空、扩展身份和复验范围。对仍活跃的连接继续等待自然排空。

2026-12-16 DSML 修复通过两次平滑切换发布。四条跨切换 SSE 均收到 `message_stop`，A/B 和 Mooncake 全程使用原容器。临时前端排空后销毁并复验公网 `/v1/messages`、`/metrics`、`/metrics/nodeA`、`/metrics/nodeB` 均为 HTTP 200，Messages 保留完整终帧。旁路同版前端的一图请求通过、601 图拒绝，Thinking 档位和不同实际预算的缓存分组通过。

2026-12-17 工具结果控制字符修复沿用现用 Frontend 镜像，扩展 SHA-256 为 `fec0698b1bd61130f061351fa9039ba3ca7a63c6254ac1902c48ce5b7ca34cc0`。隔离控制字符检查通过，DSML 回归通过 11,064／11,064。真实旁路覆盖两个 API、计数、流式、图文和 Thinking。北京时间 11:58:21 切往旁路，11:59:10 回切常驻前端，两次切换各有两条在途 SSE 正常收到 `message_stop`。12:00:48 旁路排空后回收。两组 vLLM worker 与 Mooncake 容器在整个窗口持续运行。公网 18080、三个指标路由和 Claude Code 配置入口均通过复验，真实 NUL 对照从 400 恢复为 200。

## 5. 独立验收与交付

将当前简版合同冻结为 `business_contract_asset`。API 完成后优先执行上线结论依赖用例，再由独立审核人使用[原件复算入口](../../examples/single-node-kv/deepseek-v41-flash-1214/README.md#独立审核)出具技术判定。此模型专用适配入口消费简版合同，C261／C351、0%／80% 矩阵和通用能力门槛留用各自的合同。沿用已核验的阶段结果时，记录原候选身份、变更影响和定向复验。

按项目提供的 Kimi 简版 v1.4 保留章节名称和顺序、推理加速组、负责人、部署／网关签字栏和主要表格。逐 case 同步同名 Markdown、HTML、PDF，浮点数统一两位小数，报告正文去掉材料链接。原件及 SHA-256 索引留在 `report_by_zh/_process/`。部署包保留模型清单、镜像身份、运行与验证入口、配置和扩展 SHA-256。

1. 验收结论（硬性门槛）
2. 部署配置
3. 性能测试
4. 线上数据回放与稳定性
5. 协议兼容性与长上下文
6. 模型能力回归与部署保真度（硬性门槛）
7. 上线建议

主要表格保留如下字段，实测及历史对照列按报告模板填写。

| 章节 | 表格字段 |
| --- | --- |
| 验收结论 | 验收项、验收标准、本版实测、上一版本实测、变化、是否达标、证据 / 测试方法 |
| 部署配置 | 项目、要求 / 参考、实际配置 |
| 性能测试 | 配置、并发、成功请求、Total TPGS、输出TPGS、P90交互、TTFT 均值（s）、TPOT 均值（ms）、缓存命中率、判定 |
| 线上数据回放与稳定性 | 项目、实测结果 |
| 协议兼容性与长上下文 | 用例、通过标准、结果 |
| 模型能力回归与部署保真度 | 评测项、参考 / 候选、差值、结果 / 证据 |

第 6 章的能力评测及部署保真度单独补测。分别登记技术完成、简版上线验收、平台审批和签字。必测项失败或证据不足时，暂缓对应上线判定。

### 5.1 已有实测基线

2026-12-15 单机双 TP4 的历史结果绑定当日候选与测试窗口。

| 场景 | 成功 | TTFT 均值 | TPOT 均值 | 加权缓存命中率 |
| --- | ---: | ---: | ---: | ---: |
| C104，900 秒 | 8,380／8,381（99.99%） | 0.34 s | 14.17 ms | 94.98% |
| C140，900 秒 | 9,555／9,558（99.97%） | 0.36 s | 16.78 ms | 94.98% |
| C140，三小时 | 97,297／97,297（100.00%） | 1.18 s | 25.74 ms | 61.86% |

三小时观察到三段集中超过 1.00 秒的引擎输出间隔，合计 235 次。最长客户端内容间隔 1.88 秒，未触发 30 秒门槛。定向 Decode 回归 72／72 通过。专项排查按当时任务结束，根因待确认。两档性能的四个 SSE JSON 解析失败均进入原分母。本次整理的压测适配器沿用回放的字节级分帧方法。

三小时结果对应 Thinking 映射发布前的 Frontend。映射随后经原生模板和生产 18080 定向验收，图文准入及三个指标路由也通过线上复核。
