# GLM-5.4 单机 Day0

本目录基于 `day0_deploy_dsv41_1214_single_node` 的 `c28adbd`。每台主机独立任务根目录，TP8 或双 TP4 入口统一使用 18080。配置文件不包含账号、Token、访问密钥、真实会话或业务内容。

## 工作目录和启动

在目标八卡节点检出 KSEO 到任务目录。进入本目录后把本目录的运行文件复制到任务根，保留仓库的 `src`、`examples` 和 `data`。设置 `MODEL_DIR`，默认 `/data/b300/models/GLM-5.4`。模型仓库 ZhipuAI/GLM-5.4 的原生 MXFP8 权重含一个 MTP 层。为避免混合量化，保留已有标准版权重。下载清单使用 ModelScope 文件 API 的 master 版本，校验每个文件的长度和 SHA-256。

```bash
curl -fsSL 'https://www.modelscope.cn/api/v1/models/ZhipuAI/GLM-5.4/repo/files?Revision=master&Recursive=true' -o files.json
python3 download.py >download.log
python3 -m venv bench
bench/bin/python -m pip install -r requirements.txt
bash start.sh
```

服务基于 vLLM GLM54 专用镜像。TP8 使用 MXFP8、稀疏 MLA、FlashInfer GVR2、NVFP4 KV、TP8 基线单实例或两路 TP4。上线候选执行原生 1,048,576 上下文，原始基线通过 `MAX_CONTEXT=263168` 复现。八个工作进程各提供 256 GiB Mooncake 存储。主控、推理后端、共享池指标仅绑定本机。GPU 为空闲状态、主控及服务名可用时启动。Mooncake 存储容量以实际注册量为准，使用率由主控独立核对。模型接口免 API 密钥，内外网共用 18080。默认仅接受本机回环。使用授权文件建立 SSH 本地转发时，目标设为 127.0.0.1:18080。允许 Windows 直接访问时，在网关工作目录的 `gateway.clients` 逐行列出外部实际来源 IP，重启网关生效。来源以 TCP 对端为准，同一 NAT 出口的用户共用准入权限。单节点指标为 `/metrics` 和 `/metrics/nodeA`。正式负载走 127.0.0.1:18080。

## 双 TP4 及短筛

在新的任务目录中执行 `DUAL=1 bash start.sh`，另一终端执行 `DUAL=1 bash verify_ready.sh`。实例 A 使用 0–3 卡，实例 B 使用 4–7 卡。18080 统一提供 `/metrics/nodeA` 和 `/metrics/nodeB`，健康检查要求两个实例就绪。负载分发使用最少在途请求，同负载轮转。每路单独注册 1 TiB，合计 2 TiB。

单 TP8 的原生 MTP1 和 MTP2 按 `MTP=1` 或 `MTP=2` 启动。不设草稿深度时默认关闭。切换实验请使用独立的工作目录，保留各自校准、草稿原始计数器、形状核验及配置。用 `bench/bin/python fixed.py scout140 140 180` 进行 C140 短筛。C140 也按双均值判定，短筛用于定位复测区间。C104 执行 900 秒正式验收。双实例入口并发取整机之和。

## 验证

在任务根目录执行。所有阶段串行占有整机。GPU 采样、时钟、镜像、实际参数和 API 证据应同步冻结。脚本按 KSEO 合同取 C104 和 C140，分别等于 52×2、70×2。两个数字都是入口总并发。固定形状使用不同后缀、校准到 100000 输入、768 输出，校验真实 usage。缓存值以实际命中 token 计，TTFT 从发起到首个有效增量，TPOT 为有效输出间隔除以实际输出减一。成功率按所有正式发出请求计算。校准、预热和短筛单独记账。

```bash
export PYTHONPATH="$PWD/src"
DUAL=1 bench/bin/python smoke.py
bench/bin/python vision.py
bench/bin/python fixed.py slo
bench/bin/python audit.py
bench/bin/python fixed.py matrix
bench/bin/python campaign.py agentx-smoke
bench/bin/python campaign.py agentx
bench/bin/python business.py
```

- 900 秒闭环，窗口结束后自然排空，按固定档再细化相邻并发。窗口内吞吐和含排空吞吐分开。正式门槛为平均 TTFT ≤10 秒，平均 TPOT ≤50 毫秒，请求成功率≥99.90%。原始 SSE 时间信息在每档 requests.jsonl，输入输出预算和随机种子在 case.json。冷缓存矩阵覆盖 0%、80%、95%，每档 3×并发条。
- AgentX 调用 KSEO 的工作流调度和真实 HTTP/SSE 采集器。采用哈希校验的 215 条完整匿名工作流，14,436 条请求。显式 ID 的固化映射来自仓库，GLM tokenizer 的普通词表中逐个检查 ID。起点 C64，步长 64，出现超限后按整数中点二分，至最高通过与最低超限仅差 1。窗口 1200 秒，平均 TTFT ≤10 秒且 平均 TPOT ≤50 毫秒。原始报文、调度事件和技术错误应独立复核。技术错误不能直接作为容量边界。短探测与正式点分目录。
- 历史业务压力复用原分支 46,848 行匿名画像，配置为 C140 三小时。禁止上传原始请求、访问凭据及运行日志。阶段入口 `business.py` 引用同分支既有回放脚本。
- API 覆盖 OpenAI、Messages 流式与非流式、模型列表、错误路径、工具与监控。思考等级沿用基线分组，low/medium 映射 low，high 映射 high，xhigh/max/其他/未传映射 max，显式关闭优先。GLM 原生模板以枚举控制，旧模型的 50/75/100 标签仅用于分组对照。
- 图片准入按[GLM-5.4 证据矩阵与选择记录](image-policy.md)执行。每请求至多 50 张，单图解码后文件小于 5,000,000 字节，宽高各至多 6000 像素。内嵌静态 JPEG、PNG、WebP。

## 长时间运行与流式进度

在不并跑其他压测的条件下执行 `bench/bin/python stability.py decode`，然后执行 `bash soak.sh`。脚本沿用参考分支 validation 中的画像校验、SSE 解析及业务合约。双路时通过统一网关发送 72 个流请求，覆盖普通文本、自动工具、严格工具；保留两组指标快照，按网关总并发记录，逐个检查终止帧及 30 秒无输出事件。

闭环回放校验 data 中的匿名元数据摘要与 46,848 个唯一 ID，按照画像构造合成负载，正式派发 10,800 秒。C140 每完成一条补发一条，按会话内串行顺序调度。不中途清空缓存。窗口后等待所有已发送请求自然完成，按派发时间切分小时，以全部发出请求为分母。同时报告平均 TTFT 和平均 TPOT 的速度判定。保留超时、各类 HTTP 错误、终止事件、超过 1 秒及 30 秒的内容停顿、指标采集、健康探测、引擎启动时间、重启次数、显存和温度。画像覆盖比例按实际发出的唯一来源 ID 单独统计。输出在 results/replay-c140 和 stability-evidence 中。禁止将原始会话、数据源凭据或现场来源地址放入 Git。

## 验收形状

- 固定输入 100000、输出 768，缓存只取 95%。正式点运行 900 秒并排空。C104 是验收档，C140 记录两项均值，仅作压力观察。容量依据独立的相邻正式档。旧命令 `fixed.py cache` 兼容复用两个 95% 窗口。
- 长度矩阵使用 1、8、32、64、96、128、256 Ki 输入，输出 256；并发 1、2、4、8、16、32、48；命中率 0%、80%、95%。每个组合独立检查冷缓存和实测命中。
- AgentX 图回放另以根会话并发扫点；区分请求在途数、根会话数和实际成功请求数。分别归档长稳、流式、API、字段适配和视觉准入测试。

## 缓存有效期和恢复机制

使用同一个 Mooncake 共享池。原始测试使用 10 秒默认有效期，引擎取回失败时终止本次请求。回放中曾出现响应头为 HTTP 200、正文先返回错误的情况。按终止事件和实际 token 统计，保留每条失败记录。候选配置将共享对象的有效期改为 120 秒，并启用 `kv_load_failure_policy=recompute`。若仍取不到历史数据，引擎重新计算缺失部分。两次运行应各自从派发开始保留完整的三小时独立证据，比较错误率、停顿、实际缓存读取量和单位时间产量。连接器读取故障与用户请求失败按各自口径汇总，不合并多工作进程日志为请求数。

## 大上下文 KV 调度修复

两路同时使用异步回读的场景见 [KV 预留修复与回归步骤](kv75724/README.md)。仅在匹配版本和源码摘要的镜像启用 KV75724_DIR。网关支持 maintenance-node 逐路排空，升级期间使用当前健康副本继续处理请求。

## 双路回读配置

双 TP4 运行时，先按 [缓存页与调度补丁说明](kv75724/README.md) 校验四个源码文件。默认的 `kv.json` 选用已在目标镜像确认生效的 `kv_connector_extra_config.tp_sharded_load=true`。同一组内由不同 rank 读回各自的块，再在组内聚合。该选项适用于本次实测的多卡 TP 部署。更换镜像、显存格式或并行拓扑时需在新组合上确认日志输出表明分片生效。

切换前核对两个健康接口与共享池，按 `maintenance-node` 分路停止新请求。核对连续清空的 Running、Waiting 和推理连接，保留该路原容器与配置，启动同路新实例。检查健康、镜像、端口、四项补丁摘要、容器挂载和 TP 分片启动日志。完成后恢复该路，再切换对侧。问题回退优先启动刚保留的原容器。新建原读法的实例可显式设置 `KV_CONFIG_PATH=kv-read-original.json`。日志采集必须对应当前运行的两个实例。切换期间网关仍接收模型请求，正在初始化的实例指标端点会短时缺失。

- [修复默认读法与分片读法的 56 路对照](results/kv-read-comparison.md)
- [修复调度后、启用分片前的边界数据](results/dual-recheck.md)
- [冻结答案和 21 题验收](results/agent-21.md)

- [双实例分片回读正式复验与分档等待统计](results/acceptance-sharded.md)
- [多轮窗口的分段计数与首字时间](results/agentx-windows.json)

在示例目录执行 `python3 -B check_current.py` 复核本次测试的冷热顺序、计时、窗口结束后的排空、两路排队计数及均值门槛。每阶段另校验容器指纹。面向低时延的容量判断取平均首字耗时不超过 10 秒且平均 TPOT 不超过 50 毫秒。固定负载 140 路只观察压力。AgentX 结果按根会话报告，单个会话可能并行发出多个工具依赖请求。

### 冻结输入与回放

设置 `export FROZEN_CASES="$PWD/results/frozen-cases.json"` 后，回放脚本在首次重置前检查 8 个固定档和 147 个变长档的完整键集、输入长度、输出长度、命中目标、并发和派发窗口。每点按原始整数初始化生成器。种子可达 60 位，转存时使用 Python 整数或支持大整数的解析器。关闭此开关时仍按首次采集方式随机生成。可先运行 `FROZEN_CASES="$PWD/results/frozen-cases.json" python3 -B -c 'import fixed; print(len(fixed.FROZEN))'` 确认 155 个档位就绪。正式目录使用空的 results 数据目录并通过环境变量指向只读配置副本。先在忙闲指标、网关排空及镜像指纹校验通过后执行冷启，保留原始计时和回放顺序。

变长负载的首次复测因目录缺少种子，在首条样本派发前中止。现场从初轮结果逐点补齐配置并按字节核对后续测。单个点结束后核验 `case.json`、`requests.jsonl` 与汇总结果。

[仅用平均 TTFT 与 TPOT 的 SLO 遍历](results/speed-walk.md) 附复算和补测命令，覆盖基础矩阵与后续并发探测。对同一请求先计算逐 token 延迟，再等权汇总。验收窗口和压力观察分开呈现。

### AgentX 均值档位二分

按总根会话计量。[邻档证据与排空](results/agentx-integer.md) 给出 72、73、74、76 的独立均值及每 5 分钟运行与等待变化。二分先运行 74，超标后测 73。平均 TTFT ≤ 10 秒且平均 TPOT ≤ 50 毫秒时通过。不将 73 档按比例换算为每实例 36.5 条 HTTP 在途。

- 直接使用 `python3 -B check_current.py` 读取归档摘要并复算窗口、速度判定与档位顺序。
- 原始数据目录的设备、镜像及进程指纹要与构成区间的两档相同。保留数据目录中的 results/agentx-72 和 results/agentx-76，两个实例和外部缓存池均已排空后，使用 `python3 -B agentx_integer.py` 打印下一档或复核已有结果。增加 `--run` 在独占窗口调用 campaign.agent 补齐缺少的测点，脚本会依次校验缓存清空、1,200 秒派发和全部排空后的算术均值。原有完整档直接复用，残缺回执停止待查。这些数值来自现场实测，独立审计状态与原回执一致。
