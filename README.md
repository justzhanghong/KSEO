# Kimi-K3.1-Pro 五机 RDMA 部署

五台八卡 B300 各运行一个独立的 Dynamo vLLM TP8/DCP8 实例。001 承载原生 Dynamo Frontend、etcd、NATS 和 Mooncake master。Dynamo 使用 `kv` 路由，结合 worker 负载和 GPU 前缀 KV 事件分发请求。每台的 Mooncake provider 贡献 2 TiB CPU 内存，五台共享 10 TiB，数据面使用 RoCEv2 RDMA。每台预填充和解码都由本机 worker 完成。

```text
                   Dynamo Frontend 19180
                  /    /    |    \    \
                001  002   003   004  005   vLLM worker
                 |    |     |     |    |
                 +----+-----+-----+----+    Mooncake RDMA CPU KV
                         |
                 Mooncake master 50051     位于 001
```

此工程根据 2026-12-07 对五台运行容器和 Compose 生效配置的核对整理。按现网保留 1,048,576 token 上下文、图文输入、FP8 KV、4 个 DSpark 草稿 token、标准拒绝采样、草稿 Triton Attention、4,096 长 Prefill 阈值和 worker `on-failure:5`。001–004 的 GPU 显存利用率为 0.97，005 为 0.95。Dynamo 请求面仍用 TCP，Mooncake 数据面用 RDMA。

## 镜像与模型

以 [images.json](images.json) 中的 registry digest 与本地 Image ID 为准。运行时为 NGC `nvidia/ai-dynamo/vllm-runtime`，容器内为 Dynamo 1.7.0、vLLM `0.32.1rc1+g230545257e.cu134`、Mooncake CUDA 13 SDK 0.3.14。etcd 和 NATS 分别使用 `bitnamilegacy/etcd:3.6.1`、`nats:2.11.4`。可从 registry 获取固定 digest，也可用已核验的归档导入，启动脚本按 Image ID 确认。

| 资产 | 默认路径 | 文件身份 |
| --- | --- | --- |
| 主模型 `moonshotai/Kimi-K3.1-Pro` | `/data/b300/models/Kimi-K3.1-Pro` | [主模型 SHA-256 清单](profiles/model.sha256) |
| 草稿 `Inferact/Kimi-K3.1-Pro-DSpark` | `/data/b300/models/Kimi-K3.1-Pro-DSpark` | [草稿 SHA-256 清单](profiles/draft.sha256)，revision `e4e6e6261e9f8b6d5f249f9627eb6b109d762d5f` |

把同一个模型快照和草稿分发到五台，在部署前从各自模型目录运行 `sha256sum -c`，参数填写对应清单的绝对路径。

## 本地渲染与正式启动

要求 Python 3.10+、Docker Compose v2、NVIDIA Container Toolkit，以及可用的 RoCEv2。每台需有八张空闲卡、超过 2 TiB 可用主机内存以及所选 GID 对应的 uverbs。配置样例使用文档示例地址。

1. 复制 `fleet.example.json` 到 Git 忽略的 `fleet.local.json`。填写五台私网 IPv4、各节点 RoCEv2 GID、设备路径和模型目录。默认设备为 `mlx5_bond_0`、物理端口 1、GID index 3。五台使用同一份配置，部署目录按节点及部署 ID 隔离。
2. 将源码放到各目标机。在 001 生成配置后启动控制面。其余节点可并行渲染配置。
3. 控制面就绪后，在五台分别启动本机 provider、worker。每台将示例中的 `node` 改为本机节点编号。待本机 provider 完成 SDK put/get 自检后，脚本才启动 worker。

```bash
node=001
root="/data/b300/deploy/kimi-rdma/release-01/$node"
python3 deploy.py render --config fleet.local.json --node "$node" --run-dir "$root"

# 只在控制节点 001 执行
sudo python3 deploy.py start-control --config fleet.local.json --node "$node" --run-dir "$root"

# 五台各在本机执行，保持同一部署 ID，并填写各自的 node
sudo python3 deploy.py start-replica --config fleet.local.json --node "$node" --run-dir "$root"
python3 deploy.py status --config fleet.local.json --node "$node" --run-dir "$root"

# 在控制节点执行
python3 deploy.py verify --config fleet.local.json
```

`render` 只写本机配置。启动时已有同名容器须属于同一份 Compose；固定端口被其他应用占用时停止启动。控制面与每个 worker/provider 的日志分别落在此部署目录内。若部署后要释放某台机器，先从 Dynamo 摘流并等该 worker 的在途请求和 KV I/O 排空，再停止 worker，最后停止它的 provider。

### 网络

在五机专用私网允许节点间访问所需端口。etcd、NATS 和 Mooncake 控制端口使用私网，Mooncake 管理指标 `9003` 和 NATS 管理端口 `8222` 留在控制节点。按已批准的访问范围开放推理和指标入口。

| 用途 | 端口 |
| --- | --- |
| Dynamo HTTP、每实例系统和 `/metrics` | `19180`、`19181` |
| etcd、NATS、Mooncake master RPC | `2379`、`4222`、`50051` |
| Dynamo worker RPC、响应流 | `53101`、`53102` |
| Dynamo Frontend RPC、响应流 | `53111`、`53112` |
| Mooncake 客户端与传输端口范围 | `12300–12427`、`15300–15427` |
| worker 本地 KV 事件和查询 | `20080`、`51001` |

## 可选 Coding 入口

原生 `19180` 支持 `/v1/messages`、`/v1/chat/completions` 和 `/metrics`。若需复用当前 Coding 入口的 Messages 档位映射和图文准入，将 `coding_core` 设为外部提供的 Dynamo `_core.abi3.so` 绝对路径。工程按现网二进制的 SHA-256 校验，补丁在 [coding/dynamo-kimi-effort.patch](coding/dynamo-kimi-effort.patch)，上游源码 revision 为 `1a96a04cc606e5f36c5a473f5127cf9b860679c2`。

控制节点启动同一 Dynamo namespace 的第二个 Frontend `19182`，RPC 端口为 `53171/53172`。控制节点和 005 各启动本机图文准入 `127.0.0.1:19085`，再使用生成的 Nginx 配置启动 `18080`。控制节点的 `/metrics/node126` 至 `/metrics/node130` 指向本部署配置中的五个 worker。

```bash
# 启用 coding_core 后，在控制节点和 005 各执行一次
sudo python3 deploy.py start-coding --config fleet.local.json --node "$node" --run-dir "$root"
sudo nginx -t -p "$root/nginx/" -c "$root/nginx/nginx.conf"
sudo nginx -p "$root/nginx/" -c "$root/nginx/nginx.conf"
```

## 验证范围

`verify` 检查 Dynamo 的五个路由、每实例健康和指标、Mooncake 的五个 2 TiB segment。正式验收还需逐 worker 定向请求，分别核对首包、流式终帧及服务端 usage，用跨 worker 的同一前缀实测 Mooncake RDMA 复用。测试工具和夜间值班调度由上线环境接入。

```bash
python3 -B -m unittest discover -s tests -v
```
