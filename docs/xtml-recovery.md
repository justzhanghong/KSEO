# Kimi XTML 正文恢复与滚动上线

## 故障与修复

Kimi-K3.1-Pro 的自动压缩出现过 HTTP 200、正常结束、可见正文为空。一次诊断回放捕获了 15,456 个生成 token，确认模型先关闭 `think`，再打开 `response`，并生成了完整摘要。Dynamo 在引号或代码围栏跨过这对通道标记时，将标记和摘要当作 `thinking` 文本。另一个 CPU 用例中的未闭合 `argument` 或 `json` 包装让解析器在流结束时丢掉余下缓冲区，包括合法正文。

[补丁](../runtime/kimi-xtml-recovery.patch) 给这两个分支增加了有限恢复。存在歧义时暂存尾部，完整的 `think` → `response` 切换和正文终止标记共同确认边界。异常参数包装只丢弃其前缀，残缺参数不会生成工具调用。完整工具参数中的字面标记和引用里的示例继续按原来的通道解析。没有可信的终止边界时沿用原处理。恢复保留模型的 thinking。

## 构建和回归

`runtime/build-frontend-core.sh` 适用于有固定 Cargo 缓存的 Dynamo 1.8.0 构建环境，另需 `patch`。它将 `dynamo-parsers-v2` 0.10.2 复制到独立输出目录，核对补丁前后的源码摘要，并在 **Python bindings 自己的 Cargo workspace 和锁文件**内把该 crate 改为路径依赖。顶层 workspace 中的 `[patch.crates-io]` 不会自动应用到独立的 Python wheel 构建。构建保持 `--locked --offline`。

已验收的线上二进制基于当时生效的 Frontend 源码构建，另承接了既有的上下文超限错误修正。构建脚本接受固定 revision 的原始结构约束源码，或已核验的 `scope:auto` 版本。从洁净源码构建时应记录实际二进制 SHA-256，并按新版本重新验收。线上二进制的身份在 [运行时清单](../profiles/runtime-identity.json) 中登记。

```bash
bash runtime/build-frontend-core.sh "$DYNAMO_SOURCE" "$DYNAMO_BUILD_ENV" "$NEW_OUTPUT_DIR"
python3 -B -m unittest discover -s tests -v
```

在有 Docker 权限的测试机上，将旧、新两个 Frontend 核心分别挂载到同一基础 runtime。`--tokenizer` 指向含模型配置、tokenizer 和模板的本地快照。Python 3.12 prefix 和 tokenizer 依赖需要兼容所选容器镜像。测试使用网络隔离的 CPU worker，以合成 token 流模拟正常和异常分片，不需要加载模型权重。

```bash
python3 runtime/check-frontend-recovery.py \
    --baseline "$ACTIVE_CORE" --candidate "$NEW_OUTPUT_DIR/_core.abi3.so" \
    --runtime "$DYNAMO_RUNTIME" --tokenizer "$MODEL_TOKENIZER_SNAPSHOT" \
    --python-prefix "$PYTHON312_PREFIX" --python-deps "$TOKENIZER_DEPS" \
    --out "$REGRESSION_OUTPUT"
```

离线验收同时检查正文与 thinking 归属、正常工具参数原文、HTTP 终帧和最终 usage。两个 API 各 28 个场景，共 56 个通过。Rust 的定向用例位于 [补丁内](../runtime/kimi-xtml-recovery.patch)，也可使用 [独立切分驱动](../tests/xtml_parser_splits.rs) 对构建产物中的 parser rlib 复验。2026-12-14 已检查 6 类、959 个 UTF-8 字符分片位置。

## 滚动上线

在运行 Frontend 和 admission 的节点上准备经过回归的核心。先跑默认计划，再加 `--apply` 启动私有候选。旧容器、worker、etcd、NATS 和 Mooncake 继续服务。候选沿用原 Frontend 和 admission 的镜像、参数及只读挂载，仅替换核心和监听端口。下例端口用于与活动实例隔离，入口地址按目标环境设置。

```bash
python3 runtime/start-frontend-candidate.py \
    --active-frontend "$ACTIVE_FRONTEND" --active-admission "$ACTIVE_ADMISSION" \
    --candidate-frontend "$CANDIDATE_FRONTEND" --candidate-admission "$CANDIDATE_ADMISSION" \
    --frontend-port 29684 --admission-port 29690 \
    --core "$NEW_OUTPUT_DIR/_core.abi3.so" --sha256 "$VERIFIED_CORE_SHA256" --apply
python3 verify_api.py --base-url "$CANDIDATE_BASE_URL" --run-inference
```

候选私有入口先核对真实流式和非流式文本、图文、工具调用、终帧、usage。另用合成请求覆盖自动、指定、必需、严格和单次工具调用。通过后从当前完整 Nginx 配置保留一份冻结基线。在 Nginx 节点为每档生成配置，保留各 worker 的 `/metrics` 路由。

```bash
for percent in 10 50 100; do
    python3 runtime/render-frontend-rollout.py --baseline "$FROZEN_NGINX_CONFIG" \
        --active "$ACTIVE_ADMISSION_ADDRESS" --candidate "$CANDIDATE_ADMISSION_ADDRESS" \
        --percent "$percent" > "$ROLL_DIR/nginx-$percent.conf"
done
```

每档发布前用 `nginx -t -c <候选完整配置>` 检查语法，再用 `nginx -T -c <候选完整配置>` 检查展开后的 include，确认没有 `worker_shutdown_timeout`。在现有发布锁内比对在用配置与上阶段快照，原子替换配置并 **reload** Nginx。先发一条能跨过 reload 的 SSE 请求，核对它在原连接收到终帧和最终 usage。检查 Nginx master、各 GPU worker 身份、入口错误、候选完整流数量、各 worker Waiting、TTFT 和 ITL，达到该阶段门槛再进下一档。任何阶段异常时以同一流程恢复最近的健康配置，保留处理在途请求的 Frontend 和 admission。

100% 阶段再次验收正式入口的两个 API 和四路 `/metrics`，查旧 admission 的已建立连接，待其自然排空。旧入口可保留供回切。 [Nginx 配置重载语义](https://nginx.org/en/docs/control.html#reconfiguration)

## 实际发布记录

| 候选流量 | 观察时间 | 完整流 | 候选上游未完成 | Nginx 候选错误 | 四 worker 合计 Waiting 峰值 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 10% | 67 秒 | 9 | 0 | 0 | 0 |
| 50% | 66 秒 | 39 | 0 | 0 | 2 |
| 100% | 122 秒 | 141 | 0 | 0 | 1 |

三次切换各有一条验证 SSE 跨 reload 完整结束。四个 GPU worker 和 Nginx master 的身份与发布前一致。候选真实单帧图文和 10 个工具合约用例通过。全量窗口另有 1 条连接记为断开，Dynamo 同窗口记为取消，断开原因无法确认。旧入口最终排空至 0 条连接。完整流计数包含诊断请求。
