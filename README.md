# Kimi-K3.1-Pro 四机 2P2D 部署

两台八卡 B300 运行 Prefill，两台运行 Decode。生产入口使用 Nginx `18080`，请求经模型服务的图文准入 `29688` 到 Dynamo Frontend `29680`。控制面与其中一台 Prefill 同机，生产入口可放在任一配置指定的节点上。

```text
客户端 → Nginx → 模型准入 → Dynamo Frontend
                                  │ least-loaded
                                  ├─ Prefill × 2 ── NIXL / UCX RoCEv2 ── Decode × 2
                                  └─ etcd / NATS
                               四个 worker 共用 Mooncake RDMA CPU KV 池
```

这份配置根据四台运行容器、控制面资产与当前入口的只读检查整理。Dynamo 使用 `least-loaded` 和 1 秒会话亲和。Prefill 和 Decode 都用 TP8/DCP8、FP8 KV 和 5 个 DSpark 草稿 token，采用 `standard` 拒绝采样。Prefill 使用 EP、EPLB、4,096 token 长 Prefill 阈值和 0.97 显存利用率。Decode 使用 `latency_specialized`、ReplaySSM、FlashInfer autotune，CUDA Graph 捕获上限为 768，显存利用率为 0.98。每个 rank 向 Mooncake embedded Store 贡献 190 GiB，32 个 rank 合计约 5.94 TiB。NIXL 负责 P/D 请求级交接，Mooncake 负责跨实例 CPU KV 复用。

当前 Frontend 载入包含 XTML 长度约束与 Kimi `scope:auto` 的 Dynamo `_core.abi3.so`。四个 worker 载入统一的基础 Dynamo runtime，两个二进制分别校验哈希。结构化工具调用补丁位于 [runtime](runtime/)，版本和 SHA-256 位于 [fleet.example.json](fleet.example.json) 和 [runtime-identity.json](profiles/runtime-identity.json)。

## 准备镜像和资产

| 项目 | 现场身份 |
| --- | --- |
| vLLM、Frontend、Mooncake master | `docker.m.daocloud.io/vllm/vllm-openai@sha256:01257a77db1a749f97a542431d40c89cbec750c2f1585282e5975b4872ea7b19`，vLLM `0.1.dev25380+gf4c96184b`，XGrammar `0.2.9` |
| Dynamo runtime | `1.8.0`，revision `ec06c09e7232e24f6faeec4069acdc61e4379916` |
| 模型准入 | `kseo-k31-runtime-offline-v5:20261201`，从部署环境中的已核验镜像归档导入 |
| 控制组件 | `bitnamilegacy/etcd:3.6.1`、`nats:2.11.4`，镜像 ID 已固定 |
| 模型及草稿 | `moonshotai/Kimi-K3.1-Pro`、`Inferact/Kimi-K3.1-Pro-DSpark`，从 [主模型清单](profiles/model.sha256) 和 [草稿清单](profiles/draft.sha256) 校验本地快照 |

在四台机器安装 Docker、NVIDIA Container Toolkit 与 Python 3.10+。准备四台八卡 B300，确认共同的七条 RoCEv2 rail 及实际 GID。示例使用 `mlx5_bond_0:1` 至 `mlx5_bond_6:1` 和 GID index 3。镜像可从固定 digest 拉取或通过 `docker load` 导入归档。`preflight` 按本地 Image ID 校验镜像。

将模型、草稿、基础 Dynamo runtime 和已核验的 Frontend 补丁二进制放到 `paths` 对应的目录。基础 runtime 包含 `dynamo`、`ai_dynamo-1.8.0.dist-info` 和 `ai_dynamo_runtime-1.8.0.dist-info`。若需重建补丁，从固定 revision 准备纯净源码和对应构建环境，运行下面的离线构建入口。构建结果的实际 SHA-256 需要进入部署配置及验收记录。

```bash
bash runtime/build-frontend-core.sh "$DYNAMO_SOURCE" "$DYNAMO_BUILD_ENV" "$NEW_OUTPUT_DIR"
```

构建环境沿用线上配方中的 `build-venv`、Cargo/Rustup 缓存、目标目录和 Swagger UI 归档。脚本校验原始和补丁后的 Rust 文件，产出 wheel、Frontend `_core.abi3.so` 以及 `core.sha256`。部署时优先使用已核验的线上二进制。

## 渲染和部署

复制 `fleet.example.json` 到 `fleet.local.json`，填写四台的私网 IPv4、资产路径和实际 RDMA 设备。示例地址用于离线渲染。四台使用相同配置与同一个唯一部署 ID，生成的配置按部署 ID、节点和角色分目录。`plan` 只输出命令和生成文件内容，`preflight` 检查本机地址、端口、镜像、运行时、模型和 GPU/RDMA 资源。

```bash
python3 deploy.py plan prefill --config fleet.example.json --node node2 --deployment-id offline-check
python3 deploy.py plan decode --config fleet.example.json --node node4 --deployment-id offline-check
python3 deploy.py plan frontend --config fleet.example.json --node node3 --deployment-id offline-check
python3 deploy.py render-nginx --config fleet.example.json
```

在目标环境正式启动时，首先在计划中的节点对各自角色执行 `preflight`。下面使用示例的角色安排，命令均在标记的目标机本机执行。

```bash
cfg=fleet.local.json
id=k31-release-01

# node3 上的控制面。核对 etcd、NATS 与 Mooncake master 已监听后再启动 worker。
for role in etcd nats mooncake frontend admission; do
    python3 deploy.py start "$role" --config "$cfg" --node node3 --deployment-id "$id" || exit 1
done

# 分别在对应目标机上执行。四台可以并行加载。
python3 deploy.py start prefill --config "$cfg" --node node2 --deployment-id "$id"
python3 deploy.py start prefill --config "$cfg" --node node3 --deployment-id "$id"
python3 deploy.py start decode  --config "$cfg" --node node4 --deployment-id "$id"
python3 deploy.py start decode  --config "$cfg" --node node5 --deployment-id "$id"

# node3 确认入口、控制面、四个 worker 和共享池已就绪。
python3 deploy.py check --config "$cfg"
```

worker 使用 `on-failure:5`，控制面、Frontend 和准入使用 `unless-stopped`。容器名包含部署 ID、节点和角色，可以用 `docker logs` 按角色定位。两个 Decode 完成图捕获和 autotune 后再接入业务流量。

| 接口 | 默认端口 |
| --- | --- |
| 原生 Dynamo Frontend、模型准入、Nginx | `29680`、`29688`、`18080` |
| Prefill 系统和指标、Decode 系统和指标 | `29181`、`29182` |
| NIXL 侧信道 | `29202` |
| etcd 客户端和本地 peer、NATS | `29379`、`29380`、`29422` |
| Mooncake master RPC 和本地管理指标 | `29511`、`29513` |

## 接入和验收

`render-nginx` 生成 `18080` 的 server block 以及 `/metrics/node127` 至 `/metrics/node130` 四条指标路由。将模板纳入目标环境批准的 Nginx 配置，先检查语法，再按既有运维流程接流。模型准入服务使用 `64,000,000` 字节请求体上限，超限返回 HTTP 413 JSON，单帧图片以实际 Base64 解析为准，并明确拒绝多帧。模型原生上下文为 1,048,576 token，按当前服务的上下文预算处理。

```bash
python3 verify_api.py --base-url "$CODING_BASE_URL" \
    --metrics-suffix node127 --metrics-suffix node128 --metrics-suffix node129 --metrics-suffix node130
# 在确认的验收入口主动发送小流量文本、图文、SSE 和工具调用。
python3 verify_api.py --base-url "$CODING_BASE_URL" --run-inference
```

正式验收记录两台 P 与两台 D 的真实分发、NIXL 传输、跨实例 Mooncake 命中、服务端 usage、TTFT/ITL/TPOT 和业务稳定性。上线前执行长上下文、图文拒绝边界、Claude Code 和工具 schema 测试。涉及在途流量时先主动摘流，验证新请求计数停止增长、流式请求与 worker 队列及 KV 交接排空，再退出旧实例。排空异常时暂停变更并等待确认。

## 1P1D 实验窗口

已经在运行的 2P2D 可使用 [1P1D 实验窗口工具](tools/k31_1p1d/README.md) 临时隔离 P002、D004。默认北京时间 22:00 开始摘流，次日 07:00 前验收回切，生产由 P003、D005 留守。

## 流式重复输出保护

`stream_guard_mode=abort` 在模型准入服务检查 `/v1/messages` 和 `/v1/chat/completions` 的 SSE。正文、思考输出和每个工具参数独立累计，跨事件连续出现 32 个感叹号时取消该请求剩余的后端生成，并发出该协议的正常终帧。Messages 保护命中时用 `max_tokens` 表示截断，Claude Code 可以据此自动续跑。如果已转发完整的工具调用，终止原因使用 `tool_use`。正常请求继续沿用模型的原生终止原因。

已转发的内容保留。未完成的工具参数在服务内缓冲，命中后丢弃。正常工具调用完成后按原来的顺序转发。截断时复用上游已经报告的 usage。

在线变更时在独立端口启动新准入副本，用 `observe` 统计命中，再切少量新请求到 `abort` 副本。通过 Nginx 平滑重载调整比例，每次切换用实际长 SSE 的终帧和 usage 核对在途请求。旧准入待排空后保留为回退入口。灰度期间按 `stream_guard` 结构化日志检查 `soft_stop`、正常 `native_end` 和异常结束情况。

## 离线验证

```bash
python3 -B -m unittest discover -s tests -v
PYTHONPATH=admission python3 -B tests/http_stream_guard.py
```

HTTP 回归使用模型准入镜像中的 `aiohttp` 和 `Pillow`，在本地模拟上游 SSE，核对终帧、正常流量透传及上游断开。
