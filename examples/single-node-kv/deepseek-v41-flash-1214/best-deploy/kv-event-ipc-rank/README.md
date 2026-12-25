# vLLM 外部 DP 的 KV event IPC rank 地址修复

保留已有 TCP/inproc 及 rank 0 端点行为，在 ipc:// 地址对非零 DP rank 追加同一 _dp{rank} 后缀。Dynamo legacy KV 事件订阅与 vLLM EventPublisherFactory 均调用同一 helper，应使用相同候选源码。每 rank 的固定基础端点保持独立；不可让多个 rank 竞争同一个 IPC socket。

执行 CPU helper 正负例复核与8对真实 ZMQ IPC PUB/SUB 收发。实际模型就绪后还须确认所有全局 DP rank 的独立 Worker 及 metrics、事件注册、每 rank 定向真实 block-bearing 请求的 stored event 证据和 source mismatch 为0，通过跨 rank 的真实共享 KV 回读，并继续标准 API 和正式 AgentX 验收。此补丁属于候选限定的服务修复。

补丁使用零上下文 diff，应用前核对 manifest 中精确源 SHA；Git 应用使用 git apply --unidiff-zero，实际结果核对补丁后 SHA。
