# DEP8 的原生 Session affinity 对照候选

以 Dynamo `05d33cc7e09862f9ae4033c1e6abf3441486abf3` 的 `lib/frontend/protocols/src/agents.rs` 及完整已验收的 Thinking、DSML、工具结果控制字符补丁父版本为基线。`manifest.json` 记录精确源文件、补丁、继承补丁及实际独立编译的二进制 SHA-256。默认 Header 解析维持原语义；只有候选明确设置 `DYN_ROUTER_TRUST_CORRELATION_ID_AS_SESSION=1` 时，且没有可用原生 session Header，才将已有 `X-Correlation-ID` 用作 affinity identity。`X-Request-ID` 等仍按现有原生规则处理。显式 native session 和 parent 语义仍具有原来的优先级。AgentX 原有稳定 correlation Header 和实际回放数据均保持冻结。

公开 vLLM-router 0.1.14 consistent hash 使用既有 session Header 形成健康 DP rank 的持续绑定。现有 Dynamo 原生 KV-aware 首次放置后，通过 `--router-session-affinity-ttl-secs 3600 --router-session-affinity-mode hard` 保留 eligible rank 的后续绑定，能够独立检验 session 局部性机制。该特性默认关闭，仅在拥有稳定 session Header 契约的显式部署中启用。需对照实际 GPU-local vs external KV、rank 负载偏斜、队列、真实回放及 SLO，公开一致哈希与 native affinity 的首选路由语义分别记录。

在完整生产等价源工作树根目录执行以下命令。

```bash
git apply --check --unidiff-zero <dynamo-correlation-session-affinity.patch>
git apply --unidiff-zero <dynamo-correlation-session-affinity.patch>
cargo test --locked --release -p dynamo-frontend-protocols agents::tests::
cd lib/bindings/python
cargo build --locked --release --lib --features media-ffmpeg,kv-indexer,slot-tracker,select-service,mm-routing,ais-forward-pass,request-trace-s3,nvtx
```

沿用已有完整 Frontend Rust 1.96.1、Cargo.lock、stable ABI 及 FFmpeg 环境。实际构建复现完整父 core 的 SHA，继承四个既有补丁均通过核对；候选真实 workspace native protocol 回归 1,202 通过、0 失败、10 ignored，原生 Header 7 项、配置进程三项及历史 DSML scanner 2,226 partitions 全通过。二进制进入独立候选发布目录并校验实际锁定镜像 import。实际锁定镜像内独立 CPU HTTP fixture 的 DSML 11,064/11,064、工具输出控制字符 11/11 和 Thinking 9/9 均已通过。真实 API、KV、逐 rank session 绑定门禁通过后，再使用相同 AgentX 配方进行正式同并发对照。当前尚无该路由候选的真实性能结论。
